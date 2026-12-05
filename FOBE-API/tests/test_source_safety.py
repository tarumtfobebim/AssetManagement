import sqlite3
from fastapi.testclient import TestClient
import pytest
import main as api

@pytest.fixture
def revision_client(tmp_path, monkeypatch):
    from sqlite_ifc_provider import SqliteIfcProvider
    from ifc_sync import IfcInventory
    provider = SqliteIfcProvider(IfcInventory(tmp_path / 'ifc.db'))
    revision = 'a' * 64
    monkeypatch.setattr(provider, 'active_revision', lambda: revision)
    monkeypatch.setattr(api, 'IFC_INDEX_STORE', provider)
    return TestClient(api.app, headers={'X-IFC-Revision': revision})


def make_database(tmp_path, monkeypatch, *, item=True, active=False, event=None, success=True):
    path = tmp_path / 'inventory.db'
    with sqlite3.connect(path) as conn:
        conn.executescript('''CREATE TABLE items (id TEXT, name TEXT, raw_json TEXT, is_active INTEGER);
        CREATE TABLE item_locations (item_id TEXT, location TEXT);
        CREATE TABLE collections (id TEXT, name TEXT);
        CREATE TABLE item_collections (item_id TEXT, collection_id TEXT, source TEXT);
        CREATE TABLE change_events (id INTEGER PRIMARY KEY, item_id TEXT, event_type TEXT);
        CREATE TABLE sync_runs (status TEXT, completed_at TEXT);''')
        if success: conn.execute("INSERT INTO sync_runs VALUES ('SUCCESS','2026-01-01')")
        if item: conn.execute("INSERT INTO items VALUES ('i','Desk','{\"id\":\"i\",\"name\":\"Desk\"}',?)", (int(active),))
        if event: conn.execute('INSERT INTO change_events (item_id,event_type) VALUES (?,?)', ('i', event))
    monkeypatch.setattr(api, 'DATABASE_PATH', path)
    return path


@pytest.mark.parametrize('item,active,event,success,expected', [
    (False, False, None, True, False),
    (True, False, None, True, False),
    (True, False, 'ITEM_REMOVED', False, False),
    (True, False, 'ITEM_REMOVED', True, True),
    (True, True, None, True, True),
])
def test_itemit_missing_or_inactive_needs_complete_evidence(tmp_path, monkeypatch, item, active, event, success, expected):
    make_database(tmp_path, monkeypatch, item=item, active=active, event=event, success=success)
    latest, available = api.source_snapshots('black', 'gid', 'i', {'models': {'black': []}})
    assert available['itemit'] is expected
    if expected and not active: assert latest['itemit'] is None


def test_legacy_mapping_writes_require_service_gate(monkeypatch, revision_client):
    monkeypatch.setenv('FOBE_ENABLE_MAPPING_WRITES', 'true')
    monkeypatch.setenv('FOBE_VERIFICATION_TOKEN', 'isolated-test-secret')
    client = revision_client
    assert client.delete('/mappings/a/b').status_code == 403
    # Enabled writes need no token; the empty request is rejected by validation.
    assert client.post('/mappings', json={}).status_code == 422


def test_verification_rejects_changed_sources_before_commit(monkeypatch, revision_client):
    from room_resolution import automatic_room_candidates
    monkeypatch.setattr(api, 'current_rooms', lambda: automatic_room_candidates(['black', 'white'], ['Black Box, D108C', 'White Box, D108G']))
    monkeypatch.setenv('FOBE_ENABLE_MAPPING_WRITES', 'true')
    monkeypatch.setenv('FOBE_VERIFICATION_TOKEN', 'isolated-test-secret')
    seen = []
    class Store:
        def get(self, model, guid): return {'itemit_item_id': 'i'}
        def verify_sources(self, model, guid, supplied, current, actor):
            seen.append((supplied, current))
            if supplied != current: raise api.StaleVerification('Sources changed')
    monkeypatch.setattr(api, 'mapping_store', lambda: Store())
    monkeypatch.setattr(api, 'load_verification_bundle', lambda: None)
    monkeypatch.setattr(api, 'source_snapshots', lambda *args: ({'ifc': {'name': 'changed'}, 'itemit': {'name': 'asset', 'current_location': 'Black Box, D108C'}}, {'ifc': True, 'itemit': True}))
    response = revision_client.post('/mappings/verify', headers={'X-Verification-Token': 'isolated-test-secret'}, json={'model_key': 'black', 'ifc_global_id': 'g', 'source_revision': 'a' * 64})
    assert response.status_code == 409 and seen[0][0] != seen[0][1]
