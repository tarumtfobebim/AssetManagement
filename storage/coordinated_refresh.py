"""Durable bookkeeping for the existing backend refresh coordinator."""
import sqlite3
import json
import os
from storage.run_lock import process_identity, owner_is_stale
from datetime import datetime, timedelta, timezone
from pathlib import Path
from storage.database_config import asset_database_path, connect_sqlite

MAX_ATTEMPTS = 6

def read_occurrence(path, due):
    path = asset_database_path(path)
    if not path.is_file(): return None
    with connect_sqlite(path, readonly=True) as conn:
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='coordinated_refresh_occurrences'").fetchone(): return None
        row = conn.execute('SELECT status, attempts, next_retry_at FROM coordinated_refresh_occurrences WHERE due=?', (due,)).fetchone()
        return dict(zip(('status','attempts','next_retry_at'), row)) if row else None

def begin_occurrence(path, due):
    with connect_sqlite(asset_database_path(path), timeout=10) as conn:
        conn.execute('BEGIN IMMEDIATE')
        conn.execute('''CREATE TABLE IF NOT EXISTS coordinated_refresh_occurrences (
            due TEXT PRIMARY KEY, status TEXT NOT NULL, attempts INTEGER NOT NULL,
            started_at TEXT NOT NULL, completed_at TEXT, next_retry_at TEXT, outcomes TEXT, owner TEXT)''')
        row = conn.execute('SELECT status, attempts, next_retry_at, owner FROM coordinated_refresh_occurrences WHERE due=?', (due,)).fetchone()
        now = datetime.now(timezone.utc)
        if row and row[0] == 'RUNNING' and not owner_is_stale(row[3] or ''):
            return False
        if row and (row[0] == 'COMPLETED' or row[1] >= MAX_ATTEMPTS or (row[2] and datetime.fromisoformat(row[2]) > now)):
            return False
        alive, process_start = process_identity(os.getpid())
        if alive is not True or not process_start: raise RuntimeError('Cannot identify refresh owner')
        owner = json.dumps({'pid': os.getpid(), 'process_start': process_start})
        attempts = (row[1] if row else 0) + 1
        conn.execute('''INSERT INTO coordinated_refresh_occurrences(due,status,attempts,started_at,completed_at,next_retry_at,outcomes,owner)
            VALUES(?,'RUNNING',?,?,NULL,NULL,NULL,?) ON CONFLICT(due) DO UPDATE SET
            status='RUNNING', attempts=excluded.attempts, started_at=excluded.started_at,
            completed_at=NULL, next_retry_at=NULL, outcomes=NULL, owner=excluded.owner''', (due, attempts, now.isoformat(), owner))
        return True

def finish_occurrence(path, due, status, outcomes):
    import json
    now = datetime.now(timezone.utc)
    with connect_sqlite(asset_database_path(path), timeout=10) as conn:
        conn.execute('BEGIN IMMEDIATE')
        row = conn.execute('SELECT attempts FROM coordinated_refresh_occurrences WHERE due=?', (due,)).fetchone()
        if not row: raise RuntimeError('Scheduled occurrence was not started')
        retry = (now + timedelta(seconds=min(3600, 60 * 2 ** (row[0] - 1)))).isoformat() if status != 'COMPLETED' and row[0] < MAX_ATTEMPTS else None
        conn.execute('UPDATE coordinated_refresh_occurrences SET status=?,completed_at=?,next_retry_at=?,outcomes=? WHERE due=?',
                     (status, now.isoformat(), retry, json.dumps(outcomes), due))
