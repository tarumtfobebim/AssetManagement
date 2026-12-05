import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor

import ifcopenshell
import ifcopenshell.guid
import pytest

from ifc_sync import IfcInventory, IfcSynchronizer, IfcSyncError
from storage.run_lock import SyncAlreadyRunning


def make_ifc(path, guid=None, name='Original'):
    model = ifcopenshell.file(schema='IFC4')
    wall = model.create_entity('IfcWall', GlobalId=guid or ifcopenshell.guid.new(), Name=name, Tag='tag')
    model.write(str(path))
    return wall.GlobalId


@pytest.fixture
def setup(tmp_path):
    source = tmp_path / 'source'; source.mkdir()
    guid = make_ifc(source / 'First Room.ifc')
    make_ifc(source / 'Second.ifc', guid=guid)
    sync = IfcSynchronizer(tmp_path / 'ifc.db', source)
    return sync, source, guid


def change_name(path, guid, name):
    model = ifcopenshell.open(str(path)); model.by_guid(guid).Name = name; model.write(str(path))


def test_initial_unchanged_modifications_and_pinned_reads(setup):
    sync, source, guid = setup
    first = sync.synchronize(); assert first['models'] == 2 and first['extracted'] == 2 and first['events'] == 0
    unchanged = sync.synchronize(); assert unchanged['status'] == 'UNCHANGED' and unchanged['revision'] == first['revision']
    change_name(source / 'First Room.ifc', guid, 'Changed')
    second = sync.synchronize(); assert second['extracted'] == 1 and second['events'] == 1
    assert sync.inventory.element('First Room', guid, first['revision'])['name'] == 'Original'
    assert sync.inventory.element('First Room', guid, second['revision'])['name'] == 'Changed'
    assert sync.inventory.element('Second', guid, second['revision'])['name'] == 'Original'
    change_name(source / 'First Room.ifc', guid, 'Again')
    assert sync.synchronize()['events'] == 1
    with sync.inventory.connect() as conn:
        assert conn.execute('SELECT count(*) FROM ifc_models').fetchone()[0] == 4
        assert conn.execute('SELECT count(*) FROM ifc_change_events').fetchone()[0] == 2


def test_added_and_removed_elements_within_valid_model(setup):
    sync, source, guid = setup; first = sync.synchronize()
    path = source / 'First Room.ifc'; model = ifcopenshell.open(str(path))
    model.remove(model.by_guid(guid)); new_id = ifcopenshell.guid.new(); model.create_entity('IfcWall', GlobalId=new_id, Name='New'); model.write(str(path))
    result = sync.synchronize(); assert result['events'] == 2
    with sync.inventory.connect() as conn:
        assert {r[0] for r in conn.execute('SELECT event_type FROM ifc_change_events WHERE revision=?', (result['revision'],))} == {'ADDED', 'REMOVED'}
    assert sync.inventory.element('First Room', guid, first['revision']) is not None


def test_missing_invalid_and_model_additions_preserve_active_revision(setup):
    sync, source, guid = setup; revision = sync.synchronize()['revision']
    missing = source / 'Second.ifc'; original = missing.read_bytes(); missing.unlink()
    with pytest.raises(IfcSyncError, match='Missing models'): sync.synchronize()
    with sync.inventory.connect() as conn:
        assert conn.execute("SELECT error_code FROM ifc_sync_runs WHERE status='FAILED'").fetchone()[0] == 'MISSING_MODEL'
    missing.write_bytes(b'invalid')
    with pytest.raises(Exception): sync.synchronize()
    missing.write_bytes(original); make_ifc(source / 'Third.ifc')
    with pytest.raises(IfcSyncError, match='additions'): sync.synchronize()
    assert sync.inventory.active_revision() == revision
    assert sync.synchronize(allow_model_additions=True)['models'] == 3


def test_rename_does_not_activate_even_when_additions_are_allowed(setup):
    sync, source, _ = setup; revision = sync.synchronize()['revision']
    (source / 'Second.ifc').rename(source / 'Renamed.ifc')
    with pytest.raises(IfcSyncError, match='possible rename'):
        sync.synchronize(allow_model_additions=True)
    assert IfcInventory(sync.inventory.path).active_revision() == revision
    with sync.inventory.connect() as conn:
        assert conn.execute("SELECT error_code FROM ifc_sync_runs WHERE status='FAILED'").fetchone()[0] == 'POSSIBLE_RENAME'


def test_real_duplicate_ids_within_ifc_are_rejected(setup):
    sync, source, guid = setup; revision = sync.synchronize()['revision']
    path = source / 'First Room.ifc'; model = ifcopenshell.open(str(path))
    model.create_entity('IfcWall', GlobalId=guid, Name='Duplicate'); model.write(str(path))
    with pytest.raises(ValueError, match='Duplicate IFC GlobalId'):
        sync.synchronize()
    assert sync.inventory.active_revision() == revision


def test_changed_during_extraction_and_duplicate_id_fail_closed(setup):
    sync, source, guid = setup; revision = sync.synchronize()['revision']
    path = source / 'First Room.ifc'; change_name(path, guid, 'New')
    original = sync.extractor
    def changing(p):
        rows = original(p); change_name(p, guid, 'Changed again'); return rows
    sync.extractor = changing
    with pytest.raises(IfcSyncError, match='changed during'): sync.synchronize()
    assert sync.inventory.active_revision() == revision
    sync.extractor = lambda p: [{'identity': {'modelKey': p.stem, 'globalId': guid}}] * 2
    with pytest.raises(IfcSyncError, match='duplicate'): sync.synchronize()
    assert sync.inventory.active_revision() == revision


def test_rollback_and_recovery_of_abandoned_attempt(setup):
    sync, source, guid = setup; first = sync.synchronize()['revision']
    with sync.inventory.connect() as conn:
        conn.execute("INSERT INTO ifc_sync_runs(id,started_at,status) VALUES('abandoned','2000','RUNNING')")
        conn.execute("CREATE TRIGGER reject_activation BEFORE UPDATE ON ifc_sync_metadata BEGIN SELECT RAISE(ABORT, 'blocked'); END")
    change_name(source / 'First Room.ifc', guid, 'Changed')
    with pytest.raises(sqlite3.IntegrityError): sync.synchronize()
    assert IfcInventory(sync.inventory.path).active_revision() == first
    with sync.inventory.connect() as conn:
        assert conn.execute("SELECT status FROM ifc_sync_runs WHERE id='abandoned'").fetchone()[0] == 'INTERRUPTED'
        assert conn.execute('SELECT count(*) FROM ifc_change_events').fetchone()[0] == 0
        conn.execute('DROP TRIGGER reject_activation')
    assert sync.synchronize()['status'] == 'SUCCESS'


def test_competing_synchronization_and_concurrent_reader(setup):
    sync, source, guid = setup; first = sync.synchronize()['revision']
    change_name(source / 'First Room.ifc', guid, 'New')
    entered, release = threading.Event(), threading.Event(); original = sync.extractor
    def slow(path):
        entered.set(); assert release.wait(15); return original(path)
    sync.extractor = slow
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(sync.synchronize)
        assert entered.wait(15)
        assert sync.inventory.element('First Room', guid, first)['name'] == 'Original'
        with pytest.raises(SyncAlreadyRunning): sync.synchronize()
        release.set(); result = future.result(timeout=30)
    assert sync.inventory.element('First Room', guid, result['revision'])['name'] == 'New'


def test_open_sqlite_reader_keeps_old_snapshot_during_activation(setup):
    sync, source, guid = setup; first = sync.synchronize()['revision']
    change_name(source / 'First Room.ifc', guid, 'New')
    with sync.inventory.connect() as reader:
        reader.execute('BEGIN')
        assert reader.execute("SELECT value FROM ifc_sync_metadata WHERE key='active_revision'").fetchone()[0] == first
        with ThreadPoolExecutor(max_workers=1) as pool:
            next_revision = pool.submit(sync.synchronize).result(timeout=30)['revision']
        assert reader.execute("SELECT value FROM ifc_sync_metadata WHERE key='active_revision'").fetchone()[0] == first
        assert sync.inventory.active_revision() == next_revision
        reader.rollback()
    assert sync.inventory.element('First Room', guid, first)['name'] == 'Original'


def test_extraction_version_change_rebuilds_without_false_modification(setup):
    sync, source, guid = setup; before = sync.synchronize()
    sync.extraction_version = 'test-next-version'
    after = sync.synchronize()
    assert after['extracted'] == 2 and after['events'] == 0 and before['revision'] != after['revision']
