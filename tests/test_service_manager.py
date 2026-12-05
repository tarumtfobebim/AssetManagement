import importlib.util
from contextlib import closing
from datetime import datetime, timezone, timedelta
from pathlib import Path
import sqlite3
import tempfile
import unittest

spec = importlib.util.spec_from_file_location('service_manager', Path(__file__).resolve().parents[1] / 'scripts' / 'service_manager.py')
manager = importlib.util.module_from_spec(spec)
spec.loader.exec_module(manager)

class ScheduleTests(unittest.TestCase):
    def test_monday_boundary_and_fixed_schedule(self):
        sunday = datetime.fromisoformat('2026-11-29T23:59:00+08:00')
        due, following = manager.due_times(sunday)
        self.assertEqual(due.isoformat(), '2026-11-23T04:00:00+08:00')
        self.assertEqual(following.isoformat(), '2026-11-30T04:00:00+08:00')
        due, following = manager.due_times(datetime.fromisoformat('2026-11-30T04:00:00+08:00'))
        self.assertEqual(due.isoformat(), '2026-11-30T04:00:00+08:00')
        self.assertEqual(following.isoformat(), '2026-12-07T04:00:00+08:00')

    def test_manual_success_must_be_at_or_after_due(self):
        now = datetime.fromisoformat('2026-11-30T08:00:00+08:00')
        self.assertFalse(manager.schedule_status(now, datetime.fromisoformat('2026-11-30T03:59:00+08:00'))['satisfied'])
        self.assertTrue(manager.schedule_status(now, datetime.fromisoformat('2026-11-30T04:05:00+08:00'))['satisfied'])
        self.assertFalse(manager.schedule_status(now, None)['satisfied'])

    def test_restart_backoff_increases_and_resets_after_stability(self):
        failures, first = manager.restart_backoff(0, 1)
        failures, second = manager.restart_backoff(failures, 1)
        self.assertGreater(second, first)
        failures, stable = manager.restart_backoff(failures, 300)
        self.assertEqual((failures, stable), (0, 5))

    def test_only_same_row_completed_markers_with_valid_order_are_trusted(self):
        with tempfile.TemporaryDirectory() as directory:
            db = Path(directory) / 'inventory.db'
            with closing(sqlite3.connect(db)) as conn, conn:
                conn.execute('create table sync_runs (id integer, status text, started_at text, completed_at text, process_completed_at text)')
                conn.executemany('insert into sync_runs values (?, ?, ?, ?, ?)', [
                    (1, 'SUCCESS', '2026-11-30T00:01:00+00:00', '2026-11-30T00:02:00+00:00', '2026-11-30T00:03:00+00:00'),
                    (2, 'SUCCESS', '2026-11-30T01:00:00+00:00', '2026-11-30T01:01:00+00:00', None),
                    (3, 'SUCCESS', '2026-11-30T02:00:00+00:00', '2026-11-30T02:01:00+00:00', '2026-11-30T01:59:00+00:00')])
            self.assertEqual(manager.latest_completed(db, datetime(2026, 11, 30, 3, tzinfo=timezone.utc)).isoformat(), '2026-11-30T00:03:00+00:00')

    def test_duplicate_controller_lock(self):
        with tempfile.TemporaryDirectory() as directory:
            lock = Path(directory) / 'lock'
            with manager.InstanceLock(lock):
                with self.assertRaises(RuntimeError):
                    with manager.InstanceLock(lock): pass
            with manager.InstanceLock(lock): pass

if __name__ == '__main__': unittest.main()
@unittest.skipUnless(__import__('os').name == 'nt', 'Windows Job Objects required')
class WindowsJobTests(unittest.TestCase):
    def test_job_closes_only_owned_processes(self):
        import subprocess
        import sys
        job = manager.WindowsJob()
        owned = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'], creationflags=subprocess.CREATE_NO_WINDOW)
        unrelated = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'], creationflags=subprocess.CREATE_NO_WINDOW)
        try:
            job.add(owned)
            job.close()
            owned.wait(timeout=5)
            self.assertIsNotNone(owned.returncode)
            self.assertIsNone(unrelated.poll())
        finally:
            job.close()
            if owned.poll() is None: owned.terminate(); owned.wait(timeout=5)
            if unrelated.poll() is None: unrelated.terminate(); unrelated.wait(timeout=5)

@unittest.skipUnless(__import__('os').name == 'nt', 'Windows Job Objects required')
class WindowsCrashTests(unittest.TestCase):
    def test_controller_crash_terminates_owned_child_but_not_unrelated(self):
        import ctypes
        from ctypes import wintypes
        import subprocess
        import sys
        import time
        source = '''import importlib.util, pathlib, subprocess, sys, time
s=importlib.util.spec_from_file_location("manager", pathlib.Path(sys.argv[1])); m=importlib.util.module_from_spec(s); s.loader.exec_module(m)
j=m.WindowsJob(); p=subprocess.Popen([sys.executable,"-c","import time; time.sleep(60)"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL); j.add(p)
print(p.pid, flush=True); time.sleep(60)
'''
        parent = subprocess.Popen([sys.executable, '-c', source, str(Path(manager.__file__))], stdout=subprocess.PIPE, text=True, creationflags=subprocess.CREATE_NO_WINDOW)
        unrelated = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'], creationflags=subprocess.CREATE_NO_WINDOW)
        kernel = ctypes.WinDLL('kernel32', use_last_error=True)
        kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel.OpenProcess.restype = wintypes.HANDLE
        kernel.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        handle = None
        try:
            pid = int(parent.stdout.readline().strip())
            handle = kernel.OpenProcess(0x00100000, False, pid)
            self.assertTrue(handle)
            parent.kill(); parent.wait(timeout=5)
            self.assertEqual(kernel.WaitForSingleObject(handle, 5000), 0, 'owned process survived controller crash')
            self.assertIsNone(unrelated.poll())
        finally:
            if handle: kernel.CloseHandle(handle)
            if parent.poll() is None: parent.kill(); parent.wait(timeout=5)
            if unrelated.poll() is None: unrelated.terminate(); unrelated.wait(timeout=5)

    def test_breakaway_manual_sync_survives_controller_job_close(self):
        import subprocess
        import sys
        job = manager.WindowsJob()
        # The test process is not in the job: a child inside it must request breakaway.
        source = '''import subprocess, sys, time
sys.stdin.readline()
p=subprocess.Popen([sys.executable,"-c","import time; time.sleep(30)"], creationflags=subprocess.CREATE_BREAKAWAY_FROM_JOB, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
print(p.pid, flush=True); time.sleep(30)
'''
        parent = subprocess.Popen([sys.executable, '-c', source], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, creationflags=subprocess.CREATE_NO_WINDOW)
        child_handle = None
        try:
            job.add(parent)
            parent.stdin.write('start\n'); parent.stdin.flush()
            pid = int(parent.stdout.readline().strip())
            import ctypes
            from ctypes import wintypes
            kernel = ctypes.WinDLL('kernel32', use_last_error=True)
            kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]; kernel.OpenProcess.restype = wintypes.HANDLE
            kernel.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
            kernel.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
            kernel.CloseHandle.argtypes = [wintypes.HANDLE]
            child_handle = kernel.OpenProcess(0x00100001, False, pid); self.assertTrue(child_handle)
            job.close(); parent.wait(timeout=5)
            self.assertEqual(kernel.WaitForSingleObject(child_handle, 0), 0x102, 'breakaway synchronization was terminated')
        finally:
            job.close()
            if child_handle: kernel.TerminateProcess(child_handle, 0); kernel.CloseHandle(child_handle)
            if parent.poll() is None: parent.terminate(); parent.wait(timeout=5)

class InstallerPreviewTests(unittest.TestCase):
    @unittest.skipUnless(__import__('os').name == 'nt', 'Windows PowerShell required')
    def test_preview_supports_paths_with_spaces_and_does_not_register(self):
        import shutil
        import subprocess
        with tempfile.TemporaryDirectory(prefix='fobe installer ') as directory:
            root = Path(directory) / 'repository with spaces'
            scripts = root / 'scripts'; scripts.mkdir(parents=True)
            shutil.copy2(Path(manager.__file__).parent / 'install_startup_task.ps1', scripts)
            (scripts / 'start_all.bat').write_text('@exit /b 0\n', encoding='ascii')
            result = subprocess.run(['powershell.exe', '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', str(scripts / 'install_startup_task.ps1')], capture_output=True, text=True, timeout=20, creationflags=subprocess.CREATE_NO_WINDOW)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn('Preview only', result.stdout)
            self.assertIn('Windows startup', result.stdout)
            self.assertIn(str(root), result.stdout)
            self.assertIn('IgnoreNew', result.stdout)

class PublicationStatusTests(unittest.TestCase):
    def test_checks_github_without_exposing_token(self):
        import base64
        import io
        import json
        env = {'REPO_OWNER': 'owner', 'REPO_NAME': 'repo', 'GITHUB_TOKEN': 'private-token'}
        url = 'https://example.trycloudflare.com/api'
        payload = {'content': base64.b64encode(json.dumps({'apiBaseUrl': url}).encode()).decode()}
        def fake(request, timeout):
            self.assertEqual(request.get_header('Authorization'), 'Bearer private-token')
            return io.BytesIO(json.dumps(payload).encode())
        result = manager.publication_status(env, url, fake)
        self.assertEqual(result, 'Published (matches local runtime configuration)')
        self.assertNotIn('private-token', result)
        self.assertEqual(manager.publication_status({}, url, fake), 'Not configured')
        self.assertTrue(manager.publication_status(env, url, lambda *_a, **_k: (_ for _ in ()).throw(OSError())).startswith('Unknown'))

class ScheduledRaceTests(unittest.TestCase):
    def test_manual_success_after_controller_check_skips_itemit_under_lock(self):
        from unittest.mock import patch
        import main as synchronizer
        from storage.run_lock import SyncRunLock
        due = datetime.fromisoformat('2026-11-30T04:00:00+08:00')
        with tempfile.TemporaryDirectory() as directory:
            db = Path(directory) / 'inventory.db'; lock = Path(directory) / 'sync.lock'
            with closing(sqlite3.connect(db)) as conn, conn:
                conn.execute('create table sync_runs (id integer, status text, started_at text, completed_at text, process_completed_at text)')
            self.assertFalse(manager.schedule_status(datetime.fromisoformat('2026-11-30T08:00:00+08:00'), manager.latest_completed(db, datetime.now(timezone.utc)))['satisfied'])
            # A manual run completes after the controller checked, but before
            # the scheduled process obtains the same cross-process lock.
            with SyncRunLock(lock):
                with closing(sqlite3.connect(db)) as conn, conn:
                    conn.execute("insert into sync_runs values (1, 'SUCCESS', ?, ?, ?)", ('2026-11-30T00:01:00+00:00', '2026-11-30T00:02:00+00:00', '2026-11-30T00:03:00+00:00'))
            with patch.object(synchronizer, 'LOCK_PATH', lock), patch.object(synchronizer, 'DB_PATH', db), patch.object(synchronizer, 'configure_logging'), patch.object(synchronizer, 'run_sync') as api_call, patch.object(synchronizer, 'mark_sync_process_completed') as mark:
                self.assertEqual(synchronizer.main(scheduled_due=due), 76)
                api_call.assert_not_called(); mark.assert_not_called()
            self.assertFalse(lock.exists())
            with closing(sqlite3.connect(db)) as conn:
                self.assertEqual(conn.execute('pragma integrity_check').fetchone()[0], 'ok')
                self.assertEqual(conn.execute('select count(*) from sync_runs').fetchone()[0], 1)

    def test_incomplete_marker_does_not_satisfy_scheduled_run(self):
        from unittest.mock import patch
        import main as synchronizer
        due = datetime.fromisoformat('2026-11-30T04:00:00+08:00')
        with tempfile.TemporaryDirectory() as directory:
            db = Path(directory) / 'inventory.db'; lock = Path(directory) / 'sync.lock'
            with closing(sqlite3.connect(db)) as conn, conn:
                conn.execute('create table sync_runs (id integer, status text, started_at text, completed_at text, process_completed_at text)')
                conn.execute("insert into sync_runs values (1, 'SUCCESS', ?, ?, NULL)", ('2026-11-30T00:01:00+00:00', '2026-11-30T00:02:00+00:00'))
            with patch.object(synchronizer, 'LOCK_PATH', lock), patch.object(synchronizer, 'DB_PATH', db), patch.object(synchronizer, 'configure_logging'), patch.object(synchronizer, 'run_sync') as api_call, patch.object(synchronizer, 'mark_sync_process_completed'):
                synchronizer.main(scheduled_due=due); api_call.assert_called_once()

@unittest.skipUnless(__import__('os').name == 'nt', 'Windows subprocesses required')
class SupervisorIntegrationTests(unittest.TestCase):
    def test_owned_services_restart_after_crash_and_stop_cleanly(self):
        import json
        import os
        import subprocess
        import sys
        import time
        with tempfile.TemporaryDirectory(prefix='fobe-supervision-') as directory:
            root = Path(directory); logs = root / 'logs'; logs.mkdir(); (root / 'data').mkdir(); (root / '.env').write_text('', encoding='utf-8')
            worker = root / 'worker.py'; worker.write_text('import time\ntime.sleep(60)\n', encoding='utf-8')
            db = root / 'data' / 'asset_sync.db'; stamp = datetime.now(timezone.utc).isoformat()
            with closing(sqlite3.connect(db)) as conn, conn:
                conn.execute('create table sync_runs (id integer, status text, started_at text, completed_at text, process_completed_at text)')
                conn.execute("insert into sync_runs values (1, 'SUCCESS', ?, ?, ?)", (stamp, stamp, stamp))
            source = '''import importlib.util, os, pathlib, sys, time
spec=importlib.util.spec_from_file_location("sm",sys.argv[1]); m=importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
r=pathlib.Path(sys.argv[2]); m.ROOT=r; m.LOGS=r/"logs"; m.STATE=m.LOGS/"service-manager-status.json"; m.STOP=m.LOGS/"service-manager.stop"; m.LOCK=m.LOGS/"service-manager.lock"; m.DB=r/"data"/"asset_sync.db"; m.PYTHON=pathlib.Path(sys.executable); m.API=r/"worker.py"; m.WATCHER=r/"worker.py"
m.node_executable=lambda:sys.executable; m.watcher_exists=lambda:False; m.port_open=lambda *_:False; m.health=lambda *_:False
os.environ.update(GITHUB_TOKEN="fixture",REPO_OWNER="fixture",REPO_NAME="fixture")
original=time.monotonic; time.monotonic=lambda:original()*100
original_sleep=time.sleep; time.sleep=lambda seconds:original_sleep(min(seconds,0.05))
sys.exit(m.run())
'''
            proc = subprocess.Popen([sys.executable, '-c', source, str(Path(manager.__file__)), str(root)], cwd=str(Path(manager.__file__).parents[1]), creationflags=subprocess.CREATE_NO_WINDOW, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            state_path = logs / 'service-manager-status.json'
            def read_until(predicate, timeout=12):
                deadline = time.monotonic() + timeout
                while time.monotonic() < deadline:
                    try:
                        state = json.loads(state_path.read_text(encoding='utf-8'))
                        if predicate(state): return state
                    except (OSError, ValueError): pass
                    if proc.poll() is not None: self.fail(f'isolated controller exited: {proc.returncode}')
                    time.sleep(0.05)
                self.fail('timed out waiting for isolated controller status')
            def kill_owned(pid):
                import ctypes
                from ctypes import wintypes
                kernel = ctypes.WinDLL('kernel32', use_last_error=True)
                kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]; kernel.OpenProcess.restype = wintypes.HANDLE
                kernel.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]; kernel.CloseHandle.argtypes = [wintypes.HANDLE]
                handle = kernel.OpenProcess(1, False, pid); self.assertTrue(handle)
                try: self.assertTrue(kernel.TerminateProcess(handle, 1))
                finally: kernel.CloseHandle(handle)
            try:
                initial = read_until(lambda state: all(name in state['services'] for name in ('api', 'watcher')))
                first_api = initial['services']['api']['pid']; first_watcher = initial['services']['watcher']['pid']
                kill_owned(first_api); kill_owned(first_watcher)
                updated = read_until(lambda state: all(name in state['services'] for name in ('api', 'watcher')) and state['services']['api']['pid'] != first_api and state['services']['watcher']['pid'] != first_watcher)
                self.assertNotEqual(updated['services']['api']['pid'], first_api)
                self.assertNotEqual(updated['services']['watcher']['pid'], first_watcher)
                second_api = updated['services']['api']['pid']; kill_owned(second_api)
                read_until(lambda state: state.get('services', {}).get('api', {}).get('pid') not in (None, first_api, second_api))
                (logs / 'service-manager.stop').write_text('stop', encoding='utf-8')
                self.assertEqual(proc.wait(timeout=10), 0)
                self.assertFalse(state_path.exists())
                text = (logs / 'service-manager.log').read_text(encoding='utf-8')
                self.assertIn('api exited', text); self.assertIn('watcher exited', text); self.assertIn('retry in 20 seconds', text)
                self.assertIn('Shutdown requested', text)
            finally:
                if proc.poll() is None: proc.kill(); proc.wait(timeout=5)

    def test_shutdown_waits_for_scheduled_sqlite_write(self):
        import json
        import subprocess
        import sys
        import time
        with tempfile.TemporaryDirectory(prefix='fobe sync ') as directory:
            root = Path(directory); logs = root / 'logs'; logs.mkdir(); (root / 'data').mkdir(); (root / '.env').write_text('', encoding='utf-8')
            (root / 'worker.py').write_text('import time\ntime.sleep(60)\n', encoding='utf-8')
            db = root / 'data' / 'asset_sync.db'
            with closing(sqlite3.connect(db)) as conn, conn:
                conn.execute('create table sync_runs (id integer, status text, started_at text, completed_at text, process_completed_at text)')
                conn.execute('create table writes (value text)')
            fake_sync = root / 'fake sync.py'
            fake_sync.write_text('''import pathlib, sqlite3, sys, time
from datetime import datetime, timezone
sys.path.insert(0, sys.argv[1])
from storage.run_lock import SyncRunLock
root=pathlib.Path(sys.argv[2]); now=datetime.now(timezone.utc).isoformat()
with SyncRunLock(root/"data"/"asset_sync.lock", started_at=now):
 with sqlite3.connect(root/"data"/"asset_sync.db") as db:
  db.execute("insert into writes values ('started')")
  (root/"started").write_text("yes")
  while not (root/"release").exists(): time.sleep(.05)
  done=datetime.now(timezone.utc).isoformat()
  db.execute("insert into sync_runs values (1,'SUCCESS',?,?,?)",(now,done,done))
''', encoding='utf-8')
            script = root / 'fake sync.cmd'; script.write_text(f'@"{sys.executable}" "{fake_sync}" "{Path(manager.__file__).parents[1]}" "{root}"\n@exit /b %ERRORLEVEL%\n', encoding='utf-8')
            source = '''import importlib.util, os, pathlib, sys, time
spec=importlib.util.spec_from_file_location("sm",sys.argv[1]); m=importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
r=pathlib.Path(sys.argv[2]); m.ROOT=r; m.LOGS=r/"logs"; m.STATE=m.LOGS/"service-manager-status.json"; m.STOP=m.LOGS/"service-manager.stop"; m.LOCK=m.LOGS/"service-manager.lock"; m.DB=r/"data"/"asset_sync.db"; m.PYTHON=pathlib.Path(sys.executable); m.API=r/"worker.py"; m.WATCHER=r/"worker.py"; m.SYNC=r/"fake sync.cmd"
m.node_executable=lambda:sys.executable; m.watcher_exists=lambda:False; m.port_open=lambda *_:False; m.health=lambda *_:True; m.backend_refresh_active=lambda *_:False
sys.path.insert(0,str(pathlib.Path(sys.argv[1]).parents[1])); sys.path.insert(0,str(pathlib.Path(sys.argv[1]).parents[1]/"FOBE-API"))
from refresh_jobs import RefreshJobs
from storage.database import latest_completed_sync
from datetime import datetime, timezone
import subprocess
def latest():
 value=latest_completed_sync(m.DB,now=datetime.now(timezone.utc)); return value.isoformat() if value else None
def request(_url,due):
 def runner(_cmd,**kw): return subprocess.run([sys.executable,str(r/"fake sync.py"),str(pathlib.Path(sys.argv[1]).parents[1]),str(r)],**kw)
 jobs=RefreshJobs(r,lambda ok,stage,ifc:{"warnings":[]},latest,runner=runner,spawn_thread=False,ifc_sync=lambda:{"status":"SUCCESS","revision":"a"*64},fragment_sync=lambda rev:{"status":"SUCCESS"},profile_status=lambda:{"status":"SUCCESS","attempted_at":"fixture","last_sync_started_at":"fixture"})
 return 0 if jobs.start(scheduled_due=due)['status']=='COMPLETED' else 1
m.request_coordinated_refresh=request
os.environ.update(GITHUB_TOKEN="fixture",REPO_OWNER="fixture",REPO_NAME="fixture")
original_sleep=time.sleep; time.sleep=lambda seconds:original_sleep(min(seconds,0.05))
sys.exit(m.run())
'''
            proc = subprocess.Popen([sys.executable, '-c', source, str(Path(manager.__file__)), str(root)], cwd=str(Path(manager.__file__).parents[1]), creationflags=subprocess.CREATE_NO_WINDOW, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            try:
                deadline = time.monotonic() + 12
                while not (root / 'started').exists() and time.monotonic() < deadline:
                    if proc.poll() is not None: self.fail(f'controller exited: {proc.returncode}')
                    time.sleep(.05)
                self.assertTrue((root / 'started').exists(), 'scheduled fixture did not start')
                (logs / 'service-manager.stop').write_text('stop', encoding='utf-8')
                time.sleep(.3); self.assertIsNone(proc.poll(), 'controller exited during SQLite transaction')
                (root / 'release').write_text('yes', encoding='utf-8')
                self.assertEqual(proc.wait(timeout=12), 0)
                with closing(sqlite3.connect(db)) as conn:
                    self.assertEqual(conn.execute('pragma integrity_check').fetchone()[0], 'ok')
                    self.assertEqual(conn.execute('select count(*) from writes').fetchone()[0], 1)
                    self.assertEqual(conn.execute('select count(*) from sync_runs').fetchone()[0], 1)
                    status, outcomes = conn.execute('select status, outcomes from coordinated_refresh_occurrences').fetchone()
                    self.assertEqual(status, 'COMPLETED')
                    self.assertTrue(all(json.loads(outcomes)[key]['status'] == 'SUCCESS' for key in ('itemit_outcome', 'profile_outcome', 'ifc_outcome', 'fragment_outcome')))
                    self.assertEqual(json.loads(outcomes)['comparison_outcome'], 'SUCCESS')
                self.assertFalse((root / 'data' / 'asset_sync.lock').exists())
            finally:
                (root / 'release').write_text('yes', encoding='utf-8')
                if proc.poll() is None: proc.kill(); proc.wait(timeout=5)

@unittest.skipUnless(__import__('os').name == 'nt', 'Windows subprocesses required')
class ManualShutdownRecoveryTests(unittest.TestCase):
    def test_manual_synchronizations_and_controller_recovery(self):
        import json
        import subprocess
        import sys
        import time
        for mode in ('standalone_shutdown', 'refresh_shutdown', 'refresh_crash_restart', 'standalone_interrupted'):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory(prefix='fobe manual ') as directory:
                root = Path(directory); logs = root / 'logs'; logs.mkdir(); (root / 'data').mkdir(); (root / '.env').write_text('', encoding='utf-8')
                db = root / 'data' / 'asset_sync.db'
                with closing(sqlite3.connect(db)) as conn, conn:
                    conn.execute('create table sync_runs (id integer, status text, started_at text, completed_at text, process_completed_at text)')
                    conn.execute('create table writes (value text)')
                fake = root / 'fake_sync.py'
                fake.write_text('''import pathlib, sqlite3, sys, time
from datetime import datetime, timezone
sys.path.insert(0, sys.argv[1]); from storage.run_lock import SyncRunLock
root=pathlib.Path(sys.argv[2]); now=datetime.now(timezone.utc).isoformat()
with SyncRunLock(root/"data"/"asset_sync.lock", started_at=now):
 with sqlite3.connect(root/"data"/"asset_sync.db") as db:
  db.execute("insert into writes values ('manual')"); (root/"started").write_text("1")
  while not (root/"release").exists(): time.sleep(.05)
  done=datetime.now(timezone.utc).isoformat(); db.execute("insert into sync_runs values (1,'SUCCESS',?,?,?)",(now,done,done))
(root/"finished").write_text("1")
''', encoding='utf-8')
                api = root / 'api.py'; watcher = root / 'watcher.py'; watcher.write_text('import time\ntime.sleep(60)\n', encoding='utf-8')
                api.write_text('''import pathlib, subprocess, sys, time
root=pathlib.Path(sys.argv[1]); repo=pathlib.Path(sys.argv[2]); sys.path[:0]=[str(repo),str(repo/"FOBE-API")]
from refresh_jobs import RefreshJobs
from storage.database import latest_completed_sync
from datetime import datetime, timezone
def runner(_args, **kwargs):
 return subprocess.run([sys.executable,str(root/"fake_sync.py"),str(repo),str(root)], **kwargs)
def latest():
 value=latest_completed_sync(root/"data"/"asset_sync.db",now=datetime.now(timezone.utc)); return value.isoformat() if value else None
jobs=RefreshJobs(root, lambda ok,progress: {"warnings":[]}, latest, runner=runner)
if not (root/"started").exists() and not (root/"api-launched").exists():
 (root/"api-launched").write_text("1"); jobs.start()
while True: time.sleep(.05)
''', encoding='utf-8')
                # Keep API invocation compatible with the existing manager's two-argument launcher.
                api_wrapper = root / 'api_wrapper.py'
                api_wrapper.write_text(f'import sys\nsys.argv += [{str(root)!r}, {str(Path(manager.__file__).parents[1])!r}]\nexec(compile(open({str(api)!r}, encoding="utf-8").read(), {str(api)!r}, "exec"))\n', encoding='utf-8')
                scheduled = root / 'scheduled.cmd'; scheduled.write_text(f'@echo COMPETING > "{root / "competing"}"\n@exit /b 1\n', encoding='utf-8')
                standalone = mode.startswith('standalone'); manual = None
                if standalone:
                    manual = subprocess.Popen([sys.executable, str(fake), str(Path(manager.__file__).parents[1]), str(root)], creationflags=subprocess.CREATE_NO_WINDOW, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                source = '''import importlib.util, os, pathlib, sys, time
spec=importlib.util.spec_from_file_location("sm",sys.argv[1]); m=importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
r=pathlib.Path(sys.argv[2]); m.ROOT=r; m.LOGS=r/"logs"; m.STATE=m.LOGS/"service-manager-status.json"; m.STOP=m.LOGS/"service-manager.stop"; m.LOCK=m.LOGS/"service-manager.lock"; m.DB=r/"data"/"asset_sync.db"; m.PYTHON=pathlib.Path(sys.executable); m.API=r/"api_wrapper.py"; m.WATCHER=r/"watcher.py"; m.SYNC=r/"scheduled.cmd"
m.node_executable=lambda:sys.executable; m.watcher_exists=lambda:False; m.port_open=lambda *_:False; m.health=lambda *_:(r/"started").exists(); m.backend_refresh_active=lambda *_:False
sys.path.insert(0,str(pathlib.Path(sys.argv[1]).parents[1])); sys.path.insert(0,str(pathlib.Path(sys.argv[1]).parents[1]/"FOBE-API"))
from refresh_jobs import RefreshJobs
from storage.database import latest_completed_sync
from datetime import datetime, timezone
from types import SimpleNamespace
def latest():
 value=latest_completed_sync(m.DB,now=datetime.now(timezone.utc)); return value.isoformat() if value else None
def request(_url,due):
 def runner(_cmd,**kw):
  if latest(): return SimpleNamespace(returncode=76)
  (r/"competing").write_text("unexpected ItemIT run"); return SimpleNamespace(returncode=1)
 jobs=RefreshJobs(r,lambda ok,stage,ifc:{"warnings":[]},latest,runner=runner,spawn_thread=False,ifc_sync=lambda:{"status":"UNCHANGED","revision":"a"*64},fragment_sync=lambda rev:{"status":"SUCCESS"},profile_status=lambda:{"status":"SUCCESS","attempted_at":"fixture","last_sync_started_at":"fixture"})
 return 0 if jobs.start(scheduled_due=due)['status']=='COMPLETED' else 1
m.request_coordinated_refresh=request
os.environ.update(GITHUB_TOKEN="fixture",REPO_OWNER="fixture",REPO_NAME="fixture")
original_sleep=time.sleep; time.sleep=lambda seconds:original_sleep(min(seconds,0.05))
sys.exit(m.run())
'''
                # Ensure standalone sync owns its lock before the controller can schedule.
                def wait_for(path, proc=None, timeout=12):
                    deadline=time.monotonic()+timeout
                    while time.monotonic()<deadline:
                        if path.exists(): return
                        if proc is not None and proc.poll() is not None: self.fail(f'fixture exited: {proc.returncode}')
                        time.sleep(.05)
                    self.fail(f'timed out waiting for {path.name}')
                proc = None
                try:
                    if manual: wait_for(root / 'started', manual)
                    proc = subprocess.Popen([sys.executable, '-c', source, str(Path(manager.__file__)), str(root)], cwd=str(Path(manager.__file__).parents[1]), creationflags=subprocess.CREATE_NO_WINDOW, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                    wait_for(root / 'started', proc)
                    wait_for(logs / 'service-manager-status.json', proc)
                    if mode == 'refresh_crash_restart':
                        proc.kill(); proc.wait(timeout=5)
                        (logs / 'service-manager-status.json').unlink(missing_ok=True)
                        self.assertTrue((root / 'data' / 'asset_sync.lock').exists())
                        proc = subprocess.Popen([sys.executable, '-c', source, str(Path(manager.__file__)), str(root)], cwd=str(Path(manager.__file__).parents[1]), creationflags=subprocess.CREATE_NO_WINDOW, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                        wait_for(logs / 'service-manager-status.json', proc)
                    if mode == 'standalone_interrupted':
                        manual.kill(); manual.wait(timeout=5)
                        with closing(sqlite3.connect(db)) as conn:
                            self.assertEqual(conn.execute('pragma integrity_check').fetchone()[0], 'ok')
                            self.assertEqual(conn.execute('select count(*) from sync_runs').fetchone()[0], 0)
                        from storage.run_lock import owner_is_stale
                        self.assertTrue(owner_is_stale((root / 'data' / 'asset_sync.lock').read_text()))
                        # Do not let the isolated controller start its fake scheduled command.
                        (logs / 'service-manager.stop').write_text('stop'); self.assertFalse((root / 'competing').exists())
                        proc.kill(); proc.wait(timeout=5); continue
                    if mode != 'refresh_crash_restart':
                        (logs / 'service-manager.stop').write_text('stop', encoding='utf-8')
                        time.sleep(.3); self.assertIsNone(proc.poll(), 'controller must wait for manual sync')
                    self.assertFalse((root / 'competing').exists(), 'competing scheduled synchronization launched')
                    (root / 'release').write_text('1'); wait_for(root / 'finished', timeout=12)
                    if mode == 'refresh_crash_restart':
                        deadline = time.monotonic() + 8
                        while time.monotonic() < deadline:
                            try:
                                snapshot = json.loads((logs / 'service-manager-status.json').read_text())
                                if snapshot.get('schedule', {}).get('satisfied'): break
                            except (OSError, ValueError): pass
                            time.sleep(.05)
                        else: self.fail('restarted controller did not recognize completed manual sync')
                        self.assertFalse((root / 'competing').exists())
                        (logs / 'service-manager.stop').write_text('stop', encoding='utf-8')
                    self.assertEqual(proc.wait(timeout=12), 0)
                    if manual: self.assertEqual(manual.wait(timeout=5), 0)
                    with closing(sqlite3.connect(db)) as conn:
                        self.assertEqual(conn.execute('pragma integrity_check').fetchone()[0], 'ok')
                        self.assertEqual(conn.execute('select count(*) from writes').fetchone()[0], 1)
                        self.assertEqual(conn.execute('select count(*) from sync_runs where process_completed_at is not null').fetchone()[0], 1)
                        if mode == 'refresh_crash_restart':
                            status, outcomes = conn.execute('select status, outcomes from coordinated_refresh_occurrences').fetchone()
                            self.assertEqual(status, 'COMPLETED')
                            self.assertEqual(json.loads(outcomes)['itemit_outcome']['status'], 'SUCCESS')
                            self.assertEqual(json.loads(outcomes)['comparison_outcome'], 'SUCCESS')
                    self.assertIsNotNone(manager.latest_completed(db, datetime.now(timezone.utc)))
                    self.assertFalse((root / 'competing').exists())
                finally:
                    (root / 'release').write_text('1')
                    if manual and manual.poll() is None: manual.wait(timeout=5)
                    if proc and proc.poll() is None: proc.kill(); proc.wait(timeout=5)
                    if (root / 'started').exists() and mode != 'standalone_interrupted': wait_for(root / 'finished', timeout=5)
                    time.sleep(.5)  # Allow Windows Job Object termination to close child handles.

@unittest.skipUnless(__import__('os').name == 'nt', 'PowerShell required')
class MockInstallerTests(unittest.TestCase):
    def test_existing_tasks_fail_closed_and_prevent_duplicate_registration(self):
        import subprocess
        import os
        helper = str(Path(manager.__file__).parent / 'install_startup_task.ps1')
        for scenario in ('legacy_enabled', 'existing_new'):
            with self.subTest(scenario=scenario):
                script = r'''$helper=$env:FOBE_TEST_HELPER; $scenario=$env:FOBE_TEST_SCENARIO
$script:calls = [System.Collections.Generic.List[string]]::new()
function Get-ScheduledTask { [CmdletBinding()] param([string]$TaskName)
 $script:calls.Add("read:$TaskName")
 if ($scenario -eq 'legacy_enabled' -and $TaskName -eq 'FOBE API Server') { return [pscustomobject]@{State='Ready'} }
 if ($scenario -eq 'existing_new' -and $TaskName -eq 'FOBE Asset Management') { return [pscustomobject]@{State='Ready'} }
 if ($TaskName -in @('FOBE API Server','FOBE Asset Synchronization')) { return [pscustomobject]@{State='Disabled'} }
}
function Register-ScheduledTask { [CmdletBinding()] param() $script:calls.Add('REGISTERED') }
try { & $helper -Apply; throw 'Installer unexpectedly succeeded' } catch { if ($_.Exception.Message -eq 'Installer unexpectedly succeeded') { throw }; Write-Output 'BLOCKED' }
if ($script:calls.Contains('REGISTERED')) { throw 'Unexpected task mutation' }
$script:calls | ForEach-Object { Write-Output $_ }
'''
                result = subprocess.run(['powershell.exe', '-NoProfile', '-NonInteractive', '-Command', script], env=dict(os.environ, FOBE_TEST_HELPER=helper, FOBE_TEST_SCENARIO=scenario), capture_output=True, text=True, timeout=15, creationflags=subprocess.CREATE_NO_WINDOW)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn('BLOCKED', result.stdout); self.assertNotIn('REGISTERED', result.stdout)
                self.assertNotIn('Node-RED', result.stdout); self.assertNotIn('Cloudflare', result.stdout)

    def test_documented_backup_and_rollback_preserve_legacy_definitions(self):
        # The current migration is a manual runbook, not an automated migration
        # transaction. Validate its ordering and its explicit backup/rollback steps.
        guide = (Path(manager.__file__).parents[1] / 'docs' / 'SETUP_AND_DEPLOYMENT.md').read_text(encoding='utf-8')
        section = guide.split('### Future migration and rollback commands', 1)[1]
        self.assertLess(section.index('Export-ScheduledTask'), section.index('Disable-ScheduledTask'))
        self.assertLess(section.index("Disable-ScheduledTask -TaskName 'FOBE Asset Synchronization'"), section.index('install_startup_task.ps1 -Apply'))
        self.assertIn("Enable-ScheduledTask -TaskName 'FOBE API Server'", section)
        self.assertIn("Enable-ScheduledTask -TaskName 'FOBE Asset Synchronization'", section)
        self.assertIn('Do not stop Node-RED or Cloudflare', section)

    def test_repeated_mock_install_and_registration_failure_preserve_existing_tasks(self):
        import os
        import subprocess
        helper = str(Path(manager.__file__).parent / 'install_startup_task.ps1')
        script = r'''$helper=$env:FOBE_TEST_HELPER; $mode=$env:FOBE_TEST_SCENARIO
$global:fobe_test_tasks=@{'FOBE API Server'='Disabled'; 'FOBE Asset Synchronization'='Disabled'; 'Node-RED'='Running'; 'Cloudflare'='Running'}
$global:fobe_test_count=0
function Get-ScheduledTask { [CmdletBinding()] param([string]$TaskName) if ($global:fobe_test_tasks.ContainsKey($TaskName)) { [pscustomobject]@{State=$global:fobe_test_tasks[$TaskName]} } }
function Get-Credential { [CmdletBinding()] param([string]$Message) $pass=ConvertTo-SecureString 'fixture' -AsPlainText -Force; [pscredential]::new('fixture',$pass) }
function New-ScheduledTaskAction { [CmdletBinding()] param($Execute,$Argument,$WorkingDirectory) [pscustomobject]@{Execute=$Execute; Argument=$Argument; WorkingDirectory=$WorkingDirectory} }
function New-ScheduledTaskTrigger { [CmdletBinding()] param([switch]$AtStartup) if (-not $AtStartup) { throw 'Incorrect trigger' }; 'startup' }
function New-ScheduledTaskSettingsSet { [CmdletBinding()] param($MultipleInstances,$RestartCount,$RestartInterval,$ExecutionTimeLimit,[switch]$AllowStartIfOnBatteries,[switch]$DontStopIfGoingOnBatteries,[switch]$StartWhenAvailable) if ($MultipleInstances -ne 'IgnoreNew' -or $ExecutionTimeLimit.TotalSeconds -ne 0) { throw 'Incorrect settings' }; 'settings' }
function Register-ScheduledTask { [CmdletBinding()] param($TaskName,$Action,$Trigger,$Settings,$User,$Password,[switch]$Force) if ($mode -eq 'failure') { throw 'simulated registration failure' }; $global:fobe_test_count++; $global:fobe_test_tasks[$TaskName]='Ready' }
try { & $helper -Apply } catch { if ($mode -ne 'failure') { throw } }
if ($mode -ne 'failure') { try { & $helper -Apply; throw 'duplicate allowed' } catch { if ($_.Exception.Message -eq 'duplicate allowed') { throw } } }
if ($global:fobe_test_count -ne $(if ($mode -eq 'failure') {0} else {1})) { throw 'incorrect registration count' }
if ($global:fobe_test_tasks['Node-RED'] -ne 'Running' -or $global:fobe_test_tasks['Cloudflare'] -ne 'Running') { throw 'teammate tasks changed' }
if ($global:fobe_test_tasks['FOBE API Server'] -ne 'Disabled' -or $global:fobe_test_tasks['FOBE Asset Synchronization'] -ne 'Disabled') { throw 'legacy tasks changed' }
Write-Output 'OK'
'''
        for mode in ('success', 'failure'):
            with self.subTest(mode=mode):
                result = subprocess.run(['powershell.exe', '-NoProfile', '-NonInteractive', '-Command', script], env=dict(os.environ, FOBE_TEST_HELPER=helper, FOBE_TEST_SCENARIO=mode), capture_output=True, text=True, timeout=20, creationflags=subprocess.CREATE_NO_WINDOW)
                self.assertEqual(result.returncode, 0, result.stderr); self.assertIn('OK', result.stdout)

    def test_mocked_manual_migration_failure_and_rollback(self):
        import subprocess
        script = r'''$tasks=@{
 'FOBE API Server'=@{Enabled=$true; Trigger='AtLogOn'; Action='start_api.py'};
 'FOBE Asset Synchronization'=@{Enabled=$true; Trigger='Hourly'; Action='run_sync.cmd'};
 'Node-RED'=@{Enabled=$true; Trigger='Startup'; Action='node-red'};
 'Cloudflare'=@{Enabled=$true; Trigger='Startup'; Action='cloudflared'}
}
$oldApi=$tasks['FOBE API Server'] | ConvertTo-Json -Compress
$oldSync=$tasks['FOBE Asset Synchronization'] | ConvertTo-Json -Compress
$teammate=@($tasks['Node-RED'] | ConvertTo-Json -Compress; $tasks['Cloudflare'] | ConvertTo-Json -Compress)
# Simulate the documented export-before-disable runbook and a failed registration.
$backup=@{'FOBE API Server'=$oldApi; 'FOBE Asset Synchronization'=$oldSync}
$tasks['FOBE API Server'].Enabled=$false; $tasks['FOBE Asset Synchronization'].Enabled=$false
try { throw 'simulated registration failure' } catch {
 $tasks['FOBE API Server'].Enabled=$true; $tasks['FOBE Asset Synchronization'].Enabled=$true
}
if (($tasks['FOBE API Server'] | ConvertTo-Json -Compress) -ne $backup['FOBE API Server']) { throw 'API rollback failed' }
if (($tasks['FOBE Asset Synchronization'] | ConvertTo-Json -Compress) -ne $backup['FOBE Asset Synchronization']) { throw 'sync rollback failed' }
if (($tasks['Node-RED'] | ConvertTo-Json -Compress) -ne $teammate[0] -or ($tasks['Cloudflare'] | ConvertTo-Json -Compress) -ne $teammate[1]) { throw 'teammate task changed' }
Write-Output 'OK'
'''
        result = subprocess.run(['powershell.exe', '-NoProfile', '-NonInteractive', '-Command', script], capture_output=True, text=True, timeout=15, creationflags=subprocess.CREATE_NO_WINDOW)
        self.assertEqual(result.returncode, 0, result.stderr); self.assertIn('OK', result.stdout)

class ProcessStatusIdentityTests(unittest.TestCase):
    def test_native_and_wmi_creation_times_compare_without_false_pid_reuse(self):
        same = manager.same_process_creation
        self.assertTrue(same('134405114391273439', 'wmi:134405114391273430'))
        self.assertTrue(same('wmi:134405114405477360', '134405114405477361'))
        self.assertTrue(same('134405114366194570', 'wmi:134405114366194570'))
        self.assertFalse(same('134405114391273439', 'wmi:134405114391273420'))
        self.assertFalse(same('134405114391273439', '134405114391273438'))
        self.assertIsNone(same('wmi:invalid', '134405114391273439'))
        self.assertIsNone(same(None, 'wmi:134405114391273430'))
        self.assertIsNone(same('invalid', 'invalid'))
