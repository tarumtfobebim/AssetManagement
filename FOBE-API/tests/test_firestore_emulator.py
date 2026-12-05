"""Optional isolated emulator tests. Never construct a production Firestore client."""
import os
import socket
import subprocess
import time
import uuid
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from datetime import datetime, timezone

import pytest
from google.auth.credentials import AnonymousCredentials
from google.cloud import firestore
from firestore_mapping_store import FirestoreMappingStore, MappingStoreUnavailable, MappingAssetAssigned, StaleVerification, mapping_document_id, normalize_history

pytestmark = pytest.mark.skipif(os.getenv('FOBE_RUN_FIRESTORE_EMULATOR') != '1', reason='Explicit isolated emulator opt-in required')


def update_mapping_fixture(ref, changes):
    ref.update(FirestoreMappingStore._mapping_updates(ref.get().to_dict() or {}, changes))


def test_sqlite_ifc_refresh_and_verification_use_pinned_revision(emulator, monkeypatch, tmp_path):
    import json
    import sqlite3
    import ifcopenshell
    import ifcopenshell.guid
    import importlib.util
    import sys
    spec = importlib.util.spec_from_file_location('fobe_emulator_api', Path(__file__).resolve().parents[1] / 'main.py')
    api = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, api)
    spec.loader.exec_module(api)
    from fastapi.testclient import TestClient
    from ifc_sync import IfcSynchronizer
    from sqlite_ifc_provider import SqliteIfcProvider
    from refresh_jobs import RefreshJobs
    from types import SimpleNamespace

    monkeypatch.setenv('FIRESTORE_EMULATOR_HOST', emulator)
    monkeypatch.setenv('FOBE_ENABLE_MAPPING_WRITES', 'true')
    source = tmp_path / 'source'; source.mkdir()
    model = ifcopenshell.file(schema='IFC4'); guid = ifcopenshell.guid.new()
    wall = model.create_entity('IfcWall', GlobalId=guid, Name='Before')
    source_file = source / 'Lab Room.ifc'; model.write(str(source_file))
    sync = IfcSynchronizer(tmp_path / 'ifc.db', source); first = sync.synchronize()['revision']
    monkeypatch.setenv('FOBE_IFC_SYNC_DB', str(sync.inventory.path))
    monkeypatch.setattr(api, 'IFC_INDEX_STORE', SqliteIfcProvider(sync.inventory))
    db = tmp_path / 'asset.db'
    with sqlite3.connect(db) as conn:
        conn.executescript('''CREATE TABLE items(id TEXT,name TEXT,raw_json TEXT,is_active INTEGER);
            CREATE TABLE item_locations(item_id TEXT,location TEXT);
            CREATE TABLE collections(id TEXT,name TEXT); CREATE TABLE item_collections(item_id TEXT,collection_id TEXT,source TEXT);
            CREATE TABLE sync_runs(started_at TEXT,completed_at TEXT,status TEXT,process_completed_at TEXT);
            CREATE TABLE change_events(id INTEGER,event_type TEXT,entity_id TEXT,previous_value TEXT,new_value TEXT,detected_at TEXT,sync_started_at TEXT);''')
        conn.execute('INSERT INTO items VALUES(?,?,?,?)', ('fixture', 'Asset', json.dumps({'id':'fixture','name':'Asset'}), 1))
        conn.execute('INSERT INTO item_locations VALUES(?,?)', ('fixture', 'Lab Room'))
        conn.execute("INSERT INTO sync_runs VALUES('2026-01-01','2026-01-01','SUCCESS','2026-01-01')")
    monkeypatch.setattr(api, 'DATABASE_PATH', db)
    client = firestore.Client(project='demo-fobe-isolated', credentials=AnonymousCredentials())
    store = FirestoreMappingStore(client=client)
    monkeypatch.setattr(api, 'mapping_store', lambda: store)
    before, available = api.source_snapshots('Lab Room', guid, 'fixture', api.sqlite_ifc_bundle(first))
    assert all(available.values())
    store.create({'model_key':'Lab Room','ifc_global_id':guid,'itemit_item_id':'fixture', 'verified_snapshots':before})
    wall.Name = 'After'; model.write(str(source_file))
    timestamps = iter(['old', 'new'])
    jobs = RefreshJobs(tmp_path, api.refresh_check, lambda: next(timestamps), spawn_thread=False,
                       runner=lambda *args, **kwargs: SimpleNamespace(returncode=0), ifc_sync=sync.synchronize)
    job = jobs.start()
    assert job['status'] == 'COMPLETED' and job['itemit_outcome']['status'] == 'SUCCESS' and job['warnings'] == []
    second = job['ifc_outcome']['revision']; result = job['summary']
    assert result['ifc_revision'] == second and result['modified'] == 1
    pending = store.get('Lab Room', guid)
    assert pending['verified_snapshots']['ifc']['ifc_name'] == 'Before'
    assert pending['detected_sources']['ifc']['ifc_name'] == 'After'
    failed = api.refresh_check(True, lambda stage: None, {'status':'FAILED', 'revision':None})
    assert failed['ifc_revision'] is None
    assert store.get('Lab Room', guid)['verification_status'] == 'PENDING_VERIFICATION'
    again = api.refresh_check(True, lambda stage: None, {'status':'UNCHANGED', 'revision':second})
    assert again['modified'] == 1
    pending = store.get('Lab Room', guid)
    response = TestClient(api.app).post('/mappings/verify', headers={'X-IFC-Revision': second}, json={'model_key':'Lab Room', 'ifc_global_id':guid, 'source_revision':pending['source_revision']})
    assert response.status_code == 200, response.text
    assert store.get('Lab Room', guid)['verified_snapshots']['ifc']['ifc_name'] == 'After'
    model.create_entity('IfcWall', GlobalId=ifcopenshell.guid.new(), Name='Other')
    model.remove(wall); model.write(str(source_file)); third = sync.synchronize()['revision']
    deleted = api.refresh_check(True, lambda stage: None, {'status':'SUCCESS', 'revision':third})
    assert deleted['deleted'] == 1 and store.get('Lab Room', guid)['verification_status'] == 'IFC_DELETED'


@pytest.fixture(scope='module')
def emulator():
    jar = Path(os.environ['USERPROFILE']) / '.cache' / 'firebase' / 'emulators' / 'cloud-firestore-emulator-v1.22.0.jar'
    if not jar.is_file(): pytest.skip('Cached Firestore emulator JAR unavailable')
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0)); port = sock.getsockname()[1]
    process = subprocess.Popen(['java', '-jar', str(jar), '--host', '127.0.0.1', '--port', str(port), '--project_id', 'demo-fobe-isolated', '--single_project_mode', 'true'], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        for _ in range(100):
            if process.poll() is not None: raise RuntimeError('Firestore emulator exited before startup')
            try:
                with socket.create_connection(('127.0.0.1', port), timeout=.1): break
            except OSError: time.sleep(.1)
        else: raise RuntimeError('Firestore emulator startup timed out')
        yield f'127.0.0.1:{port}'
    finally:
        process.terminate()
        try: process.wait(timeout=10)
        except subprocess.TimeoutExpired: process.kill(); process.wait()


def test_real_firestore_transactions_preserve_history_and_reject_conflicts(emulator, monkeypatch):
    monkeypatch.setenv('FIRESTORE_EMULATOR_HOST', emulator)
    client = firestore.Client(project='demo-fobe-isolated', credentials=AnonymousCredentials())
    store = FirestoreMappingStore(client=client)
    guid = uuid.uuid4().hex
    ref = client.collection('ifc_item_mappings').document(mapping_document_id('black', guid))
    ref.set({'model_key': 'black', 'ifc_global_id': guid, 'itemit_item_id': 'isolated', 'mapping_status': 'CONFIRMED', 'is_mapped': True, 'display_name': 'Custom: name', 'display_name_source': 'CUSTOM'})
    latest = {'ifc': {'ifc_name': 'Old'}, 'itemit': {'name': 'Asset'}}
    available = {'ifc': True, 'itemit': True}
    row = store.check_verification('black', guid, latest, available, 0)
    assert row['verification_status'] == 'BASELINE_REQUIRED'
    revision = row['source_revision']
    def verify():
        try: return store.verify_sources('black', guid, revision, revision, 'test-user')
        except StaleVerification: return 'stale'
        except MappingStoreUnavailable as error:
            cause = error.__cause__
            assert cause is not None and 'transaction' in str(cause).lower()
            return 'temporary-contention'
    with ThreadPoolExecutor(max_workers=2) as executor: outcomes = list(executor.map(lambda _: verify(), range(2)))
    successes = sum(isinstance(result, dict) for result in outcomes)
    assert successes <= 1
    assert all(isinstance(result, dict) or result in ('stale', 'temporary-contention') for result in outcomes)
    if successes == 0:
        assert outcomes == ['temporary-contention', 'temporary-contention']
        current = store.get('black', guid)
        assert current.get('verification_history', []) == []
        # A user retry is explicit; failed attempts must not create history.
        time.sleep(1)
        store.verify_sources('black', guid, revision, revision, 'test-user')
    assert len(store.get('black', guid)['verification_history']) == 1
    changed = {'ifc': {'ifc_name': 'New'}, 'itemit': {'name': 'Asset'}}
    row = store.check_verification('black', guid, changed, available, 2)
    assert row['verification_status'] == 'PENDING_VERIFICATION'
    assert store.get('black', guid)['verified_snapshots'] == latest
    with pytest.raises(StaleVerification): store.check_verification('black', guid, latest, available, 2)
    with pytest.raises(StaleVerification): store.verify_sources('black', guid, revision, row['source_revision'], 'test-user')
    saved = store.verify_sources('black', guid, row['source_revision'], row['source_revision'], 'test-user')
    assert len(saved['verification_history']) == 2
    assert saved['display_name'] == 'Custom: name' and saved['itemit_item_id'] == 'isolated'


def test_transactional_archive_unlink_and_multiple_lifecycles(emulator, monkeypatch):
    monkeypatch.setenv('FIRESTORE_EMULATOR_HOST', emulator)
    client = firestore.Client(project='demo-fobe-isolated', credentials=AnonymousCredentials())
    store = FirestoreMappingStore(client=client)
    guid = uuid.uuid4().hex
    original = store.create({'model_key': 'black', 'ifc_global_id': guid, 'itemit_item_id': 'asset-' + guid, 'display_name': '  Custom: label  ', 'display_name_source': 'CUSTOM', 'verified_snapshots': {'ifc': {'name': 'A'}, 'itemit': {'name': 'B'}}})
    ref = client.collection('ifc_item_mappings').document(mapping_document_id('black', guid))
    update_mapping_fixture(ref, {'verification_status': 'ITEMIT_DELETED', 'source_revision': 'a' * 64, 'verification_version': 1})
    args = dict(model_key='black', ifc_global_id=guid, revision='a' * 64, expected_version=1, expected_lifecycle=original['mapping_lifecycle_id'], reason='Confirmed removal', operation_id='op-' + guid, fingerprint='one')
    result = store.resolve_mapping(**args)
    assert store.resolve_mapping(**args) == result
    assert not ref.get().exists
    archived = normalize_history(client.collection('ifc_item_mapping_history').document(result['history_id']).get().to_dict())
    assert archived['original_mapping']['display_name'] == '  Custom: label  '
    assert archived['original_mapping']['verified_snapshots']['itemit']['name'] == 'B'
    newer = store.create({'model_key': 'black', 'ifc_global_id': guid, 'itemit_item_id': 'replacement-' + guid})
    assert newer['mapping_lifecycle_id'] != original['mapping_lifecycle_id']
    with pytest.raises(StaleVerification): store.resolve_mapping(**{**args, 'operation_id': 'op-new-' + guid, 'fingerprint': 'two'})
    assert ref.get().exists


@pytest.mark.parametrize('state', ['VERIFIED', 'PENDING_VERIFICATION'])
def test_general_unlink_archives_and_releases_both_identities(emulator, monkeypatch, state):
    monkeypatch.setenv('FIRESTORE_EMULATOR_HOST', emulator)
    client = firestore.Client(project='demo-fobe-isolated', credentials=AnonymousCredentials())
    store = FirestoreMappingStore(client=client)
    guid = uuid.uuid4().hex; item = 'asset-' + guid
    original = store.create({'model_key': 'black', 'ifc_global_id': guid, 'itemit_item_id': item, 'verification_status': state, 'verified_snapshots': {'ifc': {'name': 'A'}, 'itemit': {'name': 'B'}}, 'verification_history': [{'action': 'old'}]})
    args = dict(model_key='black', ifc_global_id=guid, revision=None, expected_version=0, expected_lifecycle=original['mapping_lifecycle_id'], reason='Incorrect pairing', operation_id='unmap-' + guid, fingerprint='same')
    result = store.resolve_mapping(**args)
    assert store.resolve_mapping(**args) == result
    archive = normalize_history(client.collection('ifc_item_mapping_history').document(result['history_id']).get().to_dict())
    assert archive['original_mapping']['verification_history'] == [{'action': 'old'}]
    assert archive['original_mapping']['verified_snapshots']['itemit']['name'] == 'B'
    assert archive['pending_review_outcome'] == ('CLOSED_BY_UNMAPPING' if state == 'PENDING_VERIFICATION' else None)
    recreated = store.create({'model_key': 'black', 'ifc_global_id': guid, 'itemit_item_id': item})
    assert recreated['mapping_lifecycle_id'] != original['mapping_lifecycle_id']
    with pytest.raises(StaleVerification): store.resolve_mapping(**{**args, 'operation_id': 'new-' + guid})



def test_mixed_schema_queries_and_reservations(emulator, monkeypatch):
    monkeypatch.setenv('FIRESTORE_EMULATOR_HOST', emulator)
    monkeypatch.setenv('FOBE_SCHEMA_V2_WRITES', 'true')
    client = firestore.Client(project='demo-fobe-isolated', credentials=AnonymousCredentials())
    store = FirestoreMappingStore(client=client)
    suffix = uuid.uuid4().hex; model = 'mixed-' + suffix
    legacy_guid, new_guid, asset = 'legacy-' + suffix, 'v2-' + suffix, 'asset-' + suffix
    client.collection('ifc_item_mappings').document(mapping_document_id(model, legacy_guid)).set({'model_key': model, 'ifc_global_id': legacy_guid, 'itemit_item_id': asset, 'mapping_status': 'CONFIRMED'})
    with pytest.raises(MappingAssetAssigned):
        store.create({'model_key': model, 'ifc_global_id': new_guid, 'itemit_item_id': asset})
    created = store.create({'model_key': model, 'ifc_global_id': new_guid, 'itemit_item_id': 'other-' + suffix, 'verified_snapshots': {'ifc': {'name': 'A'}, 'itemit': {'name': 'B'}}})
    raw = client.collection('ifc_item_mappings').document(mapping_document_id(model, new_guid)).get().to_dict()
    assert raw['schema_version'] == 2 and raw['ifc']['global_id'] == new_guid
    assert not {'model_key', 'ifc_global_id', 'itemit_item_id', 'mapping_status'} & raw.keys()
    assert {row['ifc_global_id'] for row in store.list(model_key=model)} == {legacy_guid, new_guid}
    assert store.list(model_key=model, itemit_item_id=asset)[0]['ifc_global_id'] == legacy_guid
    updated = store.update_display_name(model, new_guid, 'custom')
    assert updated['display_name'] == 'custom' and updated['verified_snapshots'] == created['verified_snapshots']


def test_global_asset_reservation_blocks_cross_model_races_and_releases_on_unlink(emulator, monkeypatch):
    from firestore_mapping_store import global_assignment_document_id
    monkeypatch.setenv('FIRESTORE_EMULATOR_HOST', emulator)
    monkeypatch.setenv('FOBE_SCHEMA_V2_WRITES', 'true')
    client = firestore.Client(project='demo-fobe-isolated', credentials=AnonymousCredentials())
    store = FirestoreMappingStore(client=client)
    suffix = uuid.uuid4().hex; item = 'global-' + suffix
    def attempt(model):
        try: return store.create({'model_key': model, 'ifc_global_id': 'guid-' + suffix, 'itemit_item_id': item, 'verified_snapshots': {'ifc': {'name': 'IFC'}, 'itemit': {'name': 'Asset'}}})
        except MappingAssetAssigned: return 'assigned'
        except MappingStoreUnavailable as error:
            assert error.__cause__ and 'transaction' in str(error.__cause__).lower()
            return 'contention'
    with ThreadPoolExecutor(max_workers=2) as executor: outcomes = list(executor.map(attempt, ('black', 'white')))
    winners = [row for row in outcomes if isinstance(row, dict)]
    if not winners:
        time.sleep(1); winners = [attempt('black')]
    assert len(winners) == 1 and isinstance(winners[0], dict)
    winner = winners[0]; other = 'white' if winner['model_key'] == 'black' else 'black'
    assert attempt(other) == 'assigned'
    reservation = client.collection('ifc_item_mapping_assignments').document(global_assignment_document_id(item))
    assert reservation.get().to_dict()['mapping_id'] == mapping_document_id(winner['model_key'], winner['ifc_global_id'])
    ref = client.collection('ifc_item_mappings').document(mapping_document_id(winner['model_key'], winner['ifc_global_id']))
    update_mapping_fixture(ref, {'verification_status': 'PENDING_VERIFICATION', 'source_revision': 'a' * 64, 'verification_version': 1})
    result = store.resolve_mapping(model_key=winner['model_key'], ifc_global_id=winner['ifc_global_id'], revision='a' * 64, expected_version=1, expected_lifecycle=winner['mapping_lifecycle_id'], reason='Unmap', operation_id='unlink-' + suffix, fingerprint='global')
    assert not reservation.get().exists
    archive = store.get_resolution('unlink-' + suffix, 'global')
    assert archive == result
    assert any(entry['original_mapping']['verified_snapshots']['itemit']['name'] == 'Asset' for entry in store.list_history() if entry.get('history_id') == result['history_id'])
    assert isinstance(attempt(other), dict)


@pytest.mark.parametrize('schema_version', ['legacy', 'v2'])
def test_global_uniqueness_detects_unmigrated_cross_model_mapping(emulator, monkeypatch, schema_version):
    from mapping_schema import to_v2
    monkeypatch.setenv('FIRESTORE_EMULATOR_HOST', emulator)
    client = firestore.Client(project='demo-fobe-isolated', credentials=AnonymousCredentials())
    store = FirestoreMappingStore(client=client); suffix = uuid.uuid4().hex; item = 'legacy-global-' + suffix
    row = {'model_key': 'black', 'ifc_global_id': suffix, 'itemit_item_id': item, 'mapping_status': 'CONFIRMED'}
    client.collection('ifc_item_mappings').document(mapping_document_id('black', suffix)).set(to_v2(row) if schema_version == 'v2' else row)
    with pytest.raises(MappingAssetAssigned): store.create({'model_key': 'white', 'ifc_global_id': suffix, 'itemit_item_id': item})


def test_global_reservation_transfers_when_ifc_remapped_between_models(emulator, monkeypatch):
    from firestore_mapping_store import global_assignment_document_id
    monkeypatch.setenv('FIRESTORE_EMULATOR_HOST', emulator)
    client = firestore.Client(project='demo-fobe-isolated', credentials=AnonymousCredentials())
    store = FirestoreMappingStore(client=client); suffix = uuid.uuid4().hex; item = 'transfer-' + suffix
    original = store.create({'model_key': 'black', 'ifc_global_id': 'old-' + suffix, 'itemit_item_id': item, 'verified_snapshots': {'ifc': {'name': 'old'}, 'itemit': {'name': 'asset'}}})
    ref = client.collection('ifc_item_mappings').document(mapping_document_id('black', 'old-' + suffix))
    update_mapping_fixture(ref, {'verification_status': 'IFC_DELETED', 'source_revision': 'c' * 64, 'verification_version': 1})
    result = store.resolve_mapping(model_key='black', ifc_global_id='old-' + suffix, revision='c' * 64, expected_version=1, expected_lifecycle=original['mapping_lifecycle_id'], reason='Replace IFC', operation_id='transfer-' + suffix, fingerprint='transfer', replacement={'model_key': 'white', 'ifc_global_id': 'new-' + suffix, 'itemit_item_id': item, 'display_name': 'Replacement', 'verified_snapshots': {'ifc': {'name': 'new'}, 'itemit': {'name': 'asset'}}})
    replacement = store.get('white', 'new-' + suffix)
    owner = client.collection('ifc_item_mapping_assignments').document(global_assignment_document_id(item)).get().to_dict()
    assert owner['mapping_id'] == result['replacement_mapping_id'] and owner['lifecycle_id'] == replacement['mapping_lifecycle_id']
    assert replacement['mapping_lifecycle_id'] != original['mapping_lifecycle_id']
    with pytest.raises(MappingAssetAssigned): store.create({'model_key': 'foyer', 'ifc_global_id': suffix, 'itemit_item_id': item})
    assert any(row['original_mapping']['verified_snapshots']['ifc']['name'] == 'old' for row in store.list_history() if row.get('history_id') == result['history_id'])


@pytest.mark.parametrize('v2_writes', ['false', 'true'])
def test_repeated_display_name_updates_preserve_sources(emulator, monkeypatch, v2_writes):
    monkeypatch.setenv('FIRESTORE_EMULATOR_HOST', emulator)
    monkeypatch.setenv('FOBE_SCHEMA_V2_WRITES', v2_writes)
    client = firestore.Client(project='demo-fobe-isolated', credentials=AnonymousCredentials())
    store = FirestoreMappingStore(client=client)
    guid = uuid.uuid4().hex
    snapshots = {'ifc': {'name': 'Original IFC'}, 'itemit': {'name': 'Original asset'}}
    original = store.create({'model_key': 'black', 'ifc_global_id': guid, 'itemit_item_id': 'asset-' + guid, 'verified_snapshots': snapshots, 'verification_status': 'VERIFIED'})
    for index, name in enumerate(('One', 'Two', 'Three'), 1):
        current = store.update_display_name('black', guid, name)
        assert current['display_name'] == name and current['verification_version'] == index
        assert current['verified_snapshots'] == snapshots and current['verification_status'] == 'VERIFIED'
    assert store.get('black', guid)['display_name'] == 'Three'
    assert store.get('black', guid)['mapping_lifecycle_id'] == original['mapping_lifecycle_id']


def test_v2_mapping_csv_uses_current_inventory(emulator, monkeypatch):
    import csv
    import io
    from mapped_assets_service import MappedAssetsService, COLUMNS
    monkeypatch.setenv('FIRESTORE_EMULATOR_HOST', emulator)
    monkeypatch.setenv('FOBE_SCHEMA_V2_WRITES', 'true')
    client = firestore.Client(project='demo-fobe-isolated', credentials=AnonymousCredentials())
    store = FirestoreMappingStore(client=client)
    suffix = uuid.uuid4().hex; model = 'csv-' + suffix; guid = 'guid-' + suffix; asset = 'asset-' + suffix
    store.create({'model_key': model, 'ifc_global_id': guid, 'itemit_item_id': asset, 'verified_snapshots': {'ifc': {'ifc_name': 'old'}, 'itemit': {'name': 'old'}}})
    class SelectedStore:
        def list(self): return store.list(model_key=model)
    class Index:
        def records(self): return [{'model_key': model, 'ifc_global_id': guid, 'ifc_name': 'Current IFC'}]
    service = MappedAssetsService(SelectedStore(), Index(), lambda **_: [{'id': asset, 'name': 'Current asset', 'serial': 'S', 'is_active': True}])
    rows = list(csv.DictReader(io.StringIO(service.csv())))
    assert len(rows) == 1 and list(rows[0]) == COLUMNS
    assert rows[0]['ifc_name'] == 'Current IFC' and rows[0]['itemit_name'] == 'Current asset'




def test_legacy_baseline_requires_matching_lifecycle_and_version(emulator, monkeypatch):
    monkeypatch.setenv('FIRESTORE_EMULATOR_HOST', emulator)
    client = firestore.Client(project='demo-fobe-isolated', credentials=AnonymousCredentials())
    store = FirestoreMappingStore(client=client)
    guid = uuid.uuid4().hex
    row = store.create({'model_key': 'black', 'ifc_global_id': guid, 'itemit_item_id': 'asset-' + guid, 'verification_status': 'BASELINE_REQUIRED'})
    latest = {'ifc': {'name': 'A'}, 'itemit': {'name': 'B'}}
    with pytest.raises(StaleVerification): store.verify_sources('black', guid, 'rev', 'rev', 'test', initial_sources=latest, expected_version=1, expected_lifecycle=row['mapping_lifecycle_id'])
    saved = store.verify_sources('black', guid, 'rev', 'rev', 'test', initial_sources=latest, expected_version=0, expected_lifecycle=row['mapping_lifecycle_id'])
    assert saved['verified_snapshots'] == latest and saved['verification_status'] == 'VERIFIED'
    assert saved['verification_history'][0]['action'] == 'BASELINE_VERIFIED'
    with pytest.raises(StaleVerification): store.verify_sources('black', guid, 'rev', 'rev', 'test', initial_sources=latest, expected_version=0, expected_lifecycle=row['mapping_lifecycle_id'])


def test_verification_invalidates_stale_unmapping(emulator, monkeypatch):
    monkeypatch.setenv('FIRESTORE_EMULATOR_HOST', emulator)
    client = firestore.Client(project='demo-fobe-isolated', credentials=AnonymousCredentials())
    store = FirestoreMappingStore(client=client)
    guid = uuid.uuid4().hex
    row = store.create({'model_key': 'black', 'ifc_global_id': guid, 'itemit_item_id': 'asset-' + guid, 'verification_status': 'BASELINE_REQUIRED'})
    args = dict(model_key='black', ifc_global_id=guid, revision=None, expected_version=0, expected_lifecycle=row['mapping_lifecycle_id'], reason='Correction', operation_id='concurrent-' + guid, fingerprint='same')
    store.verify_sources('black', guid, 'rev', 'rev', 'test', initial_sources={'ifc': {'name': 'A'}, 'itemit': {'name': 'B'}}, expected_version=0, expected_lifecycle=row['mapping_lifecycle_id'])
    with pytest.raises(StaleVerification): store.resolve_mapping(**args)
    assert store.get('black', guid)['verification_status'] == 'VERIFIED'


@pytest.mark.parametrize('deleted', ['ITEMIT_DELETED', 'IFC_DELETED'])
def test_transactional_replacement_preserves_history(emulator, monkeypatch, deleted):
    monkeypatch.setenv('FIRESTORE_EMULATOR_HOST', emulator)
    client = firestore.Client(project='demo-fobe-isolated', credentials=AnonymousCredentials())
    store = FirestoreMappingStore(client=client)
    guid = uuid.uuid4().hex; item = 'item-' + guid
    old = store.create({'model_key': 'black', 'ifc_global_id': guid, 'itemit_item_id': item, 'display_name': 'Original'})
    ref = client.collection('ifc_item_mappings').document(mapping_document_id('black', guid))
    update_mapping_fixture(ref, {'verification_status': deleted, 'source_revision': 'b' * 64, 'verification_version': 2})
    replacement = {'model_key': 'black', 'ifc_global_id': guid if deleted == 'ITEMIT_DELETED' else 'new-' + guid,
                   'itemit_item_id': 'new-' + item if deleted == 'ITEMIT_DELETED' else item,
                   'display_name': 'Replacement', 'verified_snapshots': {'ifc': {'name': 'new'}, 'itemit': {'name': 'asset'}}}
    result = store.resolve_mapping(model_key='black', ifc_global_id=guid, revision='b' * 64, expected_version=2,
                                   expected_lifecycle=old['mapping_lifecycle_id'], reason='Replacement', operation_id='op-' + guid,
                                   fingerprint='remap', replacement=replacement)
    archived = normalize_history(client.collection('ifc_item_mapping_history').document(result['history_id']).get().to_dict())
    assert archived['original_mapping']['display_name'] == 'Original'
    current = store.get(replacement['model_key'], replacement['ifc_global_id'])
    assert current['itemit_item_id'] == replacement['itemit_item_id'] and current['verification_status'] == 'VERIFIED'
    assert current['mapping_lifecycle_id'] != old['mapping_lifecycle_id']


def test_duplicate_replacement_fails_without_archiving_or_removing_original(emulator, monkeypatch):
    monkeypatch.setenv('FIRESTORE_EMULATOR_HOST', emulator)
    client = firestore.Client(project='demo-fobe-isolated', credentials=AnonymousCredentials()); store = FirestoreMappingStore(client=client)
    suffix = uuid.uuid4().hex; guid = 'old-' + suffix; occupied = 'occupied-' + suffix
    old = store.create({'model_key': 'black', 'ifc_global_id': guid, 'itemit_item_id': 'old-' + suffix})
    store.create({'model_key': 'black', 'ifc_global_id': 'other-' + suffix, 'itemit_item_id': occupied})
    ref = client.collection('ifc_item_mappings').document(mapping_document_id('black', guid))
    update_mapping_fixture(ref, {'verification_status': 'ITEMIT_DELETED', 'source_revision': 'c' * 64, 'verification_version': 1})
    replacement = {'model_key': 'black', 'ifc_global_id': guid, 'itemit_item_id': occupied, 'display_name': 'Replacement', 'verified_snapshots': {'ifc': {}, 'itemit': {}}}
    with pytest.raises(MappingAssetAssigned):
        store.resolve_mapping(model_key='black', ifc_global_id=guid, revision='c' * 64, expected_version=1, expected_lifecycle=old['mapping_lifecycle_id'], reason='Replace', operation_id='dup-' + suffix, fingerprint='f', replacement=replacement)
    assert store.get('black', guid)['itemit_item_id'] == 'old-' + suffix
    assert store.get_resolution('dup-' + suffix, 'f') is None


def test_concurrent_replacements_cannot_claim_same_asset(emulator, monkeypatch):
    monkeypatch.setenv('FIRESTORE_EMULATOR_HOST', emulator)
    client = firestore.Client(project='demo-fobe-isolated', credentials=AnonymousCredentials()); store = FirestoreMappingStore(client=client)
    suffix = uuid.uuid4().hex; replacement_item = 'shared-' + suffix
    rows = []
    for number in (1, 2):
        guid = f'old-{number}-{suffix}'
        old = store.create({'model_key': 'white', 'ifc_global_id': guid, 'itemit_item_id': f'old-{number}-{suffix}'})
        update_mapping_fixture(client.collection('ifc_item_mappings').document(mapping_document_id('white', guid)), {'verification_status': 'ITEMIT_DELETED', 'source_revision': 'd' * 64, 'verification_version': 1})
        rows.append((guid, old['mapping_lifecycle_id']))
    def replace(row):
        guid, lifecycle = row
        try:
            return store.resolve_mapping(model_key='white', ifc_global_id=guid, revision='d' * 64, expected_version=1, expected_lifecycle=lifecycle, reason='Replace', operation_id='op-' + guid, fingerprint='same', replacement={'model_key': 'white', 'ifc_global_id': guid, 'itemit_item_id': replacement_item, 'display_name': 'New', 'verified_snapshots': {'ifc': {}, 'itemit': {}}})
        except MappingAssetAssigned: return 'assigned'
        except MappingStoreUnavailable as error:
            assert error.__cause__ and 'transaction' in str(error.__cause__).lower()
            return 'contention'
    with ThreadPoolExecutor(max_workers=2) as executor: outcomes = list(executor.map(replace, rows))
    successes = sum(isinstance(result, dict) for result in outcomes)
    assert successes <= 1
    if successes == 0:
        assert outcomes == ['contention', 'contention']
        assert not store.list(model_key='white', itemit_item_id=replacement_item)
        time.sleep(1)
        assert isinstance(replace(rows[0]), dict)
    assert len([row for row in store.list(model_key='white', itemit_item_id=replacement_item)]) == 1
    assert sum(store.get('white', guid)['itemit_item_id'] == replacement_item for guid, _ in rows) == 1


def test_archive_write_failure_leaves_active_mapping_intact(emulator, monkeypatch):
    monkeypatch.setenv('FIRESTORE_EMULATOR_HOST', emulator)
    client = firestore.Client(project='demo-fobe-isolated', credentials=AnonymousCredentials()); store = FirestoreMappingStore(client=client)
    guid = uuid.uuid4().hex; old = store.create({'model_key': 'foyer', 'ifc_global_id': guid, 'itemit_item_id': 'item-' + guid})
    ref = client.collection('ifc_item_mappings').document(mapping_document_id('foyer', guid))
    update_mapping_fixture(ref, {'verification_status': 'BOTH_DELETED', 'source_revision': 'e' * 64, 'verification_version': 1})
    operation = 'large-' + guid
    with pytest.raises(MappingStoreUnavailable):
        store.resolve_mapping(model_key='foyer', ifc_global_id=guid, revision='e' * 64, expected_version=1,
                              expected_lifecycle=old['mapping_lifecycle_id'], reason='x' * 1_100_000, operation_id=operation, fingerprint='large')
    assert ref.get().exists
    assert store.get_resolution(operation, 'large') is None


def test_normal_creation_and_remap_compete_for_same_reservation(emulator, monkeypatch):
    monkeypatch.setenv('FIRESTORE_EMULATOR_HOST', emulator)
    client = firestore.Client(project='demo-fobe-isolated', credentials=AnonymousCredentials()); store = FirestoreMappingStore(client=client)
    suffix = uuid.uuid4().hex; old_guid = 'old-' + suffix; item = 'shared-' + suffix
    old = store.create({'model_key': 'research', 'ifc_global_id': old_guid, 'itemit_item_id': 'old-item-' + suffix})
    update_mapping_fixture(client.collection('ifc_item_mappings').document(mapping_document_id('research', old_guid)), {'verification_status': 'ITEMIT_DELETED', 'source_revision': 'f' * 64, 'verification_version': 1})
    def create():
        return store.create({'model_key': 'research', 'ifc_global_id': 'new-' + suffix, 'itemit_item_id': item})
    def remap():
        return store.resolve_mapping(model_key='research', ifc_global_id=old_guid, revision='f' * 64, expected_version=1, expected_lifecycle=old['mapping_lifecycle_id'], reason='Replace', operation_id='op-' + suffix, fingerprint='race', replacement={'model_key': 'research', 'ifc_global_id': old_guid, 'itemit_item_id': item, 'display_name': 'New', 'verified_snapshots': {'ifc': {}, 'itemit': {}}})
    def attempt(action):
        try: return action()
        except MappingAssetAssigned: return 'assigned'
        except MappingStoreUnavailable as error:
            assert error.__cause__ and 'transaction' in str(error.__cause__).lower()
            return 'contention'
    with ThreadPoolExecutor(max_workers=2) as executor: outcomes = list(executor.map(attempt, (create, remap)))
    assert sum(isinstance(result, dict) for result in outcomes) <= 1
    if outcomes == ['contention', 'contention']:
        time.sleep(1); assert isinstance(attempt(create), dict)
    assert len(store.list(model_key='research', itemit_item_id=item)) == 1


def test_scheduled_coordinator_records_firestore_mapping_change(emulator, monkeypatch, tmp_path):
    from refresh_jobs import RefreshJobs, RefreshBusy
    from storage.coordinated_refresh import read_occurrence
    from types import SimpleNamespace
    import sqlite3
    monkeypatch.setenv('FIRESTORE_EMULATOR_HOST', emulator)
    client = firestore.Client(project='demo-fobe-scheduled', credentials=AnonymousCredentials())
    store = FirestoreMappingStore(client=client)
    guid = uuid.uuid4().hex
    before = {'ifc': {'ifc_name':'Before'}, 'itemit': {'name':'Asset'}}
    store.create({'model_key':'Lab','ifc_global_id':guid,'itemit_item_id':'asset-'+guid,'verified_snapshots':before})
    (tmp_path/'data').mkdir(); sqlite3.connect(tmp_path/'data'/'asset_sync.db').close()
    moments=iter(['old','new']);calls=[]
    def compare(ok, stage, ifc):
        assert ok and ifc['status']=='SUCCESS'
        row=store.get('Lab',guid)
        result=store.check_verification('Lab',guid,{'ifc':{'ifc_name':'After'},'itemit':{'name':'Asset'}},{'ifc':True,'itemit':True},row.get('verification_version',0))
        return {'warnings':[], 'status':result['verification_status']}
    jobs=RefreshJobs(tmp_path,compare,lambda:next(moments),runner=lambda *a,**k:SimpleNamespace(returncode=0),spawn_thread=False,ifc_sync=lambda:{'status':'SUCCESS','revision':'a'*64},fragment_sync=lambda rev:calls.append(rev) or {'status':'SUCCESS'})
    due='2026-11-30T04:00:00+08:00'; outcome=jobs.start(scheduled_due=due)
    assert outcome['status']=='COMPLETED' and calls==['a'*64]
    assert read_occurrence(tmp_path/'data'/'asset_sync.db',due)['status']=='COMPLETED'
    assert store.get('Lab',guid)['verification_status']=='PENDING_VERIFICATION'
    with pytest.raises(RefreshBusy):jobs.start(scheduled_due=due)
