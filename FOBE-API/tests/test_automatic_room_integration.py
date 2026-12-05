import pytest
import sqlite3
from fastapi import HTTPException
import main
from room_resolution import automatic_room_candidates, automatic_compatibility, RoomRegistryError


def test_distinctive_unambiguous_partial_match_can_authorize():
    rooms = automatic_room_candidates(['black-room', 'white-room', 'research-room', 'foyer'],
                                      ['Black Box, D108C, BIM Centre', 'Research Room, D108B, BIM Centre'])
    black = next(room for room in rooms if room['modelKey'] == 'black-room')
    assert black['locations'] == ['Black Box, D108C, BIM Centre']
    assert automatic_compatibility('black-room', black['locations'][0], rooms) == 'same'
    assert automatic_compatibility('research-room', 'Research Room, D108B, BIM Centre', rooms) == 'same'
    assert automatic_compatibility('foyer', 'Research Room, D108B, BIM Centre', rooms) == 'mismatch'


def test_conflicting_exact_components_fail_closed():
    rooms = automatic_room_candidates(['North Room', 'South Room'], ['North Room, South Room'])
    assert automatic_compatibility('North Room', 'North Room, South Room', rooms) == 'unknown'


def test_conflicting_distinctive_keyword_and_duplicate_models_fail_closed():
    rooms = automatic_room_candidates(['North Room', 'South Room'], ['North Room, South Annex'])
    assert automatic_compatibility('North Room', 'North Room, South Annex', rooms) == 'unknown'
    with pytest.raises(RoomRegistryError):
        automatic_room_candidates(['North-Room', 'north room'], ['North Room'])


def test_multiple_location_identifiers_fail_closed():
    rooms = automatic_room_candidates(['North Room'], ['North Room, A101, B202'])
    assert automatic_compatibility('North Room', 'North Room, A101, B202', rooms) == 'unknown'


def test_mapping_validation_rejects_recommendations(monkeypatch):
    rooms = automatic_room_candidates(['black-room'], ['Black Box, D108C', 'Black Storage, D108D'])
    monkeypatch.setattr(main, 'current_rooms', lambda: rooms)
    with pytest.raises(HTTPException) as error:
        main.require_same_room('black-room', {'current_location': 'Black Box, D108C'})
    assert error.value.status_code == 422


def test_shared_keywords_and_generic_only_remain_unresolved():
    rooms = automatic_room_candidates(['North Lab', 'North Store', 'East Room'], ['North Box, A100', 'Room, C300', None])
    assert automatic_compatibility('North Lab', 'North Box, A100', rooms) == 'unknown'
    assert automatic_compatibility('North Store', 'North Box, A100', rooms) == 'unknown'
    assert automatic_compatibility('East Room', 'Room, C300', rooms) == 'unknown'
    assert automatic_compatibility('East Room', None, rooms) == 'unknown'


def test_changed_location_names_use_no_static_aliases():
    rooms = automatic_room_candidates(['Purple Studio'], ['Purple Workshop, P101'])
    assert automatic_compatibility('Purple Studio', 'Purple Workshop, P101', rooms) == 'same'
    assert automatic_compatibility('Purple Studio', 'Yellow Workshop, P101', rooms) == 'unknown'


def test_automatic_endpoint_uses_local_inventory_and_candidate_models(monkeypatch, tmp_path):
    db = tmp_path / 'inventory.db'
    with sqlite3.connect(db) as conn:
        conn.executescript('CREATE TABLE items(id TEXT, is_active INTEGER); CREATE TABLE item_locations(item_id TEXT, location TEXT);')
        conn.execute('INSERT INTO items VALUES (?, ?)', ('asset', 1))
        conn.execute('INSERT INTO item_locations VALUES (?, ?)', ('asset', 'Research Room, Example'))
    monkeypatch.setattr(main, 'DATABASE_PATH', db)
    monkeypatch.setattr(main, 'IFC_INDEX_STORE', type('Store', (), {'records': lambda self: [{'model_key': 'building'}, {'model_key': 'research-room'}]})())
    result = main.get_rooms()['rooms']
    assert result[0]['locations'] == ['Research Room, Example']
    main.require_same_room('research-room', {'current_location': 'Research Room, Example'})


@pytest.mark.parametrize('keys', [
    ['building', 'black', 'white', 'research', 'foyer'],
    ['building', 'black-room', 'white-room', 'research-room', 'foyer'],
])
def test_json_model_keys_match_synchronized_locations(keys):
    locations = ['Black Box, D108C, BIM Centre', 'BIM Centre, D108G, White Box',
                 'Research Room, D108B, BIM Centre', 'BIM Centre, D108, Foyer']
    rooms = automatic_room_candidates(keys, locations)
    for key, location in zip(keys[1:], locations):
        assert automatic_compatibility(key, location, rooms) == 'same'
    assert automatic_compatibility(keys[1], locations[1], rooms) == 'mismatch'


def test_pending_reviews_survive_room_resolution_failure(monkeypatch, tmp_path):
    from fastapi.testclient import TestClient
    db = tmp_path / 'inventory.db'
    with sqlite3.connect(db) as conn:
        conn.executescript("CREATE TABLE items(id TEXT,is_active INTEGER); CREATE TABLE item_locations(item_id TEXT,location TEXT); INSERT INTO items VALUES('asset',1); INSERT INTO item_locations VALUES('asset','Room');")
    row = {'model_key': 'room', 'ifc_global_id': 'g', 'itemit_item_id': 'asset',
           'mapping_status': 'CONFIRMED', 'is_mapped': True, 'verification_status': 'PENDING_VERIFICATION',
           'verified_snapshots': {'ifc': {}, 'itemit': {}}, 'detected_changes': [
               {'source': 'itemit', 'type': 'MODIFIED', 'field': 'name', 'previous': 'A', 'latest': 'B'}]}
    class Store:
        def list(self): return [row]
    monkeypatch.setenv('FOBE_ENABLE_MAPPING_WRITES', 'true')
    monkeypatch.setattr(main, 'DATABASE_PATH', db)
    monkeypatch.setattr(main, 'mapping_store', lambda: Store())
    def unavailable(): raise RoomRegistryError('unavailable')
    monkeypatch.setattr(main, 'current_rooms', unavailable)
    client = TestClient(main.app)
    assert client.get('/rooms').status_code == 503
    response = client.get('/mappings/pending-verification')
    assert response.status_code == 200
    assert response.json()[0]['room_issue'] == 'unknown'
    assert response.json()[0]['detected_changes'][0]['latest'] == 'B'
    with pytest.raises(RoomRegistryError): main.require_same_room('room', {'current_location': 'Room'})
    assert row['verification_status'] == 'PENDING_VERIFICATION'
