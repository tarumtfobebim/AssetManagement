"""Explicit migrations for the local ItemIT inventory database."""
from __future__ import annotations

import json
import sqlite3

from storage.itemit_profiles import minimize_profile


CURRENT_SCHEMA_VERSION = 3
RETIRED_UNMAPPED_MONITOR_TABLES = (
    "completed_itemit_observations",
    "completed_itemit_checkpoints",
    "item_collection_monitor_snapshots",
)


def legacy_monitor_tables(connection: sqlite3.Connection) -> tuple[str, ...]:
    existing = {
        row[0]
        for row in connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
    }
    return tuple(name for name in RETIRED_UNMAPPED_MONITOR_TABLES if name in existing)


def mark_fresh_schema_current(connection: sqlite3.Connection) -> None:
    """Mark a new, legacy-free database without silently migrating old data."""
    if not legacy_monitor_tables(connection):
        version = connection.execute("PRAGMA user_version").fetchone()[0]
        if version <= CURRENT_SCHEMA_VERSION:
            connection.execute(f"PRAGMA user_version = {CURRENT_SCHEMA_VERSION}")


def migrate_retired_unmapped_monitor(connection: sqlite3.Connection) -> tuple[str, ...]:
    """Drop only retired monitor tables in the caller's transaction.

    The caller owns ``BEGIN IMMEDIATE`` so a failure rolls back all drops and
    the schema version together. This intentionally does not run at startup.
    """
    removed = legacy_monitor_tables(connection)
    for table in removed:
        connection.execute(f'DROP TABLE "{table}"')
    return removed


def minimize_stored_profiles(connection: sqlite3.Connection) -> tuple[int, int, int]:
    """Replace complete ItemIT responses with the supported public projection.

    Returns ``(row_count, before_bytes, after_bytes)`` and relies on the
    caller's transaction for rollback if any stored payload is invalid.
    """
    updates, before, after = minimized_profile_updates(connection)
    connection.executemany('UPDATE itemit_profiles SET profile_json=? WHERE item_id=?', updates)
    return len(updates), before, after


def minimized_profile_updates(connection: sqlite3.Connection) -> tuple[list[tuple[str, str]], int, int]:
    """Build the profile migration plan without changing the database."""
    exists = connection.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='itemit_profiles'").fetchone()
    if not exists:
        return [], 0, 0
    updates, before, after = [], 0, 0
    for item_id, payload in connection.execute('SELECT item_id, profile_json FROM itemit_profiles'):
        try:
            minimized = json.dumps(minimize_profile(json.loads(payload)), ensure_ascii=False, sort_keys=True)
        except (TypeError, ValueError, json.JSONDecodeError) as error:
            raise sqlite3.DatabaseError(f'Invalid stored ItemIT profile for {item_id}') from error
        before += len(payload.encode('utf-8'))
        after += len(minimized.encode('utf-8'))
        updates.append((minimized, item_id))
    return updates, before, after


def migrate_asset_schema(connection: sqlite3.Connection) -> dict[str, int | tuple[str, ...]]:
    """Apply all approved asset-database migrations in the caller's transaction."""
    version = connection.execute("PRAGMA user_version").fetchone()[0]
    if version > CURRENT_SCHEMA_VERSION:
        raise sqlite3.DatabaseError("Database schema is newer than this application supports")
    removed = migrate_retired_unmapped_monitor(connection) if version < 2 else ()
    profile_rows = profile_before = profile_after = 0
    if version < 3:
        profile_rows, profile_before, profile_after = minimize_stored_profiles(connection)
    connection.execute(f"PRAGMA user_version = {CURRENT_SCHEMA_VERSION}")
    return {
        'removed_tables': removed,
        'profile_rows': profile_rows,
        'profile_bytes_before': profile_before,
        'profile_bytes_after': profile_after,
    }
