"""Supervise FOBE-owned processes and schedule the existing synchronizer.

The controller never manages Node-RED or cloudflared. Its status and stop files
are local operational state, not a source of synchronization truth.
"""
from __future__ import annotations
import argparse
import base64
from contextlib import closing
import ctypes
import json
import logging
import re
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path
import shutil
import signal
import socket
import sqlite3
import subprocess
import sys
import time
import threading
from datetime import datetime, timedelta, timezone
from urllib.request import Request, urlopen
from urllib.parse import quote
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from dotenv import load_dotenv
from storage.database_config import asset_database_path

LOGS = ROOT / 'logs'
STATE = LOGS / 'service-manager-status.json'
STOP = LOGS / 'service-manager.stop'
LOCK = LOGS / 'service-manager.lock'
DB = asset_database_path()
PYTHON = ROOT / '.venv' / 'Scripts' / 'python.exe'
API = ROOT / 'FOBE-API' / 'scripts' / 'start_api.py'
WATCHER = ROOT / 'scripts' / 'watch-tunnel.cjs'
SYNC = ROOT / 'scripts' / 'run_sync.cmd'
TZ = ZoneInfo('Asia/Kuala_Lumpur')


def due_times(now):
    """Latest and next Monday 04:00 occurrences, using timezone-aware time."""
    if now.tzinfo is None:
        raise ValueError('A timezone-aware clock is required')
    local = now.astimezone(TZ)
    due = (local - timedelta(days=local.weekday())).replace(hour=4, minute=0, second=0, microsecond=0)
    if local < due:
        due -= timedelta(days=7)
    return due, due + timedelta(days=7)


def latest_completed(db, now):
    # The same history validator is used inside the synchronizer's lock.
    sys.path.insert(0, str(ROOT))
    from storage.database import latest_completed_sync
    return latest_completed_sync(db, now=now)


def schedule_status(now, completed):
    due, upcoming = due_times(now)
    return {'latest_due': due.isoformat(), 'next_due': upcoming.isoformat(),
            'last_success': completed.isoformat() if completed else None,
            'satisfied': bool(completed and completed >= due)}


def restart_backoff(failures, elapsed):
    failures = 0 if elapsed >= 300 else failures + 1
    return failures, min(300, 5 * 2 ** min(failures, 6))


class InstanceLock:
    def __init__(self, path): self.path = Path(path); self.file = None
    def __enter__(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.file = open(self.path, 'a+b')
        try:
            if os.name == 'nt':
                import msvcrt
                self.file.seek(0); msvcrt.locking(self.file.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            self.file.close(); raise RuntimeError('Another service controller is running or lock ownership is uncertain.')
        return self
    def __exit__(self, *_):
        if self.file: self.file.close()


class WindowsJob:
    """Kill only assigned API/watcher descendants if the controller disappears."""
    def __init__(self):
        if os.name != 'nt': raise RuntimeError('Service management requires Windows.')
        from ctypes import wintypes
        class Basic(ctypes.Structure):
            _fields_ = [('PerProcessUserTimeLimit', ctypes.c_longlong), ('PerJobUserTimeLimit', ctypes.c_longlong), ('LimitFlags', wintypes.DWORD), ('MinimumWorkingSetSize', ctypes.c_size_t), ('MaximumWorkingSetSize', ctypes.c_size_t), ('ActiveProcessLimit', wintypes.DWORD), ('Affinity', ctypes.c_size_t), ('PriorityClass', wintypes.DWORD), ('SchedulingClass', wintypes.DWORD)]
        class Io(ctypes.Structure):
            _fields_ = [(name, ctypes.c_ulonglong) for name in ('ReadOperationCount', 'WriteOperationCount', 'OtherOperationCount', 'ReadTransferCount', 'WriteTransferCount', 'OtherTransferCount')]
        class Extended(ctypes.Structure):
            _fields_ = [('BasicLimitInformation', Basic), ('IoInfo', Io), ('ProcessMemoryLimit', ctypes.c_size_t), ('JobMemoryLimit', ctypes.c_size_t), ('PeakProcessMemoryUsed', ctypes.c_size_t), ('PeakJobMemoryUsed', ctypes.c_size_t)]
        self.kernel = ctypes.WinDLL('kernel32', use_last_error=True)
        self.kernel.CreateJobObjectW.restype = wintypes.HANDLE
        self.kernel.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
        self.kernel.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
        self.kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        self.handle = self.kernel.CreateJobObjectW(None, None)
        limits = Extended(); limits.BasicLimitInformation.LimitFlags = 0x2800
        if not self.handle or not self.kernel.SetInformationJobObject(self.handle, 9, ctypes.byref(limits), ctypes.sizeof(limits)):
            raise ctypes.WinError(ctypes.get_last_error())
    def add(self, child):
        if not self.kernel.AssignProcessToJobObject(self.handle, int(child._handle)):
            child.terminate(); child.wait(timeout=10)
            raise ctypes.WinError(ctypes.get_last_error())
    def close(self):
        if self.handle: self.kernel.CloseHandle(self.handle); self.handle = None


def watcher_exists():
    """Check exact resolved watcher script in Windows process command lines; fail closed."""
    script = "Get-CimInstance Win32_Process -Filter \"Name='node.exe'\" | ForEach-Object { if ($_.CommandLine -and ($_.CommandLine.ToLowerInvariant().Contains($env:FOBE_WATCHER_PATH.ToLowerInvariant()) -or $_.CommandLine.ToLowerInvariant().Contains('watch-tunnel.cjs'))) { $_.ProcessId } }"
    env = dict(os.environ, FOBE_WATCHER_PATH=str(WATCHER))
    result = subprocess.run(['powershell.exe', '-NoProfile', '-NonInteractive', '-Command', script], env=env, capture_output=True, text=True, timeout=15, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    if result.returncode: raise RuntimeError('Unable to check existing watcher ownership; refusing to start another publisher.')
    return bool(result.stdout.strip())


def port_open(host, port):
    try:
        with socket.create_connection((host, port), timeout=2): return True
    except OSError: return False


def health(url):
    try:
        with urlopen(url, timeout=4) as response:
            value = json.load(response)
            return response.status == 200 and value.get('status') == 'ok' and 'last_successful_sync' in value
    except Exception:
        return False


def publication_status(env, local_url, open_url=urlopen):
    owner, repo, token = (env.get(key) for key in ('REPO_OWNER', 'REPO_NAME', 'GITHUB_TOKEN'))
    if not owner or not repo or not token:
        return 'Not configured'
    if not local_url or not local_url.startswith('https://'):
        return 'Unknown (local runtime endpoint unavailable)'
    branch = env.get('GITHUB_BRANCH') or 'main'
    url = f"https://api.github.com/repos/{quote(owner, safe='')}/{quote(repo, safe='')}/contents/config/backend.json?ref={quote(branch, safe='')}"
    request = Request(url, headers={'Accept': 'application/vnd.github+json', 'Authorization': 'Bearer ' + token, 'User-Agent': 'fobe-service-status'})
    try:
        with open_url(request, timeout=4) as response:
            body = json.load(response)
        config = json.loads(base64.b64decode(body['content']).decode('utf-8'))
        return 'Published (matches local runtime configuration)' if config.get('apiBaseUrl') == local_url else 'Publication differs from local runtime configuration'
    except Exception:
        return 'Unknown (GitHub publication could not be verified)'


def same_process_creation(recorded, observed):
    """Compare native FILETIME and lower-precision WMI creation identities.

    Return None when either value is unavailable or malformed. WMI rounds to
    microseconds, so a native FILETIME can differ by at most nine 100-ns
    ticks. Larger differences must not be treated as the same process.
    """
    if not recorded or not observed:
        return None
    left, right = str(recorded), str(observed)
    left_ticks, right_ticks = left.removeprefix('wmi:'), right.removeprefix('wmi:')
    if not left_ticks.isdecimal() or not right_ticks.isdecimal():
        return None
    if not left.startswith('wmi:') and not right.startswith('wmi:'):
        return left_ticks == right_ticks
    return abs(int(left_ticks) - int(right_ticks)) <= 9


def node_executable():
    return shutil.which('node.exe') or next((str(p) for p in [Path(os.environ.get('ProgramFiles', 'C:/Program Files')) / 'nodejs' / 'node.exe'] if p.is_file()), None)


def atomic_status(value):
    temp = STATE.with_suffix('.tmp')
    temp.write_text(json.dumps(value, indent=2), encoding='utf-8')
    os.replace(temp, STATE)


def configure_log():
    LOGS.mkdir(exist_ok=True)
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s', handlers=[RotatingFileHandler(LOGS / 'service-manager.log', maxBytes=1_000_000, backupCount=5, encoding='utf-8')])


def pipe_output(name, stream):
    logger = logging.getLogger('fobe.child.' + name)
    logger.setLevel(logging.INFO); logger.propagate = False
    if not logger.handlers:
        logger.addHandler(RotatingFileHandler(LOGS / (name + '-supervisor.log'), maxBytes=1_000_000, backupCount=3, encoding='utf-8'))
    for line in iter(stream.readline, ''):
        logger.info('%s', line.rstrip())
    stream.close()


def backend_refresh_active(url):
    from urllib.request import build_opener, ProxyHandler
    try:
        with build_opener(ProxyHandler({})).open(url, timeout=5) as response:
            value = json.load(response).get('refresh_active')
            return value if isinstance(value, bool) else None
    except (OSError, ValueError, AttributeError):
        return None


def request_coordinated_refresh(base_url, due=None, *, timeout_seconds=3600):
    """Submit to the supervised backend; fragment validation stays in that process."""
    from urllib.error import HTTPError, URLError
    from urllib.request import build_opener, ProxyHandler
    headers = {'Content-Type': 'application/json'}
    if due: headers['X-Scheduled-Due'] = due
    opener = build_opener(ProxyHandler({}))
    try:
        request = Request(base_url + '/sync/refresh', data=b'{}', headers=headers, method='POST')
        with opener.open(request, timeout=10) as response: job = json.load(response)
    except HTTPError as error:
        return 75 if error.code == 409 else 1
    except (OSError, ValueError):
        return 1
    job_id = job.get('job_id')
    if not job_id: return 1
    deadline = time.monotonic() + timeout_seconds
    while time.monotonic() < deadline:
        try:
            with opener.open(base_url + '/sync/refresh/' + quote(job_id, safe=''), timeout=10) as response:
                result = json.load(response)
            if result.get('status') == 'COMPLETED': return 0
            if result.get('status') in ('FAILED', 'PARTIALLY_COMPLETED'): return 1
        except (OSError, ValueError):
            return 1
        time.sleep(2)
    return 1

def coordinated_schedule(db, now):
    from storage.coordinated_refresh import read_occurrence, MAX_ATTEMPTS
    due, upcoming = due_times(now); value = read_occurrence(db, due.isoformat())
    state = value or {}
    retry_at = state.get('next_retry_at')
    ready = not retry_at or datetime.fromisoformat(retry_at) <= now.astimezone(timezone.utc)
    return {'latest_due': due.isoformat(), 'next_due': upcoming.isoformat(),
            'satisfied': state.get('status') == 'COMPLETED', 'attempts': state.get('attempts', 0),
            'retry_ready': ready and state.get('attempts', 0) < MAX_ATTEMPTS, 'last_status': state.get('status')}


def run():
    configure_log(); load_dotenv(ROOT / '.env', override=False)
    global DB
    if os.getenv('FOBE_ASSET_DB'):
        DB = asset_database_path()
    if not PYTHON.is_file() or not (ROOT / '.env').is_file():
        logging.error('Virtual environment or root .env is missing.'); return 2
    sys.path.insert(0, str(ROOT))
    from storage.run_lock import owner_is_stale
    node = node_executable()
    host = os.getenv('FOBE_API_HOST', '127.0.0.1'); port = int(os.getenv('FOBE_API_PORT', '8001'))
    api_base = f'http://{host}:{port}'
    api_url = api_base + '/health'
    flags = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
    sync_result = {}
    children = {}; failures = {'api': 0, 'watcher': 0}; retry_at = {'api': 0., 'watcher': 0.}; sync_retry = 0.; sync_failures = 0; sync = None
    with InstanceLock(LOCK):
        STOP.unlink(missing_ok=True)
        job = WindowsJob()
        logging.info('Service controller started (PID %s).', os.getpid())
        try:
            while True:
                now = datetime.now(timezone.utc); mono = time.monotonic()
                try: schedule = coordinated_schedule(DB, now)
                except (sqlite3.Error, OSError) as error:
                    schedule = {'error': str(error), 'satisfied': None}; logging.error('Cannot read synchronization history: %s', error)
                for name in ('api', 'watcher'):
                    child = children.get(name)
                    if child and child.poll() is not None:
                        elapsed = mono - child.started_at
                        failures[name], delay = restart_backoff(failures[name], elapsed)
                        retry_at[name] = mono + delay
                        logging.warning('%s exited (%s); retry in %s seconds.', name, child.returncode, delay); del children[name]
                    if name in children or mono < retry_at[name] or STOP.exists(): continue
                    try:
                        if name == 'api' and port_open(host, port): raise RuntimeError('Configured API port is occupied; no process will be stopped.')
                        if name == 'watcher' and not node: raise RuntimeError('Node.js executable not found.')
                        if name == 'watcher' and not all(os.getenv(key) for key in ('GITHUB_TOKEN', 'REPO_OWNER', 'REPO_NAME')): raise RuntimeError('Watcher GitHub configuration is incomplete.')
                        if name == 'watcher' and watcher_exists(): raise RuntimeError('An existing watcher was detected; refusing a competing publisher.')
                        command = [str(PYTHON), str(API)] if name == 'api' else [node, str(WATCHER)]
                        child = subprocess.Popen(command, cwd=str(ROOT), stdout=subprocess.PIPE, stderr=subprocess.STDOUT, creationflags=flags, env=dict(os.environ, FOBE_MANAGED_JOB='1') if name == 'api' else None, text=True, encoding='utf-8', errors='replace')
                        job.add(child); child.started_at = mono; children[name] = child
                        threading.Thread(target=pipe_output, args=(name, child.stdout), daemon=True).start()
                        logging.info('Started %s process %s.', name, child.pid)
                    except (OSError, RuntimeError, subprocess.SubprocessError) as error:
                        failures[name] += 1; retry_at[name] = mono + min(300, 5 * 2 ** min(failures[name], 6)); logging.warning('%s unavailable: %s', name, error)
                if sync and not sync.is_alive():
                    code = sync_result.get('code', 1); sync = None
                    if code not in (0, 75): sync_failures += 1; sync_retry = mono + min(3600, 60 * 2 ** min(sync_failures - 1, 6))
                    else: sync_failures = 0; sync_retry = mono + 60
                    logging.info('Coordinated scheduled refresh returned %s.', code)
                if not STOP.exists() and sync is None and schedule.get('satisfied') is False and schedule.get('retry_ready') and mono >= sync_retry and health(api_url):
                    due = schedule['latest_due']
                    def run_scheduled(occurrence=due):
                        sync_result['code'] = request_coordinated_refresh(api_base, occurrence)
                    sync_result.clear()
                    sync = threading.Thread(target=run_scheduled, name='scheduled-refresh', daemon=True)
                    sync.start()
                    logging.info('Started coordinated refresh for %s.', due)
                atomic_status({'pid': os.getpid(), 'process_start': __import__('storage.run_lock', fromlist=['process_identity']).process_identity(os.getpid())[1], 'updated_at': now.isoformat(), 'services': {name: {'pid': child.pid, 'process_start': __import__('storage.run_lock', fromlist=['process_identity']).process_identity(child.pid)[1]} for name, child in children.items()}, 'api_healthy': health(api_url), 'sync_pid': None, 'coordinated_refresh_running': bool(sync and sync.is_alive()), 'schedule': schedule})
                if STOP.exists():
                    active_refresh = backend_refresh_active(api_url) if 'api' in children else False
                    if (sync is None or not sync.is_alive()) and not (ROOT / 'data' / 'asset_sync.lock').exists() and active_refresh is False:
                        logging.info('Shutdown requested; stopping owned services.'); break
                    logging.info('Shutdown deferred until scheduled synchronization completes.')
                time.sleep(10)
        finally:
            job.close(); STOP.unlink(missing_ok=True); STATE.unlink(missing_ok=True)
    return 0


def main():
    parser = argparse.ArgumentParser(); parser.add_argument('action', choices=['run', 'stop', 'status', 'sync-now'], nargs='?', default='run'); args = parser.parse_args()
    if args.action == 'sync-now':
        load_dotenv(ROOT / '.env', override=False)
        host = os.getenv('FOBE_API_HOST', '127.0.0.1'); port = int(os.getenv('FOBE_API_PORT', '8001'))
        return request_coordinated_refresh(f'http://{host}:{port}')
    if args.action == 'stop':
        if not STATE.exists(): print('No controller status found.'); return 1
        STOP.write_text('stop\n', encoding='utf-8'); print('Shutdown requested; an active scheduled synchronization will be allowed to finish.'); return 0
    if args.action == 'status':
        load_dotenv(ROOT / '.env', override=False)
        sys.path.insert(0, str(ROOT))
        from storage.run_lock import process_identity, owner_is_stale
        now = datetime.now(timezone.utc)
        status = {'controller': 'Unknown', 'fastapi_process': 'Unknown', 'watcher_process': 'Unknown'}
        try:
            saved = json.loads(STATE.read_text(encoding='utf-8'))
            updated = datetime.fromisoformat(saved['updated_at'])
            alive, identity = process_identity(int(saved['pid']))
            same = same_process_creation(saved.get('process_start'), identity)
            if alive is True and same is True and now - updated <= timedelta(seconds=90):
                status.update({'controller': 'Running', 'controller_pid': saved['pid']})
                for key in ('api', 'watcher'):
                    record = saved.get('services', {}).get(key)
                    label = 'fastapi_process' if key == 'api' else 'watcher_process'
                    if not record: status[label] = 'Waiting for dependency or restarting'
                    elif isinstance(record, dict):
                        child_alive, child_start = process_identity(int(record.get('pid', 0)))
                        status[label] = 'Running' if child_alive is True and same_process_creation(record.get('process_start'), child_start) is True else 'Unknown or stopped'
                    else: status[label] = 'Unknown (legacy process status)'
                status['managed_sync'] = 'Running' if saved.get('sync_pid') else 'Not running'
            elif alive is False or (alive is True and same is False):
                status['controller'] = 'Not running'
            else: status['controller'] = 'Unknown (stale status or process identity unavailable)'
        except (OSError, ValueError, KeyError, TypeError): status['controller'] = 'Unknown (status unavailable)'
        try:
            schedule = coordinated_schedule(DB, now)
            schedule['overdue'] = not schedule['satisfied']
            status['synchronization_schedule'] = schedule
        except (sqlite3.Error, OSError) as error:
            status['synchronization_schedule'] = {'state': 'Unknown', 'reason': type(error).__name__}
        log_path = Path(os.getenv('TUNNEL_LOG_PATH', 'logs/tunnel.log'))
        if not log_path.is_absolute(): log_path = ROOT / log_path
        status['tunnel_log'] = 'Available' if log_path.is_file() else 'Waiting for dependency'
        lock_path = ROOT / 'data' / 'asset_sync.lock'
        try:
            contents = lock_path.read_text(encoding='utf-8')
            status['synchronization_lock'] = 'Stale (recovery required)' if owner_is_stale(contents) else 'Active or ownership uncertain'
        except FileNotFoundError: status['synchronization_lock'] = 'Not present'
        except OSError: status['synchronization_lock'] = 'Unknown'
        host = os.getenv('FOBE_API_HOST', '127.0.0.1'); port = os.getenv('FOBE_API_PORT', '8001')
        status['fastapi_health'] = 'Healthy' if health(f'http://{host}:{port}/health') else 'Unknown or unavailable'
        status['node_red_health'] = 'Healthy' if health('http://127.0.0.1:1880/api/health') else 'Waiting for dependency or unavailable'
        try:
            config = json.loads((ROOT / 'config' / 'backend.json').read_text(encoding='utf-8'))
            api_url = str(config.get('apiBaseUrl', ''))
            status['public_api_health'] = ('Healthy' if health(api_url + '/health') else 'Unknown or unavailable') if api_url.startswith('https://') else 'Not configured'
        except (OSError, ValueError): status['public_api_health'] = 'Unknown (runtime configuration unavailable)'
        status['github_publication'] = publication_status(os.environ, locals().get('api_url', ''))
        status['last_synchronization_attempt'] = 'Unknown (attempt history is not persisted separately)'
        try:
            lines = (ROOT / 'data' / 'sync.log').read_text(encoding='utf-8', errors='replace').splitlines()
            for line in reversed(lines):
                match = re.match(r'^(\d{4}-\d{2}-\d{2} [\d:,]+).*Synchronization started', line)
                if match:
                    status['last_synchronization_attempt'] = match.group(1) + ' (local log time; excludes skipped attempts)'; break
        except OSError: pass
        status['recent_controller_errors'] = 'Unknown (controller log unavailable)'
        try:
            lines = (LOGS / 'service-manager.log').read_text(encoding='utf-8', errors='replace').splitlines()
            # Restrict status output to fixed categories; never copy arbitrary logged values.
            categories = {'Configured API port is occupied': 'API port conflict', 'existing watcher was detected': 'Existing watcher conflict', 'Node.js executable not found': 'Node.js unavailable', 'Watcher GitHub configuration is incomplete': 'Watcher configuration incomplete', 'Cannot read synchronization history': 'Synchronization history unavailable', 'Unable to start synchronization': 'Synchronization could not start', 'exited': 'Managed process exited'}
            errors = []
            for line in lines[-200:]:
                if ' ERROR ' not in line and ' WARNING ' not in line: continue
                label = next((value for key, value in categories.items() if key in line), 'Controller warning or error')
                errors.append(' '.join(line.split(' ', 2)[:2]) + ' ' + label)
            status['recent_controller_errors'] = errors[-5:] or []
        except OSError: pass
        try:
            task = subprocess.run(['schtasks.exe', '/Query', '/TN', 'FOBE Asset Management', '/FO', 'LIST'], capture_output=True, text=True, timeout=10, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
            status['scheduled_task'] = task.stdout.strip() if task.returncode == 0 else 'Unknown or not installed'
        except (OSError, subprocess.SubprocessError): status['scheduled_task'] = 'Unknown'
        print(json.dumps(status, indent=2)); return 0
    return run()

if __name__ == '__main__':
    try: sys.exit(main())
    except (RuntimeError, OSError) as error: print(str(error), file=sys.stderr); sys.exit(1)
