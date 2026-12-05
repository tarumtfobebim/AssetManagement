import sqlite3

import pytest

from storage.asset_schema import CURRENT_SCHEMA_VERSION, RETIRED_UNMAPPED_MONITOR_TABLES, migrate_asset_schema
from storage.database_config import asset_database_path, connect_sqlite
from storage.itemit_profiles import public_profile


def tables(path):
    with connect_sqlite(path, readonly=True) as connection:
        return {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}


def legacy_database(path):
    with connect_sqlite(path) as connection:
        connection.executescript("""
            CREATE TABLE items (id TEXT PRIMARY KEY, raw_json TEXT NOT NULL, is_active INTEGER NOT NULL);
            CREATE TABLE completed_itemit_observations (sync_started_at TEXT NOT NULL, item_id TEXT NOT NULL, snapshot_json TEXT NOT NULL, PRIMARY KEY(sync_started_at, item_id));
            CREATE TABLE completed_itemit_checkpoints (sync_started_at TEXT PRIMARY KEY, max_event_id INTEGER NOT NULL);
            CREATE TABLE item_collection_monitor_snapshots (item_id TEXT NOT NULL, sync_started_at TEXT NOT NULL, snapshot_json TEXT NOT NULL, PRIMARY KEY(item_id, sync_started_at));
            CREATE TABLE itemit_profiles (item_id TEXT PRIMARY KEY, profile_json TEXT NOT NULL, retrieved_at TEXT NOT NULL);
            INSERT INTO completed_itemit_observations VALUES ('run', 'item', '{}');
            INSERT INTO completed_itemit_checkpoints VALUES ('run', 1);
            INSERT INTO itemit_profiles VALUES ('item', '{"id":"item","tags":{"total":1,"results":[{"id":"tag","uri":"private"}]},"comments":[{"text":"private"}]}', 'now');
        """)


def test_migration_removes_only_retired_monitor_tables_and_is_idempotent(tmp_path):
    path = tmp_path / "legacy.db"; legacy_database(path)
    with connect_sqlite(path) as connection:
        connection.execute("BEGIN IMMEDIATE")
        result = migrate_asset_schema(connection)
        assert result['removed_tables'] == RETIRED_UNMAPPED_MONITOR_TABLES
        assert result['profile_rows'] == 1
        assert result['profile_bytes_after'] < result['profile_bytes_before']
    assert "items" in tables(path)
    assert not set(RETIRED_UNMAPPED_MONITOR_TABLES) & tables(path)
    with connect_sqlite(path) as connection:
        connection.execute("BEGIN IMMEDIATE")
        repeated = migrate_asset_schema(connection)
        assert repeated['removed_tables'] == () and repeated['profile_rows'] == 0
        assert connection.execute("PRAGMA user_version").fetchone()[0] == CURRENT_SCHEMA_VERSION
    with connect_sqlite(path, readonly=True) as connection:
        minimized = connection.execute('SELECT profile_json FROM itemit_profiles WHERE item_id="item"').fetchone()[0]
    assert public_profile(__import__('json').loads(minimized)) == {'tags': [{'id': 'tag'}]}


def test_migration_rollback_preserves_tables_when_transaction_fails(tmp_path):
    path = tmp_path / "legacy.db"; legacy_database(path)
    with pytest.raises(RuntimeError):
        with connect_sqlite(path) as connection:
            connection.execute("BEGIN IMMEDIATE")
            migrate_asset_schema(connection)
            raise RuntimeError("simulated interruption")
    assert set(RETIRED_UNMAPPED_MONITOR_TABLES) <= tables(path)
    with connect_sqlite(path, readonly=True) as connection:
        assert connection.execute("PRAGMA user_version").fetchone()[0] == 0


def test_version_two_migrates_profiles_without_retired_tables(tmp_path):
    path = tmp_path / 'version-two.db'
    with connect_sqlite(path) as connection:
        connection.executescript("""
            CREATE TABLE itemit_profiles (item_id TEXT PRIMARY KEY, profile_json TEXT NOT NULL, retrieved_at TEXT NOT NULL);
            INSERT INTO itemit_profiles VALUES ('item', '{"tags":{"total":1,"results":[{"id":"tag","uri":"private"}]},"photos":["private"]}', 'stamp');
            PRAGMA user_version = 2;
        """)
        connection.execute('BEGIN IMMEDIATE')
        result = migrate_asset_schema(connection)
        assert result['removed_tables'] == () and result['profile_rows'] == 1
    with connect_sqlite(path, readonly=True) as connection:
        payload, timestamp = connection.execute('SELECT profile_json,retrieved_at FROM itemit_profiles').fetchone()
        assert timestamp == 'stamp' and public_profile(__import__('json').loads(payload)) == {'tags': [{'id': 'tag'}]}
        assert connection.execute('PRAGMA user_version').fetchone()[0] == CURRENT_SCHEMA_VERSION


def test_newer_schema_is_not_downgraded(tmp_path):
    path = tmp_path / 'newer.db'
    with connect_sqlite(path) as connection:
        connection.execute('PRAGMA user_version = 99')
        connection.execute('BEGIN IMMEDIATE')
        with pytest.raises(sqlite3.DatabaseError):
            migrate_asset_schema(connection)
    with connect_sqlite(path, readonly=True) as connection:
        assert connection.execute('PRAGMA user_version').fetchone()[0] == 99


def test_fresh_baseline_uses_current_schema_without_retired_monitor_tables(monkeypatch, tmp_path):
    import storage.database as inventory
    path = tmp_path / "fresh.db"
    monkeypatch.setattr(inventory, "DB_PATH", path)
    assert inventory.save_initial_baseline(
        [{"id": "item", "name": "Chair"}],
        [{"id": "collection", "name": "Furniture"}],
        {"item": "Room 1"},
    )
    assert not set(RETIRED_UNMAPPED_MONITOR_TABLES) & tables(path)
    with connect_sqlite(path, readonly=True) as connection:
        assert connection.execute("PRAGMA user_version").fetchone()[0] == CURRENT_SCHEMA_VERSION


def test_resolver_uses_repository_root_and_connection_enforces_foreign_keys(monkeypatch, tmp_path):
    monkeypatch.setenv("FOBE_ASSET_DB", "runtime/inventory.db")
    path = asset_database_path()
    assert path.name == "inventory.db" and path.parent.name == "runtime"
    with connect_sqlite(tmp_path / "foreign-keys.db") as connection:
        assert connection.execute("PRAGMA foreign_keys").fetchone()[0] == 1
