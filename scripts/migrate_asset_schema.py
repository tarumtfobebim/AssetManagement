"""Explicit, transactional retirement of unmapped-change monitor tables."""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from storage.asset_schema import CURRENT_SCHEMA_VERSION, legacy_monitor_tables, minimized_profile_updates, migrate_asset_schema
from storage.database_config import asset_database_path, connect_sqlite


def inspect(path: Path) -> tuple[int, tuple[str, ...], int, int, int]:
    with connect_sqlite(path, readonly=True) as connection:
        updates, before, after = minimized_profile_updates(connection)
        return connection.execute("PRAGMA user_version").fetchone()[0], legacy_monitor_tables(connection), len(updates), before, after


def apply(path: Path) -> dict:
    with connect_sqlite(path) as connection:
        connection.execute("BEGIN IMMEDIATE")
        return migrate_asset_schema(connection)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", required=True, help="Asset SQLite path; relative paths use the repository root")
    parser.add_argument("--apply", action="store_true", help="Apply the transactional migration")
    args = parser.parse_args()
    path = asset_database_path(args.database)
    if not path.is_file():
        raise SystemExit(f"SQLite database not found: {path}")
    version, tables, profiles, before, after = inspect(path)
    print(f"Database: {path}")
    print(f"Schema version: {version}")
    print("Retired tables: " + (", ".join(tables) if tables else "none"))
    print(f"ItemIT profile projection: {profiles} rows ({before} -> {after} bytes)")
    if not args.apply:
        print("Dry run only; no database changes were made.")
        return 0
    result = apply(path)
    removed = result['removed_tables']
    print("Removed: " + (", ".join(removed) if removed else "none (already migrated)"))
    print(f"Minimized ItemIT profiles: {result['profile_rows']} ({result['profile_bytes_before']} -> {result['profile_bytes_after']} bytes)")
    print(f"Schema version: {CURRENT_SCHEMA_VERSION}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
