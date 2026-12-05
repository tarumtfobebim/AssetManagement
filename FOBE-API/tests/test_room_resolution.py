import pytest
from fastapi import HTTPException
from room_resolution import automatic_room_candidates, automatic_compatibility, RoomRegistryError
from main import require_same_room

@pytest.fixture(autouse=True)
def automatic_fixtures(monkeypatch):
    import main as api
    locations = ['Black Box, D108C, BIM Centre', 'BIM Centre, D108C, Black Box',
                 'BIM Centre, D108G, White Box', 'White Box, D108G, BIM Centre Room',
                 'Research Room, D108B, BIM Centre', 'BIM Centre, D108B, Research Room',
                 'BIM Centre, D108, Foyer', 'D108C, Black Box', 'White Box, D108G']
    monkeypatch.setattr(api, 'current_rooms', lambda: automatic_room_candidates(['black', 'white', 'research', 'foyer'], locations))

@pytest.mark.parametrize('location,room', [
 ('Black Box, D108C, BIM Centre', 'black'), ('BIM Centre, D108C, Black Box', 'black'),
 ('BIM Centre, D108G, White Box', 'white'), ('White Box, D108G, BIM Centre Room', 'white'),
 ('Research Room, D108B, BIM Centre', 'research'), ('BIM Centre, D108B, Research Room', 'research'),
 ('BIM Centre, D108, Foyer', 'foyer'), ('D108C', None), ('D108', None),
 ('Black Box, D108G', None), ('Black Box extended', None), ('', None), (None, None)])
def test_resolve_room(location, room):
    import main as api
    rooms = api.current_rooms()
    matches = [r['modelKey'] for r in rooms if automatic_compatibility(r['modelKey'], location, rooms) == 'same']
    assert (matches[0] if len(matches) == 1 else None) == room

def test_same_room_required():
    require_same_room('black', {'current_location': 'D108C, Black Box'})
    for location in ('D108G', None, 'D108C, D108G'):
        with pytest.raises(HTTPException): require_same_room('black', {'current_location': location})
    import main as api
    assert automatic_compatibility('foyer', 'Black Box, D108C, BIM Centre', api.current_rooms()) == 'mismatch'

def test_verification_rejects_unknown_and_mismatched_room(monkeypatch, tmp_path):
    import main as api
    from fastapi.testclient import TestClient
    from sqlite_ifc_provider import SqliteIfcProvider
    from ifc_sync import IfcInventory
    provider = SqliteIfcProvider(IfcInventory(tmp_path / 'ifc.db'))
    monkeypatch.setattr(provider, 'active_revision', lambda: 'a' * 64)
    monkeypatch.setattr(api, 'IFC_INDEX_STORE', provider)
    monkeypatch.setenv('FOBE_ENABLE_MAPPING_WRITES', 'true')
    calls = []
    class Store:
        def get(self, *args): return {'itemit_item_id': 'asset'}
        def verify_sources(self, *args, **kwargs): calls.append(args)
    monkeypatch.setattr(api, 'mapping_store', lambda: Store())
    monkeypatch.setattr(api, 'load_verification_bundle', lambda: None)
    for location in (None, 'D108G', 'D108C, D108G'):
        monkeypatch.setattr(api, 'source_snapshots', lambda *args: ({'ifc': {}, 'itemit': {'current_location': location}}, {'ifc': True, 'itemit': True}))
        response = TestClient(api.app, headers={'X-IFC-Revision': 'a' * 64}).post('/mappings/verify', json={'model_key': 'black', 'ifc_global_id': 'g', 'source_revision': 'a' * 64})
        assert response.status_code == 422
    assert not calls

def test_automatic_resolution_conflicts_and_extensibility():
    rooms = automatic_room_candidates(['meeting-room', 'other-room'], ['Meeting Room, D109', 'Other Room, D110'])
    assert automatic_compatibility('meeting-room', 'Meeting Room, D109', rooms) == 'same'
    assert automatic_compatibility('meeting-room', None, rooms) == 'unknown'
    assert automatic_compatibility('meeting-room', 'Meeting Room, D109, D110', rooms) == 'unknown'
    with pytest.raises(RoomRegistryError):
        automatic_room_candidates(['Meeting-Room', 'meeting room'], [])


def test_rooms_endpoint_and_unavailable_resolution(monkeypatch):
    from fastapi.testclient import TestClient
    import main as api
    assert TestClient(api.app).get('/rooms').status_code == 200
    def unavailable(): raise RoomRegistryError('unavailable')
    monkeypatch.setattr(api, 'current_rooms', unavailable)
    assert TestClient(api.app).get('/rooms').status_code == 503

def test_existing_verified_mismatch_is_reported_without_changing_mapping(monkeypatch, tmp_path):
    import sqlite3
    import main as api
    from fastapi.testclient import TestClient
    path = tmp_path / 'inventory.db'
    with sqlite3.connect(path) as conn:
        conn.execute('CREATE TABLE items (id TEXT, is_active INTEGER)')
        conn.execute('CREATE TABLE item_locations (item_id TEXT, location TEXT)')
        conn.execute("INSERT INTO items VALUES ('asset', 1)")
        conn.execute("INSERT INTO item_locations VALUES ('asset', 'White Box, D108G')")
    row = {'model_key': 'black', 'ifc_global_id': 'g', 'itemit_item_id': 'asset', 'verification_status': 'VERIFIED'}
    class Store:
        def list(self): return [row]
    monkeypatch.setenv('FOBE_ENABLE_MAPPING_WRITES', 'true')
    monkeypatch.setattr(api, 'DATABASE_PATH', path)
    monkeypatch.setattr(api, 'mapping_store', lambda: Store())
    response = TestClient(api.app).get('/mappings/pending-verification')
    assert response.status_code == 200
    assert response.json()[0]['room_issue'] == 'mismatch'
    assert row['verification_status'] == 'VERIFIED'
