import json
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

from storage.asset_schema import mark_fresh_schema_current
from storage.database_config import asset_database_path, connect_sqlite

DB_PATH = asset_database_path()


def ensure_sync_run_table(conn):
    """Create the audit trail for completed synchronizations."""
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS sync_runs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            started_at TEXT NOT NULL,
            completed_at TEXT NOT NULL,
            status TEXT NOT NULL CHECK (status = 'SUCCESS'),
            item_count INTEGER NOT NULL,
            collection_count INTEGER NOT NULL,
            location_count INTEGER NOT NULL,
            change_count INTEGER NOT NULL
        )
        """
    )


def record_successful_sync(
    started_at, item_count, collection_count, location_count, change_count,
    db_path=DB_PATH,
):
    """Record a successful completed run after all snapshot writes commit."""
    with closing(connect_sqlite(db_path)) as conn, conn:
        ensure_sync_run_table(conn)
        conn.execute(
            """
            INSERT INTO sync_runs (
                started_at, completed_at, status, item_count, collection_count,
                location_count, change_count
            ) VALUES (?, ?, 'SUCCESS', ?, ?, ?, ?)
            """,
            (
                started_at,
                datetime.now(timezone.utc).isoformat(),
                item_count, collection_count, location_count, change_count,
            ),
        )


def insert_successful_sync(
    conn, started_at, item_count, collection_count, location_count, change_count
):
    """Insert a success record using the caller's active transaction."""
    ensure_sync_run_table(conn)
    conn.execute(
        """
        INSERT INTO sync_runs (
            started_at, completed_at, status, item_count, collection_count,
            location_count, change_count
        ) VALUES (?, ?, 'SUCCESS', ?, ?, ?, ?)
        """,
        (
            started_at,
            datetime.now(timezone.utc).isoformat(),
            item_count,
            collection_count,
            location_count,
            change_count,
        ),
    )


def last_successful_run(db_path=DB_PATH):
    """Return the latest successful run, or ``None`` before initialization."""
    db_path = asset_database_path(db_path)
    if not db_path.exists():
        return None
    with closing(connect_sqlite(db_path)) as conn:
        ensure_sync_run_table(conn)
        return conn.execute(
            "SELECT * FROM sync_runs WHERE status = 'SUCCESS' "
            "ORDER BY id DESC LIMIT 1"
        ).fetchone()



def latest_completed_sync(db_path=DB_PATH, *, now=None):
    """Read a fully completed success without mutating the history database."""
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        raise ValueError('Current time must be timezone-aware')
    path = asset_database_path(db_path)
    with closing(connect_sqlite(path, readonly=True, timeout=5)) as conn:
        columns = {row[1] for row in conn.execute('PRAGMA table_info(sync_runs)')}
        if not columns or 'process_completed_at' not in columns:
            return None  # Legacy/empty history has no trustworthy completion marker.
        required = {'started_at', 'completed_at', 'status'}
        if not required.issubset(columns):
            raise sqlite3.DatabaseError('Synchronization history has an invalid schema')
        rows = conn.execute("SELECT started_at, completed_at, process_completed_at FROM sync_runs WHERE status = 'SUCCESS' AND process_completed_at IS NOT NULL").fetchall()
    valid = []
    for row in rows:
        try:
            started, completed, marker = (datetime.fromisoformat(value.replace('Z', '+00:00')) for value in row)
            if any(value.tzinfo is None for value in (started, completed, marker)):
                continue
            if started <= completed <= marker <= now:
                valid.append(marker.astimezone(timezone.utc))
        except (ValueError, TypeError, AttributeError):
            continue
    return max(valid, default=None)

def mark_sync_process_completed(started_at, db_path=DB_PATH):
    """Mark the existing transactional success record after the full run returns."""
    with closing(connect_sqlite(db_path)) as conn, conn:
        conn.execute('BEGIN IMMEDIATE')
        ensure_sync_run_table(conn)
        columns = {row[1] for row in conn.execute('PRAGMA table_info(sync_runs)')}
        if 'process_completed_at' not in columns:
            conn.execute('ALTER TABLE sync_runs ADD COLUMN process_completed_at TEXT')
        cursor = conn.execute(
            "UPDATE sync_runs SET process_completed_at = ? WHERE started_at = ? AND status = 'SUCCESS'",
            (datetime.now(timezone.utc).isoformat(), started_at),
        )
        if cursor.rowcount != 1:
            raise RuntimeError('Unable to identify the successful synchronization record')


def ensure_deletion_columns(conn):
    """Migrate an existing database without dropping or resetting any data.

    Call inside a transaction when modifying existing data.
    """
    for table in ("items", "collections"):
        columns = {
            row[1] for row in conn.execute(f"PRAGMA table_info({table})")
        }
        if "is_active" not in columns:
            conn.execute(
                f"ALTER TABLE {table} "
                "ADD COLUMN is_active INTEGER NOT NULL DEFAULT 1"
            )


def save_initial_baseline(items, collections, current_locations, run_started_at=None):
    """Store the first snapshot without producing change events."""

    if not items or not collections:
        raise ValueError("Cannot initialize an empty baseline.")

    item_ids = [item.get("id") for item in items]
    collection_ids = [col.get("id") for col in collections]

    if (
        any(not item_id for item_id in item_ids)
        or len(item_ids) != len(set(item_ids))
    ):
        raise ValueError("Invalid or duplicate item IDs.")

    if (
        any(not col_id for col_id in collection_ids)
        or len(collection_ids) != len(set(collection_ids))
    ):
        raise ValueError("Invalid or duplicate collection IDs.")

    DB_PATH.parent.mkdir(parents=True, exist_ok=True)

    with closing(connect_sqlite(DB_PATH)) as conn, conn:

        conn.executescript("""
            CREATE TABLE IF NOT EXISTS items (
                id TEXT PRIMARY KEY,
                name TEXT,
                serial TEXT,
                archived INTEGER,
                raw_json TEXT NOT NULL,
                is_active INTEGER NOT NULL DEFAULT 1
            );

            CREATE TABLE IF NOT EXISTS collections (
                id TEXT PRIMARY KEY,
                name TEXT,
                parent_id TEXT,
                raw_json TEXT NOT NULL,
                is_active INTEGER NOT NULL DEFAULT 1
            );

            CREATE TABLE IF NOT EXISTS item_locations (
                item_id TEXT PRIMARY KEY,
                location TEXT NOT NULL,
                FOREIGN KEY (item_id) REFERENCES items(id)
            );

            CREATE TABLE IF NOT EXISTS sync_metadata (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS change_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                event_type TEXT NOT NULL,
                item_id TEXT,
                previous_value TEXT,
                new_value TEXT,
                detected_at TEXT NOT NULL
            );
        """)
        # The API always reads membership data, even before itemit has returned
        # any memberships.  Create the empty, canonical membership tables with
        # the baseline so a newly initialized database is immediately readable.
        # (The regular synchronizer calls the same helper before reconciling.)
        from handlers.collection_membership_sync import ensure_table
        ensure_table(conn)
        ensure_sync_run_table(conn)
        mark_fresh_schema_current(conn)

        # Also upgrades older baselines that predate is_active.
        ensure_deletion_columns(conn)

        existing = conn.execute(
            "SELECT value FROM sync_metadata "
            "WHERE key = 'baseline_initialized'"
        ).fetchone()

        if existing:
            print("Baseline already exists. No data overwritten.")
            return False

        with conn:
            for item in items:
                conn.execute(
                    """
                    INSERT INTO items
                    (id, name, serial, archived, raw_json)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (
                        item["id"],
                        item.get("name"),
                        item.get("serial"),
                        int(bool(item.get("archived", False))),
                        json.dumps(item, ensure_ascii=False),
                    ),
                )

            for collection in collections:
                parent = collection.get("parent") or {}
                conn.execute(
                    """
                    INSERT INTO collections
                    (id, name, parent_id, raw_json)
                    VALUES (?, ?, ?, ?)
                    """,
                    (
                        collection["id"],
                        collection.get("name"),
                        parent.get("id"),
                        json.dumps(collection, ensure_ascii=False),
                    ),
                )

            known_ids = set(item_ids)
            for item_id, location in current_locations.items():
                if item_id not in known_ids:
                    continue
                conn.execute(
                    """
                    INSERT INTO item_locations (item_id, location)
                    VALUES (?, ?)
                    """,
                    (item_id, location),
                )

            conn.execute(
                """
                INSERT INTO sync_metadata (key, value)
                VALUES (?, ?)
                """,
                (
                    "baseline_initialized",
                    datetime.now(timezone.utc).isoformat(),
                ),
            )
            if run_started_at:
                insert_successful_sync(
                    conn,
                    run_started_at,
                    len(items),
                    len(collections),
                    len(current_locations),
                    0,
                )

    print("\nInitial baseline successfully created!")
    print("Items stored:", len(items))
    print("Collections stored:", len(collections))
    print("Items with locations:", len(set(current_locations) & set(item_ids)))
    print("Change events: 0")
    return True
