import sys,sqlite3
from pathlib import Path
from types import SimpleNamespace
import pytest
ROOT=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT));sys.path.insert(0,str(ROOT/'FOBE-API'))
from refresh_jobs import RefreshJobs, RefreshBusy
from storage.coordinated_refresh import begin_occurrence, finish_occurrence, read_occurrence, MAX_ATTEMPTS
@pytest.fixture
def root(tmp_path):
 (tmp_path/'data').mkdir(); sqlite3.connect(tmp_path/'data'/'asset_sync.db').close();return tmp_path

def test_success_due_is_durable_and_not_repeated(root):
 times=iter(['old','new']); commands=[]
 def runner(cmd,**kw):commands.append(cmd);return SimpleNamespace(returncode=0)
 jobs=RefreshJobs(root,lambda ok,stage,ifc:{'warnings':[]},lambda:next(times),runner=runner,spawn_thread=False,ifc_sync=lambda:{'status':'SUCCESS','revision':'a'*64},fragment_sync=lambda rev:{'status':'SUCCESS'})
 due='2026-11-30T04:00:00+08:00';result=jobs.start(scheduled_due=due)
 assert result['status']=='COMPLETED' and '--scheduled-due' in commands[0]
 assert read_occurrence(root/'data'/'asset_sync.db',due)['status']=='COMPLETED'
 with pytest.raises(RefreshBusy):jobs.start(scheduled_due=due)

def test_next_week_after_prior_partial_and_controller_restart(root):
 import importlib.util
 from datetime import datetime
 spec=importlib.util.spec_from_file_location('scheduler_next_week',ROOT/'scripts'/'service_manager.py')
 manager=importlib.util.module_from_spec(spec);spec.loader.exec_module(manager)
 path=root/'data'/'asset_sync.db'; old='2026-11-30T04:00:00+08:00'
 assert begin_occurrence(path,old)
 finish_occurrence(path,old,'PARTIALLY_COMPLETED',{'fragment':'FAILED'})
 with sqlite3.connect(path) as conn:
  conn.execute('update coordinated_refresh_occurrences set attempts=? where due=?',(MAX_ATTEMPTS,old))
  original=conn.execute('select * from coordinated_refresh_occurrences where due=?',(old,)).fetchone()
 now=datetime.fromisoformat('2026-12-07T04:00:00+08:00')
 schedule=manager.coordinated_schedule(path,now)
 assert schedule['latest_due']==now.isoformat() and schedule['retry_ready'] and not schedule['satisfied']
 calls=[]; moments=iter(['before','after'])
 def runner(command,**kwargs):calls.append('itemit');assert '--scheduled-due' in command;return SimpleNamespace(returncode=0)
 def ifc():calls.append('ifc');return {'status':'SUCCESS','revision':'a'*64}
 def fragments(revision):calls.append('fragments');return {'status':'SUCCESS'}
 def compare(ok,stage,inventory):calls.append('comparison');return {'warnings':[]}
 def profiles():calls.append('profiles');return {'status':'SUCCESS','attempted_at':'x','last_sync_started_at':'x'}
 jobs=RefreshJobs(root,compare,lambda:next(moments),runner=runner,spawn_thread=False,ifc_sync=ifc,fragment_sync=fragments,profile_status=profiles)
 result=jobs.start(scheduled_due=schedule['latest_due'])
 assert result['status']=='COMPLETED' and calls==['itemit','profiles','ifc','fragments','comparison']
 assert read_occurrence(path,now.isoformat())['status']=='COMPLETED'
 restarted=manager.coordinated_schedule(path,now)
 assert restarted['satisfied']
 with pytest.raises(RefreshBusy):jobs.start(scheduled_due=now.isoformat())
 assert calls==['itemit','profiles','ifc','fragments','comparison']
 with sqlite3.connect(path) as conn:
  assert conn.execute('select * from coordinated_refresh_occurrences where due=?',(old,)).fetchone()==original

def test_failed_occurrence_persists_and_bounds_retries(root):
 path=root/'data'/'asset_sync.db';due='due'
 assert begin_occurrence(path,due)
 assert not begin_occurrence(path,due)
 finish_occurrence(path,due,'PARTIALLY_COMPLETED',{'ifc':'failed'})
 record=read_occurrence(path,due);assert record['attempts']==1 and record['next_retry_at']
 assert not begin_occurrence(path,due)
 with sqlite3.connect(path) as conn:conn.execute("update coordinated_refresh_occurrences set attempts=?,next_retry_at=NULL where due=?",(MAX_ATTEMPTS,due))
 assert not begin_occurrence(path,due)

def test_scheduled_76_reuses_completed_itemit(root):
 times=iter(['same','same']);calls=[]
 def runner(cmd,**kw):calls.append(cmd);return SimpleNamespace(returncode=76)
 jobs=RefreshJobs(root,lambda ok,stage,ifc:{'warnings':[]},lambda:next(times),runner=runner,spawn_thread=False,ifc_sync=lambda:{'status':'UNCHANGED','revision':'a'*64},fragment_sync=lambda rev:{'status':'SUCCESS'})
 assert jobs.start(scheduled_due='due')['status']=='COMPLETED'
 assert len(calls)==1 and '--scheduled-due' in calls[0]


def test_recovery_after_owner_exit_retains_attempts(root,monkeypatch):
    path=root/'data'/'asset_sync.db'; due='due'; assert begin_occurrence(path,due)
    monkeypatch.setattr('storage.coordinated_refresh.owner_is_stale',lambda value:True)
    assert begin_occurrence(path,due)
    assert read_occurrence(path,due)['attempts']==2

def test_partial_retry_reuses_itemit_and_retries_profile(root):
    due='due'; path=root/'data'/'asset_sync.db'; assert begin_occurrence(path,due)
    finish_occurrence(path,due,'PARTIALLY_COMPLETED',{})
    with sqlite3.connect(path) as conn:conn.execute('update coordinated_refresh_occurrences set next_retry_at=NULL where due=?',(due,))
    times=iter(['same','same']); calls=[]; state={'status':'FAILED'}
    def runner(cmd,**kwargs):
        calls.append(cmd)
        if '--profiles-only' in cmd: state['status']='SUCCESS';return SimpleNamespace(returncode=0)
        return SimpleNamespace(returncode=76)
    def profile():return {'status':state['status'],'attempted_at':'x','last_sync_started_at':'x'}
    jobs=RefreshJobs(root,lambda ok,stage,ifc:{'warnings':[]},lambda:next(times),runner=runner,spawn_thread=False,ifc_sync=lambda:{'status':'UNCHANGED','revision':'a'*64},fragment_sync=lambda rev:{'status':'SUCCESS'},profile_status=profile)
    result=jobs.start(scheduled_due=due)
    assert result['status']=='COMPLETED' and result['profile_outcome']['status']=='SUCCESS'
    assert len(calls)==2 and '--scheduled-due' in calls[0] and '--profiles-only' in calls[1]


def test_manual_and_scheduled_jobs_do_not_overlap(root):
    import threading
    entered=threading.Event();release=threading.Event();times=iter(['old','new'])
    def runner(*args,**kwargs): entered.set(); assert release.wait(5);return SimpleNamespace(returncode=0)
    jobs=RefreshJobs(root,lambda ok,stage:{'warnings':[]},lambda:next(times),runner=runner)
    job=jobs.start()
    try:
        assert entered.wait(5)
        with pytest.raises(RefreshBusy):jobs.start(scheduled_due='due')
        assert read_occurrence(root/'data'/'asset_sync.db','due') is None
    finally:
        release.set()
    import time
    for _ in range(100):
        if jobs.get(job['job_id'])['status']=='COMPLETED':break
        time.sleep(.02)
    assert jobs.get(job['job_id'])['status']=='COMPLETED'

def test_controller_http_submission_and_missed_schedule(root,monkeypatch):
    import importlib.util,json,threading
    from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
    from datetime import datetime
    spec=importlib.util.spec_from_file_location('scheduler_for_test', ROOT/'scripts'/'service_manager.py')
    manager=importlib.util.module_from_spec(spec);spec.loader.exec_module(manager)
    seen=[]
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            seen.append(self.headers.get('X-Scheduled-Due'));self.send_response(202);self.end_headers();self.wfile.write(b'{"job_id":"a"}')
        def do_GET(self):
            self.send_response(200);self.end_headers();self.wfile.write(b'{"status":"COMPLETED"}')
        def log_message(self,*args):pass
    server=ThreadingHTTPServer(('127.0.0.1',0),Handler);threading.Thread(target=server.serve_forever,daemon=True).start()
    try:
        monkeypatch.setattr(manager.time,'sleep',lambda _:None)
        now=datetime.fromisoformat('2026-12-01T12:00:00+08:00');schedule=manager.coordinated_schedule(root/'data'/'asset_sync.db',now)
        assert schedule['latest_due']=='2026-11-30T04:00:00+08:00' and schedule['retry_ready']
        assert manager.request_coordinated_refresh('http://127.0.0.1:'+str(server.server_port),schedule['latest_due'])==0
        assert seen==[schedule['latest_due']]
    finally:server.shutdown();server.server_close()


def test_stale_fragment_does_not_complete_occurrence(root):
    moments=iter(['old','new'])
    jobs=RefreshJobs(root,lambda ok,stage,ifc:{'warnings':[]},lambda:next(moments),runner=lambda *a,**k:SimpleNamespace(returncode=0),spawn_thread=False,ifc_sync=lambda:{'status':'UNCHANGED','revision':'a'*64},fragment_sync=lambda rev:{'status':'SUCCESS','models':[{'status':'IFC_CHANGED_FRAGMENT_UNCHANGED'}]})
    due='due'; result=jobs.start(scheduled_due=due)
    assert result['status']=='PARTIALLY_COMPLETED'
    assert read_occurrence(root/'data'/'asset_sync.db',due)['status']=='PARTIALLY_COMPLETED'


def test_real_process_crash_allows_occurrence_recovery(root):
    import os,subprocess,time
    path=root/'data'/'asset_sync.db'; due='due'
    script="from storage.coordinated_refresh import begin_occurrence;import sys,time;print(begin_occurrence(sys.argv[1],sys.argv[2]),flush=True);time.sleep(60)"
    env=dict(os.environ); env['PYTHONPATH']=str(ROOT)
    child=subprocess.Popen([sys.executable,'-c',script,str(path),due],stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True,env=env)
    try:
        assert child.stdout.readline().strip()=='True'
        assert not begin_occurrence(path,due)
    finally:
        child.terminate();child.wait(timeout=10)
    assert begin_occurrence(path,due)
    assert read_occurrence(path,due)['attempts']==2


def test_controller_treats_running_refresh_as_busy(root):
    import importlib.util, threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    spec=importlib.util.spec_from_file_location('scheduler_busy_test',ROOT/'scripts'/'service_manager.py');manager=importlib.util.module_from_spec(spec);spec.loader.exec_module(manager)
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):self.send_response(409);self.end_headers()
        def do_GET(self):self.send_response(200);self.end_headers();self.wfile.write(b'{"refresh_active":true}')
        def log_message(self,*args):pass
    server=ThreadingHTTPServer(('127.0.0.1',0),Handler);threading.Thread(target=server.serve_forever,daemon=True).start()
    try:
        base='http://127.0.0.1:'+str(server.server_port)
        assert manager.request_coordinated_refresh(base)==75
        assert manager.backend_refresh_active(base+'/health') is True
    finally:server.shutdown();server.server_close()


def test_json_provider_keeps_itemit_sync_but_never_marks_full_workflow_complete(root):
    moments=iter(['old','new']); calls=[]
    jobs=RefreshJobs(root,lambda ok,stage:{'warnings':[]},lambda:next(moments),runner=lambda *a,**k:calls.append(a) or SimpleNamespace(returncode=0),spawn_thread=False)
    result=jobs.start(scheduled_due='due')
    assert len(calls)==1 and result['itemit_outcome']['status']=='SUCCESS'
    assert result['status']=='PARTIALLY_COMPLETED' and result['fragment_outcome']['status']=='SKIPPED'
    assert read_occurrence(root/'data'/'asset_sync.db','due')['status']=='PARTIALLY_COMPLETED'
