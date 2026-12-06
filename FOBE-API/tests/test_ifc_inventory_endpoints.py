import ifcopenshell
import ifcopenshell.guid
from fastapi.testclient import TestClient
import main
from ifc_sync import IfcSynchronizer
from sqlite_ifc_provider import SqliteIfcProvider, request_revision, UNAVAILABLE_REVISION
from ifc_index_store import IfcIndexError
from storage.run_lock import SyncRunLock
import pytest
import io
import sqlite3
from openpyxl import load_workbook


def test_uninitialized_inventory_does_not_create_database(tmp_path, monkeypatch):
    path = tmp_path / 'missing.db'
    monkeypatch.setenv('FOBE_IFC_SYNC_DB', str(path))
    client = TestClient(main.app)
    assert client.get('/ifc/revisions/active').status_code == 503
    assert client.get('/ifc/sync-status').status_code == 503
    assert not path.exists()


def test_revision_endpoints_are_pinned_and_validate_identities(tmp_path, monkeypatch):
    source = tmp_path / 'sources'; source.mkdir()
    model = ifcopenshell.file(schema='IFC4')
    wall = model.create_entity('IfcWall', GlobalId=ifcopenshell.guid.new(), Name='First')
    path = source / 'Room One.ifc'; model.write(str(path))
    database = tmp_path / 'ifc.db'; sync = IfcSynchronizer(database, source)
    first = sync.synchronize()['revision']
    wall.Name = 'Second'; model.write(str(path)); second = sync.synchronize()['revision']
    monkeypatch.setenv('FOBE_IFC_SYNC_DB', str(database)); client = TestClient(main.app)
    active = client.get('/ifc/revisions/active')
    assert active.status_code == 200 and active.json()['revision'] == second
    assert active.headers['cache-control'] == 'no-store'
    pinned = client.get(f'/ifc/revisions/{first}/models/Room%20One')
    assert pinned.status_code == 200 and pinned.json()['elements'][0]['name'] == 'First'
    assert main.sqlite_ifc_bundle(first)['models']['Room One'][0]['ifc_name'] == 'First'
    assert main.sqlite_ifc_bundle(second)['models']['Room One'][0]['ifc_name'] == 'Second'
    assert 'immutable' in pinned.headers['cache-control']
    assert client.get(f'/ifc/revisions/{"a"*64}/models/Room%20One').status_code == 404
    assert client.get(f'/ifc/revisions/{second}/models/Missing').status_code == 404
    assert client.get('/ifc/revisions/not-a-hash/models/Room').status_code == 400
    status = client.get('/ifc/sync-status').json()
    assert status['activeRevision'] == second and status['inventoryStatus'] == 'AVAILABLE' and 'error' not in status['lastAttempt']


def test_sqlite_provider_does_not_fallback_and_honors_pinned_revision(tmp_path):
    source = tmp_path / 'sources'; source.mkdir()
    model = ifcopenshell.file(schema='IFC4'); guid = ifcopenshell.guid.new()
    wall = model.create_entity('IfcWall', GlobalId=guid, Name='Original')
    path = source / 'Room.ifc'; model.write(str(path))
    sync = IfcSynchronizer(tmp_path / 'ifc.db', source); first = sync.synchronize()['revision']
    provider = SqliteIfcProvider(sync.inventory)
    token = request_revision.set(first)
    try:
        wall.Name = 'Latest'; model.write(str(path)); sync.synchronize()
        assert provider.get('Room', guid)['ifc_name'] == 'Original'
        assert provider.records()[0]['ifc_name'] == 'Original'
    finally:
        request_revision.reset(token)
    assert provider.get('Room', guid)['ifc_name'] == 'Latest'
    token = request_revision.set(UNAVAILABLE_REVISION)
    try:
        with pytest.raises(IfcIndexError):
            provider.records()
    finally:
        request_revision.reset(token)
    with pytest.raises(IfcIndexError):
        SqliteIfcProvider(type(sync.inventory)(tmp_path / 'missing.db')).records()
    assert not (tmp_path / 'missing.db').exists()


def test_mapping_write_is_blocked_during_ifc_synchronization(tmp_path, monkeypatch):
    source = tmp_path / 'source'; source.mkdir()
    model = ifcopenshell.file(schema='IFC4')
    model.create_entity('IfcWall', GlobalId=ifcopenshell.guid.new(), Name='Wall')
    model.write(str(source / 'Room.ifc'))
    sync = IfcSynchronizer(tmp_path / 'ifc.db', source); sync.synchronize()
    monkeypatch.setattr(main, 'IFC_INDEX_STORE', SqliteIfcProvider(sync.inventory))
    monkeypatch.setenv('FOBE_ENABLE_MAPPING_WRITES', 'true')
    with SyncRunLock(sync.inventory.path.with_suffix('.lock')):
        result = TestClient(main.app).post('/mappings/verify', json={'model_key': 'Room', 'ifc_global_id': 'g', 'source_revision': 'a' * 64})
    assert result.status_code == 409
    assert result.json()['detail'] == 'Another data update or mapping operation is in progress. Please try again shortly.'


def test_sqlite_mapping_writes_require_current_revision(tmp_path, monkeypatch):
    source = tmp_path / 'source'; source.mkdir()
    model = ifcopenshell.file(schema='IFC4')
    wall = model.create_entity('IfcWall', GlobalId=ifcopenshell.guid.new(), Name='Before')
    path = source / 'Room.ifc'; model.write(str(path))
    sync = IfcSynchronizer(tmp_path / 'ifc.db', source)
    old = sync.synchronize()['revision']
    wall.Name = 'After'; model.write(str(path)); current = sync.synchronize()['revision']
    monkeypatch.setattr(main, 'IFC_INDEX_STORE', SqliteIfcProvider(sync.inventory))
    client = TestClient(main.app)
    for endpoint in ('/mappings', '/mappings/verify', '/mappings/establish-baseline', '/mappings/remap', '/mappings/unlink'):
        assert client.post(endpoint, json={}).status_code == 409
        assert client.post(endpoint, headers={'X-IFC-Revision': old}, json={}).status_code == 409
        assert client.post(endpoint, headers={'X-IFC-Revision': current}, json={}).status_code == 422


def test_reports_use_sqlite_ifc_provider(tmp_path, monkeypatch):
    source = tmp_path / 'source'; source.mkdir()
    model = ifcopenshell.file(schema='IFC4')
    model.create_entity('IfcFurnishingElement', GlobalId=ifcopenshell.guid.new(), Name='Desk')
    model.write(str(source / 'Room One.ifc'))
    sync = IfcSynchronizer(tmp_path / 'ifc.db', source); sync.synchronize()
    db = tmp_path / 'asset.db'
    with sqlite3.connect(db) as conn:
        conn.executescript('''CREATE TABLE items(id TEXT,name TEXT,raw_json TEXT,is_active INTEGER);
          CREATE TABLE item_locations(item_id TEXT,location TEXT); CREATE TABLE collections(id TEXT,name TEXT);
          CREATE TABLE item_collections(item_id TEXT,collection_id TEXT,source TEXT);
          CREATE TABLE sync_runs(completed_at TEXT,status TEXT);''')
    store = type('Store', (), {'list': lambda self: [], 'list_history': lambda self: []})()
    monkeypatch.setenv('FOBE_IFC_SYNC_DB', str(sync.inventory.path))
    monkeypatch.setenv('FOBE_ENABLE_MAPPING_WRITES', 'true')
    monkeypatch.setattr(main, 'IFC_INDEX_STORE', SqliteIfcProvider(sync.inventory))
    monkeypatch.setattr(main, 'DATABASE_PATH', db)
    monkeypatch.setattr(main, 'mapping_store', lambda: store)
    client = TestClient(main.app)
    csv = client.get('/mapped-assets.csv?report=complete&format=csv')
    assert csv.status_code == 200 and 'Room One' in csv.text
    excel = client.get('/mapped-assets.csv?report=complete&format=xlsx')
    assert excel.status_code == 200
    book = load_workbook(io.BytesIO(excel.content))
    assert 'Unmapped IFC' in book.sheetnames
    assert any('Room One' == cell.value for row in book['Unmapped IFC'] for cell in row)
