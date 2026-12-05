from types import SimpleNamespace
import sqlite3
import subprocess
import sys
import threading
from pathlib import Path

import ifcopenshell
import ifcopenshell.guid
import pytest
from fastapi.testclient import TestClient

import main
import fragment_store
from fragment_store import FragmentStore
from ifc_sync import IfcSynchronizer
from refresh_jobs import RefreshJobs
from storage.run_lock import SyncAlreadyRunning, SyncRunLock


@pytest.fixture
def fixture(tmp_path):
    source = tmp_path / 'ifc'; source.mkdir()
    fragments = tmp_path / 'fragments'; fragments.mkdir()
    model = ifcopenshell.file(schema='IFC4')
    wall = model.create_entity('IfcWall', GlobalId=ifcopenshell.guid.new(), Name='Wall')
    model.write(str(source / 'Room One.ifc'))
    sync = IfcSynchronizer(tmp_path / 'ifc.db', source)
    first = sync.synchronize()['revision']
    (fragments / 'Room One.frag').write_bytes(b'first fragment')
    return sync, source, fragments, model, wall, first, FragmentStore(sync.inventory, fragments, tmp_path / 'store')


def test_snapshot_reuse_fragment_only_and_historical_version(fixture):
    sync, _, fragments, _, _, revision, store = fixture
    first = store.synchronize(revision); version = first['models'][0]['version']
    assert first['status'] == 'SUCCESS'
    metadata = store.metadata(revision, 'Room One', version)
    assert metadata['status'] == 'UNVERIFIED' and store.binary(metadata).read_bytes() == b'first fragment'
    assert store.synchronize(revision)['models'][0]['version'] == version
    assert len(list(store.store.iterdir())) == 1
    (fragments / 'Room One.frag').write_bytes(b'second fragment')
    replacement = store.synchronize(revision)['models'][0]['version']
    assert replacement != version and store.metadata(revision, 'Room One')['version'] == replacement
    assert store.binary(store.metadata(revision, 'Room One', version)).read_bytes() == b'first fragment'
    assert store.binary(store.metadata(revision, 'Room One', replacement)).read_bytes() == b'second fragment'
    assert len(list(store.store.iterdir())) == 2


def test_startup_revalidates_existing_without_writes_or_network(fixture, monkeypatch):
    sync, source, fragments, _, _, revision, store = fixture
    version = store.synchronize(revision)['models'][0]['version']
    monkeypatch.setenv('FOBE_IFC_SYNC_DB', str(sync.inventory.path))
    monkeypatch.setenv('IFC_SOURCE_DIR', str(source))
    monkeypatch.setenv('FOBE_FRAGMENT_SOURCE_DIR', str(fragments))
    monkeypatch.setenv('FOBE_FRAGMENT_STORE_DIR', str(store.store))
    import socket
    original_connect = socket.socket.connect
    def local_only(sock, address):
        if isinstance(address, tuple) and address[0] in ('127.0.0.1', '::1'):
            return original_connect(sock, address)
        pytest.fail('unexpected external network request')
    monkeypatch.setattr(socket.socket, 'connect', local_only)
    with sync.inventory.connect() as conn:
        before = tuple(conn.execute('SELECT count(*) FROM ' + name).fetchone()[0] for name in ('ifc_revisions', 'ifc_fragment_associations', 'ifc_fragment_sync_attempts'))
    fragment_store.invalidate_fragment_availability(sync.inventory.path)
    with TestClient(main.app) as client:
        result = client.get(f'/ifc/revisions/{revision}/models/Room%20One/fragment/metadata').json()
        assert result['available'] and result['version'] == version
    with sync.inventory.connect() as conn:
        after = tuple(conn.execute('SELECT count(*) FROM ' + name).fetchone()[0] for name in ('ifc_revisions', 'ifc_fragment_associations', 'ifc_fragment_sync_attempts'))
    assert before == after and sync.inventory.active_revision() == revision


@pytest.mark.parametrize('damage', ['missing_fragment', 'corrupt_fragment', 'corrupt_snapshot', 'changed_ifc', 'extra_ifc', 'missing_ifc'])
def test_startup_revalidation_rejects_changed_or_missing_sources(fixture, damage):
    sync, source, fragments, _, _, revision, store = fixture
    version = store.synchronize(revision)['models'][0]['version']
    metadata = store.metadata(revision, 'Room One', version)
    if damage == 'missing_fragment': (fragments / 'Room One.frag').unlink()
    elif damage == 'corrupt_fragment': (fragments / 'Room One.frag').write_bytes(b'changed')
    elif damage == 'corrupt_snapshot': (store.store / metadata['fragment_sha256']).write_bytes(b'corrupt')
    elif damage == 'changed_ifc': (source / 'Room One.ifc').write_bytes(b'changed')
    elif damage == 'extra_ifc': (source / 'Another.ifc').write_bytes(b'extra')
    else: (source / 'Room One.ifc').unlink()
    assert not store.revalidate_existing(source)
    assert store.metadata(revision, 'Room One')['attempt_status'] == 'VALIDATION_REQUIRED'
    assert sync.inventory.active_revision() == revision
    assert store.metadata(revision, 'Room One', version)['version'] == version


def test_startup_revalidation_fails_closed_when_sync_lock_is_held(fixture):
    sync, source, _, _, _, revision, store = fixture
    store.synchronize(revision)
    with SyncRunLock(sync.inventory.path.with_suffix('.lock')):
        assert not store.revalidate_existing(source)
        assert store.metadata(revision, 'Room One')['attempt_status'] == 'VALIDATION_REQUIRED'
    assert store.revalidate_existing(source)


def test_startup_without_database_does_not_create_it(tmp_path, monkeypatch):
    db = tmp_path / 'missing' / 'ifc.db'
    monkeypatch.setenv('FOBE_IFC_SYNC_DB', str(db))
    with TestClient(main.app) as client:
        assert client.get('/ifc/revisions/active').status_code == 503
    assert not db.exists()


def test_ifc_only_update_missing_and_recovery(fixture, monkeypatch):
    sync, source, fragments, model, wall, first, store = fixture
    first_version = store.synchronize(first)['models'][0]['version']
    wall.Name = 'Changed'; model.write(str(source / 'Room One.ifc'))
    second = sync.synchronize()['revision']
    changed = store.synchronize(second)['models'][0]
    assert changed['status'] == 'IFC_CHANGED_FRAGMENT_UNCHANGED'
    assert store.synchronize(second)['models'][0]['status'] == 'IFC_CHANGED_FRAGMENT_UNCHANGED'
    (fragments / 'Room One.frag').unlink()
    missing = store.synchronize(second)
    assert missing['status'] == 'FAILED'
    assert sync.inventory.active_revision() == second
    unavailable = store.metadata(second, 'Room One')
    missing_version = missing['models'][0]['version']
    assert unavailable['status'] == 'UNAVAILABLE' and unavailable['previous']['version'] == changed['version']
    assert unavailable['previous']['stale'] is True
    assert unavailable['version'] is None and unavailable['attempt_status'] == 'FAILED'
    assert store.synchronize(second)['models'][0]['version'] == missing_version
    assert store.metadata(second, 'Room One')['previous']['version'] == changed['version']
    assert store.binary(store.metadata(first, 'Room One', first_version)).read_bytes() == b'first fragment'
    (fragments / 'Room One.frag').write_bytes(b'new fragment')
    assert store.synchronize(second)['models'][0]['status'] == 'UNVERIFIED'
    assert store.metadata(second, 'Room One')['version'] != missing_version


def test_changed_candidate_does_not_replace_previous_snapshot(fixture, monkeypatch):
    _, _, fragments, _, _, revision, store = fixture
    old = store.synchronize(revision)['models'][0]['version']
    original = fragment_store.file_hash
    monkeypatch.setattr(fragment_store, 'file_hash', lambda path: '0' * 64 if path == fragments / 'Room One.frag' else original(path))
    result = store.synchronize(revision)
    assert result['status'] == 'FAILED'
    assert store.metadata(revision, 'Room One')['previous']['version'] == old
    assert store.binary(store.metadata(revision, 'Room One', old)).read_bytes() == b'first fragment'


def test_fragment_endpoints_require_immutable_version_and_preserve_bytes(fixture, monkeypatch):
    sync, _, fragments, _, _, revision, store = fixture
    version = store.synchronize(revision)['models'][0]['version']
    monkeypatch.setenv('FOBE_IFC_SYNC_DB', str(sync.inventory.path))
    monkeypatch.setenv('FOBE_FRAGMENT_STORE_DIR', str(store.store))
    client = TestClient(main.app)
    base = f'/ifc/revisions/{revision}/models/Room%20One/fragment'
    metadata = client.get(base + '/metadata')
    assert metadata.status_code == 200 and metadata.json()['associationStatus'] == 'UNVERIFIED'
    assert metadata.json()['version'] == version and metadata.headers['cache-control'] == 'no-store'
    assert client.get(base).status_code == 400
    response = client.get(base, params={'version': version})
    assert response.status_code == 200 and response.content == b'first fragment'
    assert response.headers['content-type'] == 'application/octet-stream' and 'immutable' in response.headers['cache-control']
    assert client.get(base, params={'version': version}, headers={'If-None-Match': response.headers['etag']}).status_code == 304
    assert client.get(base, params={'version': 'z' * 64}).status_code == 400
    assert client.get(f'/ifc/revisions/{revision}/models/..%2Fsecret/fragment', params={'version': version}).status_code in (400, 404)
    assert client.get(base, params={'version': 'a' * 64}).status_code == 404
    (fragments / 'Room One.frag').unlink(); missing_version = store.synchronize(revision)['models'][0]['version']
    unavailable = client.get(base + '/metadata').json()
    assert unavailable['available'] is False and unavailable['previous']['version'] == version and unavailable['previous']['stale'] is True
    assert unavailable['version'] is None and unavailable['attemptStatus'] == 'FAILED'
    assert client.get(base, params={'version': missing_version}).status_code == 404
    assert client.get(base, params={'version': version}).content == b'first fragment'


def test_refresh_reports_fragment_failure_without_losing_ifc_comparison(tmp_path):
    checks = []; times = iter(['old', 'new'])
    jobs = RefreshJobs(tmp_path, lambda ok, stage, outcome: checks.append((ok, outcome)) or {}, lambda: next(times),
                       runner=lambda *args, **kwargs: SimpleNamespace(returncode=0), spawn_thread=False,
                       ifc_sync=lambda: {'status': 'SUCCESS', 'revision': 'a' * 64},
                       fragment_sync=lambda revision: {'status': 'INCOMPLETE', 'models': []})
    job = jobs.start()
    assert job['status'] == 'PARTIALLY_COMPLETED' and job['fragment_outcome']['status'] == 'INCOMPLETE'
    assert job['itemit_outcome']['status'] == 'SUCCESS' and job['ifc_outcome']['status'] == 'SUCCESS'
    assert checks[0][0] is True and checks[0][1]['revision'] == 'a' * 64


def test_refresh_skips_fragments_if_ifc_fails(tmp_path):
    checks = []; calls = []; times = iter(['old', 'new'])
    def failed_ifc(): raise RuntimeError('unavailable')
    jobs = RefreshJobs(tmp_path, lambda ok, stage, outcome: checks.append(outcome) or {}, lambda: next(times),
                       runner=lambda *args, **kwargs: SimpleNamespace(returncode=0), spawn_thread=False,
                       ifc_sync=failed_ifc, fragment_sync=lambda revision: calls.append(revision))
    job = jobs.start()
    assert job['status'] == 'PARTIALLY_COMPLETED' and job['fragment_outcome']['status'] == 'SKIPPED'
    assert job['itemit_outcome']['status'] == 'SUCCESS' and checks[0]['status'] == 'FAILED' and not calls


def test_refresh_uses_existing_association_when_ifc_source_fails(tmp_path):
    checks = []; calls = []; times = iter(['old', 'new']); revision = 'a' * 64
    jobs = RefreshJobs(tmp_path, lambda ok, stage, outcome: checks.append(outcome) or {}, lambda: next(times),
                       runner=lambda *args, **kwargs: SimpleNamespace(returncode=0), spawn_thread=False,
                       ifc_sync=lambda: (_ for _ in ()).throw(RuntimeError('source unavailable')),
                       active_ifc_revision=lambda: revision,
                       fragment_sync=lambda value: calls.append(value) or {'status': 'SUCCESS', 'models': [{'status': 'UNVERIFIED'}]})
    job = jobs.start()
    assert job['ifc_outcome']['status'] == 'FAILED'
    assert job['fragment_outcome']['status'] == 'SUCCESS' and calls == [revision]
    assert checks[0]['status'] == 'FAILED'


def test_failed_before_publication_is_visible_to_new_client_and_recovers(fixture, monkeypatch):
    sync, _, _, _, _, revision, store = fixture
    old = store.synchronize(revision)['models'][0]['version']
    monkeypatch.setenv('FOBE_IFC_SYNC_DB', str(sync.inventory.path))
    monkeypatch.setenv('FOBE_FRAGMENT_STORE_DIR', str(store.store))
    original = store._snapshot
    def crash(_): raise RuntimeError('injected failure before publication')
    monkeypatch.setattr(store, '_snapshot', crash)
    with pytest.raises(RuntimeError): store.synchronize(revision)
    base = f'/ifc/revisions/{revision}/models/Room%20One/fragment'
    client = TestClient(main.app)
    current = client.get(base + '/metadata').json()
    assert current['available'] is False and current['version'] is None and current['attemptStatus'] == 'FAILED'
    assert current['isCurrent'] is False
    assert current['previous']['version'] == old and current['previous']['stale'] is True
    historical = client.get(base + '/metadata', params={'version': old}).json()
    assert historical['available'] is True and historical['isCurrent'] is False and historical['attemptStatus'] is None
    assert client.get(base, params={'version': old}).content == b'first fragment'
    monkeypatch.setattr(store, '_snapshot', original)
    assert store.synchronize(revision)['status'] == 'SUCCESS'
    recovered = TestClient(main.app).get(base + '/metadata').json()
    assert recovered['available'] is True and recovered['version'] == old and recovered['attemptStatus'] == 'SUCCESS'


def test_running_attempt_hides_old_head_until_completion(fixture):
    _, _, _, _, _, revision, store = fixture
    old = store.synchronize(revision)['models'][0]['version']
    entered = threading.Event(); release = threading.Event(); original = store._snapshot; errors = []
    def pause(filename):
        entered.set()
        if not release.wait(10): raise RuntimeError('test timeout')
        return original(filename)
    store._snapshot = pause
    def run():
        try: store.synchronize(revision)
        except BaseException as error: errors.append(error)
    worker = threading.Thread(target=run); worker.start()
    try:
        assert entered.wait(10)
        current = store.metadata(revision, 'Room One')
        assert current['attempt_status'] == 'RUNNING' and current['version'] is None and current['previous']['version'] == old
        assert store.binary(store.metadata(revision, 'Room One', old)).read_bytes() == b'first fragment'
    finally:
        release.set(); worker.join(10)
    assert not worker.is_alive() and not errors
    assert store.metadata(revision, 'Room One')['version'] == old


def test_competing_failure_cannot_be_cleared_by_older_success(fixture):
    _, _, _, _, _, revision, store = fixture
    store.synchronize(revision)
    entered = threading.Event(); release = threading.Event(); original = store._snapshot; errors = []
    def pause(filename):
        entered.set()
        if not release.wait(10): raise RuntimeError('test timeout')
        return original(filename)
    store._snapshot = pause
    def run():
        try: store.synchronize(revision)
        except BaseException as error: errors.append(error)
    worker = threading.Thread(target=run); worker.start()
    try:
        assert entered.wait(10)
        with pytest.raises(SyncAlreadyRunning): store.synchronize(revision)
    finally:
        release.set(); worker.join(10)
    assert not worker.is_alive() and not errors
    assert store.metadata(revision, 'Room One')['attempt_status'] == 'VALIDATION_REQUIRED'
    store._snapshot = original
    assert store.synchronize(revision)['status'] == 'SUCCESS'
    assert store.metadata(revision, 'Room One')['attempt_status'] == 'SUCCESS'


def test_interrupted_and_abandoned_attempts_are_recorded_and_recover(fixture, monkeypatch):
    sync, _, _, _, _, revision, store = fixture
    old = store.synchronize(revision)['models'][0]['version']
    original = store._snapshot
    def interrupt(_): raise KeyboardInterrupt()
    monkeypatch.setattr(store, '_snapshot', interrupt)
    with pytest.raises(KeyboardInterrupt): store.synchronize(revision)
    assert store.metadata(revision, 'Room One')['attempt_status'] == 'INTERRUPTED'
    with sync.inventory.connect() as conn:
        conn.execute("INSERT INTO ifc_fragment_sync_attempts(attempt_id,revision,status,started_at) VALUES('abandoned',?,'RUNNING','2000')", (revision,))
    assert store.metadata(revision, 'Room One')['attempt_status'] == 'RUNNING'
    monkeypatch.setattr(store, '_snapshot', original)
    assert store.synchronize(revision)['status'] == 'SUCCESS'
    with sync.inventory.connect() as conn:
        assert conn.execute("SELECT status FROM ifc_fragment_sync_attempts WHERE attempt_id='abandoned'").fetchone()[0] == 'INTERRUPTED'
    assert store.metadata(revision, 'Room One')['version'] == old


def test_lock_conflict_fails_closed_and_next_attempt_recovers(fixture):
    sync, _, _, _, _, revision, store = fixture
    old = store.synchronize(revision)['models'][0]['version']
    with SyncRunLock(sync.inventory.path.with_suffix('.lock')):
        with pytest.raises(SyncAlreadyRunning): store.synchronize(revision)
        assert store.metadata(revision, 'Room One')['attempt_status'] == 'FAILED'
        assert store.metadata(revision, 'Room One')['version'] is None
    assert store.synchronize(revision)['status'] == 'SUCCESS'
    assert store.metadata(revision, 'Room One')['version'] == old


def test_partial_attempt_hides_all_current_associations_until_complete(tmp_path):
    source = tmp_path / 'ifc'; source.mkdir()
    fragments = tmp_path / 'fragments'; fragments.mkdir()
    model = ifcopenshell.file(schema='IFC4'); model.create_entity('IfcWall', GlobalId=ifcopenshell.guid.new())
    for name in ('One', 'Two'):
        model.write(str(source / f'{name}.ifc')); (fragments / f'{name}.frag').write_bytes(name.encode())
    sync = IfcSynchronizer(tmp_path / 'ifc.db', source); revision = sync.synchronize()['revision']
    store = FragmentStore(sync.inventory, fragments, tmp_path / 'store'); store.synchronize(revision)
    one = store.metadata(revision, 'One')['version']
    (fragments / 'Two.frag').unlink()
    assert store.synchronize(revision)['status'] == 'INCOMPLETE'
    for name in ('One', 'Two'):
        row = store.metadata(revision, name)
        assert row['status'] == 'UNAVAILABLE' and row['attempt_status'] == 'PARTIAL' and row['version'] is None
    assert store.binary(store.metadata(revision, 'One', one)).read_bytes() == b'One'
    (fragments / 'Two.frag').write_bytes(b'Two')
    assert store.synchronize(revision)['status'] == 'SUCCESS'
    assert store.metadata(revision, 'One')['version'] == one


@pytest.mark.parametrize('message', ['attempt to write a readonly database', 'database or disk is full', 'database is locked', 'unable to open database file'])
def test_unwritable_database_failure_blocks_current_until_revalidated(fixture, monkeypatch, message):
    sync, _, _, _, _, revision, store = fixture
    old = store.synchronize(revision)['models'][0]['version']
    def unavailable(): raise sqlite3.OperationalError(message)
    original = store.initialize
    monkeypatch.setattr(store, 'initialize', unavailable)
    with pytest.raises(sqlite3.OperationalError): store.synchronize(revision)
    row = FragmentStore(sync.inventory, store.source, store.store).metadata(revision, 'Room One')
    assert row['status'] == 'UNAVAILABLE' and row['attempt_status'] == 'VALIDATION_REQUIRED' and row['version'] is None
    assert store.binary(store.metadata(revision, 'Room One', old)).read_bytes() == b'first fragment'
    monkeypatch.setattr(store, 'initialize', original)
    assert store.synchronize(revision)['status'] == 'SUCCESS'
    assert store.metadata(revision, 'Room One')['version'] == old


def test_new_backend_process_fails_closed_until_its_own_validation(fixture):
    sync, _, _, _, _, revision, store = fixture
    store.synchronize(revision)
    script = "from fragment_store import FragmentStore; from ifc_sync import IfcInventory; import sys; print(FragmentStore(IfcInventory(sys.argv[1])).metadata(sys.argv[2], 'Room One')['attempt_status'])"
    result = subprocess.run([sys.executable, '-c', script, str(sync.inventory.path), revision], cwd=Path(__file__).resolve().parents[1], capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == 'VALIDATION_REQUIRED'


def test_failed_ifc_run_does_not_invalidate_existing_fragment_association(fixture, monkeypatch):
    sync, _, _, _, _, revision, store = fixture
    store.synchronize(revision)
    def failed(): raise sqlite3.OperationalError('database is locked')
    monkeypatch.setattr(main, 'IfcSynchronizer', lambda: SimpleNamespace(inventory=sync.inventory, synchronize=failed))
    with pytest.raises(sqlite3.OperationalError): main.synchronize_ifc_for_refresh()
    assert store.metadata(revision, 'Room One')['attempt_status'] == 'SUCCESS'
