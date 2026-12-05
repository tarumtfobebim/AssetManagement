from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
import subprocess
import threading
import sqlite3
import pytest
from fastapi import HTTPException
import main as api
from refresh_jobs import RefreshBusy, RefreshJobs


@pytest.fixture(autouse=True)
def isolated_owner_probe(monkeypatch):
    # Fixture PIDs must never be interpreted as real local process identities.
    monkeypatch.setattr('refresh_jobs.owner_is_stale', lambda contents: False)


def test_success_runs_check_after_confirmed_sync(tmp_path):
    times = iter(['old', 'new'])
    stages = []
    def check(ok, stage):
        stages.append(ok); stage('CHECKING_MAPPINGS')
        return {'checked': 2, 'ifc_retrieved_at': 'now', 'warnings': []}
    jobs = RefreshJobs(tmp_path, check, lambda: next(times), runner=lambda *a, **kw: SimpleNamespace(returncode=0), spawn_thread=False)
    result = jobs.start()
    assert result['status'] == 'COMPLETED' and result['summary']['checked'] == 2
    assert result['last_successful_itemit_sync'] == 'new' and stages == [True]


@pytest.mark.parametrize('itemit_ok,ifc_ok', [(True, True), (True, False), (False, True), (False, False)])
def test_independent_ifc_outcomes_reach_pinned_comparison(tmp_path, itemit_ok, ifc_ok):
    times = iter(['old', 'new' if itemit_ok else 'old'])
    seen = []
    def ifc_sync():
        if not ifc_ok: raise RuntimeError('private error must not be exposed')
        return {'status': 'UNCHANGED', 'revision': 'a' * 64}
    def compare(ok, stage, ifc):
        seen.append((ok, ifc))
        return {'warnings': []}
    jobs = RefreshJobs(tmp_path, compare, lambda: next(times), runner=lambda *a, **kw: SimpleNamespace(returncode=0 if itemit_ok else 1), spawn_thread=False, ifc_sync=ifc_sync)
    result = jobs.start()
    assert seen[0][0] is itemit_ok
    assert seen[0][1]['revision'] == ('a' * 64 if ifc_ok else None)
    assert result['ifc_outcome']['status'] == ('UNCHANGED' if ifc_ok else 'FAILED')
    assert result['itemit_outcome']['status'] == ('SUCCESS' if itemit_ok else 'FAILED')
    assert result['comparison_outcome'] == 'SUCCESS'
    assert result['status'] == ('COMPLETED' if itemit_ok and ifc_ok else 'FAILED' if not itemit_ok and not ifc_ok else 'PARTIALLY_COMPLETED')
    assert 'private error' not in str(result)


def test_successful_ifc_activation_is_preserved_if_comparison_fails(tmp_path):
    times = iter(['old', 'new'])
    def compare(*args): raise RuntimeError('Firestore unavailable')
    jobs = RefreshJobs(tmp_path, compare, lambda: next(times), runner=lambda *a, **kw: SimpleNamespace(returncode=0), spawn_thread=False,
                       ifc_sync=lambda: {'status': 'SUCCESS', 'revision': 'a' * 64})
    result = jobs.start()
    assert result['status'] == 'FAILED' and result['comparison_outcome'] == 'FAILED'
    assert result['ifc_outcome'] == {'status': 'SUCCESS', 'revision': 'a' * 64}


@pytest.mark.parametrize('runner', [lambda *a, **kw: SimpleNamespace(returncode=1), lambda *a, **kw: SimpleNamespace(returncode=75), lambda *a, **kw: (_ for _ in ()).throw(subprocess.TimeoutExpired('sync', 1))])
def test_failed_or_timed_out_sync_never_claims_success(tmp_path, runner):
    observed = []
    def check(ok, stage):
        observed.append(ok)
        return {'warnings': ['IFC unavailable'], 'ifc_retrieved_at': None}
    jobs = RefreshJobs(tmp_path, check, lambda: 'old', runner=runner, spawn_thread=False)
    result = jobs.start()
    assert result['status'] == 'PARTIALLY_COMPLETED' and observed == [False] and result['warnings']


def test_success_exit_without_new_sync_is_not_success(tmp_path):
    jobs = RefreshJobs(tmp_path, lambda ok, stage: {'warnings': [], 'sync_ok': ok}, lambda: 'old', runner=lambda *a, **kw: SimpleNamespace(returncode=0), spawn_thread=False)
    result = jobs.start()
    assert result['status'] == 'PARTIALLY_COMPLETED' and result['summary']['sync_ok'] is False


def test_existing_scheduled_lock_waits_for_success(tmp_path):
    (tmp_path / 'data').mkdir()
    lock = tmp_path / 'data' / 'asset_sync.lock'
    lock.write_text('{"pid": 12, "started_at": "run-1"}')
    calls = []
    def wait(_): lock.unlink()
    jobs = RefreshJobs(tmp_path, lambda ok, stage: {'warnings': [], 'sync_ok': ok}, lambda: 'new', completed_run=lambda owner: calls.append(owner) or 'new', runner=lambda *a, **kw: pytest.fail('must not start a second sync'), sleep=wait, spawn_thread=False)
    result = jobs.start()
    assert result['status'] == 'COMPLETED' and calls == ['run-1'] and result['summary']['sync_ok']


def test_proven_stale_lock_launches_guarded_synchronizer(tmp_path, monkeypatch):
    (tmp_path / 'data').mkdir()
    lock = tmp_path / 'data' / 'asset_sync.lock'
    lock.write_text('{"pid": 12, "started_at": "old"}')
    monkeypatch.setattr('refresh_jobs.owner_is_stale', lambda contents: True)
    calls = []
    def runner(*args, **kwargs):
        calls.append('started')
        lock.unlink()
        return SimpleNamespace(returncode=0)
    times = iter(['old', 'new'])
    jobs = RefreshJobs(tmp_path, lambda ok, stage: {'warnings': [], 'sync_ok': ok}, lambda: next(times), runner=runner, spawn_thread=False)
    result = jobs.start()
    assert calls == ['started'] and result['status'] == 'COMPLETED' and result['summary']['sync_ok']


def test_existing_sync_failure_runs_partial_ifc_check(tmp_path):
    (tmp_path / 'data').mkdir()
    lock = tmp_path / 'data' / 'asset_sync.lock'
    lock.write_text('{"pid": 12, "started_at": "failed-run"}')
    calls = []
    jobs = RefreshJobs(tmp_path, lambda ok, stage: calls.append(ok) or {'warnings': []}, lambda: 'old', completed_run=lambda owner: None, sleep=lambda _: lock.unlink(), spawn_thread=False)
    assert jobs.start()['status'] == 'PARTIALLY_COMPLETED' and calls == [False]


def test_replaced_lock_is_not_mistaken_for_original_run(tmp_path):
    (tmp_path / 'data').mkdir()
    lock = tmp_path / 'data' / 'asset_sync.lock'
    lock.write_text('{"pid": 12, "started_at": "first"}')
    def wait(_): lock.write_text('{"pid": 13, "started_at": "second"}')
    calls = []
    jobs = RefreshJobs(tmp_path, lambda ok, stage: calls.append(ok) or {'warnings': []}, lambda: 'old', completed_run=lambda owner: pytest.fail('must not trust replaced lock'), sleep=wait, spawn_thread=False)
    assert jobs.start()['status'] == 'PARTIALLY_COMPLETED' and calls == [False]


def test_competing_sync_after_launch_is_waited_for(tmp_path):
    (tmp_path / 'data').mkdir()
    lock = tmp_path / 'data' / 'asset_sync.lock'
    def runner(*args, **kwargs):
        lock.write_text('{"pid": 12, "started_at": "competitor"}')
        return SimpleNamespace(returncode=75)
    jobs = RefreshJobs(tmp_path, lambda ok, stage: {'warnings': []}, lambda: 'new', completed_run=lambda owner: owner == 'competitor', runner=runner, sleep=lambda _: lock.unlink(), spawn_thread=False)
    assert jobs.start()['status'] == 'COMPLETED'


def test_duplicate_manual_request_while_waiting(tmp_path):
    (tmp_path / 'data').mkdir()
    lock = tmp_path / 'data' / 'asset_sync.lock'
    lock.write_text('{"pid": 12, "started_at": "scheduled"}')
    waiting, release = threading.Event(), threading.Event()
    def wait(_):
        waiting.set(); release.wait(3); lock.unlink(missing_ok=True)
    jobs = RefreshJobs(tmp_path, lambda ok, stage: {'warnings': []}, lambda: 'new', completed_run=lambda owner: True, sleep=wait)
    jobs.start()
    assert waiting.wait(3)
    assert jobs.get()['status'] == 'WAITING_FOR_SYNC'
    with pytest.raises(RefreshBusy): jobs.start()
    release.set()


def test_completion_marker_requires_existing_success_record(tmp_path):
    from storage.database import mark_sync_process_completed, record_successful_sync
    db = tmp_path / 'isolated.db'
    record_successful_sync('run', 1, 1, 0, 0, db_path=db)
    with pytest.raises(RuntimeError): mark_sync_process_completed('other', db_path=db)
    mark_sync_process_completed('run', db_path=db)
    with sqlite3.connect(db) as conn:
        assert conn.execute('SELECT process_completed_at FROM sync_runs').fetchone()[0]


@pytest.mark.parametrize('contents', ['1234', '99999999', ''])
def test_existing_lock_is_never_removed_even_if_owner_is_unknown(tmp_path, contents, monkeypatch):
    (tmp_path / 'data').mkdir()
    lock = tmp_path / 'data' / 'asset_sync.lock'
    lock.write_text(contents)
    now = [0]
    calls = []
    jobs = RefreshJobs(tmp_path, lambda ok, stage: calls.append(ok) or {'warnings': []}, lambda: 'old', sleep=lambda _: now.__setitem__(0, 2), monotonic=lambda: now[0], spawn_thread=False)
    monkeypatch.setenv('FOBE_MANUAL_SYNC_TIMEOUT_SECONDS', '1')
    assert jobs.start()['status'] == 'PARTIALLY_COMPLETED' and calls == [False]
    assert lock.read_text() == contents


def test_concurrent_refresh_starts_only_one_job(tmp_path):
    started, release = threading.Event(), threading.Event()
    def runner(*args, **kwargs):
        started.set(); release.wait(3); return SimpleNamespace(returncode=1)
    jobs = RefreshJobs(tmp_path, lambda ok, stage: {'warnings': []}, lambda: None, runner=runner)
    first = jobs.start(); assert started.wait(3)
    with pytest.raises(RefreshBusy): jobs.start()
    assert first['job_id'] == jobs.get()['job_id']
    release.set()


def test_refresh_security_disabled_and_bad_token(monkeypatch):
    monkeypatch.delenv('FOBE_MANUAL_REFRESH_ENABLED', raising=False)
    assert api.refresh_capability(None) == {'available': False}
    with pytest.raises(HTTPException) as error: api.start_refresh(None)
    assert error.value.status_code == 403
    monkeypatch.setenv('FOBE_MANUAL_REFRESH_ENABLED', 'true')
    monkeypatch.setenv('FOBE_ENABLE_MAPPING_WRITES', 'true')
    monkeypatch.setenv('FOBE_VERIFICATION_TOKEN', 'secret')
    assert api.refresh_capability(None) == {'available': True}
    assert api.refresh_capability('secret') == {'available': True}
    assert api.verification_capability(None) == {'can_read': True, 'can_verify': True}
    assert api.verification_capability('secret') == {'can_read': True, 'can_verify': True}


@pytest.mark.parametrize('sync_ok,bundle', [(False, {'revision': 'r', 'retrieved_at': 't', 'models': {}}), (True, None)])
def test_failed_source_never_supplies_deletion_evidence(monkeypatch, sync_ok, bundle):
    calls = []
    class Store:
        def list(self): return [{'model_key': 'black', 'ifc_global_id': 'g', 'itemit_item_id': 'i'}]
        def check_verification(self, model, guid, latest, available, version, index):
            calls.append((latest, available))
            return {'verification_status': 'UNABLE_TO_VERIFY'}
    monkeypatch.setattr(api, 'mapping_store', lambda: Store())
    monkeypatch.setattr(api, 'load_verification_bundle', lambda: bundle)
    monkeypatch.setattr(api, 'source_snapshots', lambda *args: ({'ifc': None, 'itemit': None}, {'ifc': True, 'itemit': True}))
    summary = api.refresh_check(sync_ok, lambda stage: None)
    assert summary['unavailable'] == 1
    assert calls[0][1]['itemit' if not sync_ok else 'ifc'] is False


def test_profile_failure_does_not_report_complete_and_preserves_mapping_check(tmp_path):
    times = iter(['old', 'new'])
    seen = []
    jobs = RefreshJobs(tmp_path, lambda ok,stage: seen.append(ok) or {'warnings': []}, lambda: next(times),
        runner=lambda *args,**kwargs: SimpleNamespace(returncode=0), spawn_thread=False,
        profile_status=lambda: {'status':'FAILED','attempted_at':'run','last_sync_started_at':'run'})
    result = jobs.start()
    assert result['status'] == 'PARTIALLY_COMPLETED'
    assert result['profile_outcome']['status'] == 'FAILED' and seen == [True]
    assert any('profile enrichment' in warning for warning in result['warnings'])

def test_stale_profile_success_does_not_satisfy_current_sync(tmp_path):
    times=iter(['old','new'])
    jobs=RefreshJobs(tmp_path, lambda ok,stage: {'warnings': []}, lambda: next(times),
        runner=lambda *args,**kwargs: SimpleNamespace(returncode=0), spawn_thread=False,
        profile_status=lambda: {'status':'SUCCESS','attempted_at':'old','last_sync_started_at':'new'})
    assert jobs.start()['profile_outcome']['status']=='FAILED'
