"""Independent IFC inventory synchronization. Not wired into production routes."""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import sys
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from scripts.generate_ifc_index import discover, index_file, GUID
from storage.change_properties import differences
from storage.run_lock import SyncRunLock
from ifc_index_store import normalise_ifc_element

EXTRACTION_VERSION = 'ifcopenshell-index-v1'
DEFAULT_DB = ROOT / 'data' / 'ifc_sync.db'
DEFAULT_SOURCE = ROOT / 'ifc-source'

def repository_path(value):
    path = Path(value)
    return (path if path.is_absolute() else ROOT / path).resolve()


def now():
    return datetime.now(timezone.utc).isoformat()


def file_hash(path):
    digest = hashlib.sha256()
    with Path(path).open('rb') as source:
        for block in iter(lambda: source.read(1024 * 1024), b''):
            digest.update(block)
    return digest.hexdigest()


class IfcSyncError(RuntimeError):
    def __init__(self, message, code='SYNC_FAILED'):
        super().__init__(message)
        self.code = code


class IfcInventory:
    def __init__(self, database=None):
        self.path = repository_path(database or os.getenv('FOBE_IFC_SYNC_DB') or DEFAULT_DB)

    @contextmanager
    def connect(self):
        conn = sqlite3.connect(self.path, timeout=10)
        conn.row_factory = sqlite3.Row
        conn.execute('PRAGMA foreign_keys=ON')
        conn.execute('PRAGMA busy_timeout=10000')
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    def initialize(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as conn:
            conn.execute('PRAGMA journal_mode=WAL')
            conn.executescript('''
            CREATE TABLE IF NOT EXISTS ifc_models (
                id INTEGER PRIMARY KEY, model_key TEXT NOT NULL, source_file TEXT NOT NULL,
                source_sha256 TEXT NOT NULL, extraction_version TEXT NOT NULL, created_at TEXT NOT NULL,
                UNIQUE(model_key,source_file,source_sha256,extraction_version));
            CREATE TABLE IF NOT EXISTS ifc_elements (
                model_id INTEGER NOT NULL REFERENCES ifc_models(id), global_id TEXT NOT NULL,
                element_json TEXT NOT NULL, PRIMARY KEY(model_id,global_id));
            CREATE TABLE IF NOT EXISTS ifc_revisions (
                revision TEXT PRIMARY KEY, created_at TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS ifc_revision_models (
                revision TEXT NOT NULL REFERENCES ifc_revisions(revision), model_key TEXT NOT NULL,
                model_id INTEGER NOT NULL REFERENCES ifc_models(id), PRIMARY KEY(revision,model_key));
            CREATE TABLE IF NOT EXISTS ifc_change_events (
                id INTEGER PRIMARY KEY, revision TEXT NOT NULL REFERENCES ifc_revisions(revision),
                model_key TEXT NOT NULL, global_id TEXT NOT NULL, event_type TEXT NOT NULL,
                previous_json TEXT, latest_json TEXT, changes_json TEXT NOT NULL, detected_at TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS ifc_sync_runs (
                id TEXT PRIMARY KEY, started_at TEXT NOT NULL, completed_at TEXT,
                status TEXT NOT NULL, revision TEXT, error TEXT, error_code TEXT);
            CREATE TABLE IF NOT EXISTS ifc_sync_metadata (key TEXT PRIMARY KEY,value TEXT NOT NULL);
            CREATE INDEX IF NOT EXISTS ifc_events_revision ON ifc_change_events(revision,model_key);
            ''')

    def active_revision(self):
        with self.connect() as conn:
            row = conn.execute("SELECT value FROM ifc_sync_metadata WHERE key='active_revision'").fetchone()
            return row['value'] if row else None

    def models(self, revision=None):
        with self.connect() as conn:
            revision = revision or self.active_revision()
            if not revision: return []
            rows = conn.execute('''SELECT m.*,count(e.global_id) AS element_count FROM ifc_revision_models r
                JOIN ifc_models m ON m.id=r.model_id LEFT JOIN ifc_elements e ON e.model_id=m.id
                WHERE r.revision=? GROUP BY m.id ORDER BY r.model_key''', (revision,)).fetchall()
            if not rows: raise IfcSyncError('IFC revision unavailable')
            return [dict(row) for row in rows]

    def index(self, model_key, revision=None):
        with self.connect() as conn:
            if revision is None:
                row = conn.execute("SELECT value FROM ifc_sync_metadata WHERE key='active_revision'").fetchone()
                revision = row['value'] if row else None
            row = conn.execute('''SELECT m.* FROM ifc_revision_models r JOIN ifc_models m ON m.id=r.model_id
                WHERE r.revision=? AND r.model_key=?''', (revision, model_key)).fetchone()
            if not row: raise IfcSyncError('IFC model or revision unavailable')
            elements = [json.loads(e['element_json']) for e in conn.execute('SELECT element_json FROM ifc_elements WHERE model_id=? ORDER BY global_id', (row['id'],))]
            return {'schemaVersion': '1.0', 'generatedAt': row['created_at'], 'generator': 'fobe-ifcopenshell-indexer-v1',
                    'modelKey': model_key, 'sourceFile': row['source_file'], 'sourceSha256': row['source_sha256'],
                    'elementCount': len(elements), 'stableIdentityCount': len(elements), 'elements': elements}

    def element(self, model_key, global_id, revision=None):
        with self.connect() as conn:
            if revision is None:
                active = conn.execute("SELECT value FROM ifc_sync_metadata WHERE key='active_revision'").fetchone()
                revision = active['value'] if active else None
            model = conn.execute('SELECT model_id FROM ifc_revision_models WHERE revision=? AND model_key=?', (revision, model_key)).fetchone()
            if not model: raise IfcSyncError('IFC model or revision unavailable')
            row = conn.execute('SELECT element_json FROM ifc_elements WHERE model_id=? AND global_id=?', (model['model_id'], global_id)).fetchone()
            return json.loads(row['element_json']) if row else None


class IfcSynchronizer:
    def __init__(self, database=None, source_dir=None, *, lock_path=None, extraction_version=EXTRACTION_VERSION, extractor=index_file):
        self.inventory = IfcInventory(database)
        self.source = repository_path(source_dir or os.getenv('IFC_SOURCE_DIR') or DEFAULT_SOURCE)
        self.lock = Path(lock_path or self.inventory.path.with_suffix('.lock'))
        self.extraction_version = extraction_version
        self.extractor = extractor

    def synchronize(self, *, allow_model_additions=False):
        started = now(); run_id = uuid.uuid4().hex
        with SyncRunLock(self.lock, started_at=started):
            self.inventory.initialize()
            with self.inventory.connect() as conn:
                conn.execute("UPDATE ifc_sync_runs SET status='INTERRUPTED',completed_at=?,error='Previous owner exited before completion' WHERE status='RUNNING'", (started,))
                conn.execute('INSERT INTO ifc_sync_runs(id,started_at,status) VALUES(?,?,?)', (run_id, started, 'RUNNING'))
            try:
                result = self._run(run_id, allow_model_additions)
                return result
            except Exception as error:
                with self.inventory.connect() as conn:
                    code = getattr(error, 'code', 'SOURCE_UNAVAILABLE' if isinstance(error, OSError) else 'SYNC_FAILED')
                    conn.execute("UPDATE ifc_sync_runs SET status='FAILED',completed_at=?,error=?,error_code=? WHERE id=?", (now(), str(error)[:2000], code, run_id))
                raise

    def _run(self, run_id, allow_model_additions):
        try: files = discover(self.source)
        except (OSError, ValueError) as error: raise IfcSyncError(f'IFC source unavailable: {error}', 'SOURCE_UNAVAILABLE') from error
        old_revision = self.inventory.active_revision()
        old_models = {row['model_key']: row for row in self.inventory.models(old_revision)} if old_revision else {}
        paths = {p.stem: p for p in files}
        missing, added = set(old_models) - set(paths), set(paths) - set(old_models)
        if missing:
            added_hashes = {file_hash(paths[key]) for key in added}
            renamed = any(old_models[key]['source_sha256'] in added_hashes for key in missing)
            if renamed: raise IfcSyncError(f'Missing models and possible rename: {sorted(missing)}', 'POSSIBLE_RENAME')
            raise IfcSyncError(f'Missing models: {sorted(missing)}', 'MISSING_MODEL')
        if old_revision and added and not allow_model_additions:
            raise IfcSyncError(f'Model additions require explicit authorization: {sorted(added)}', 'IDENTITY_APPROVAL_REQUIRED')
        staged = {}
        with self.inventory.connect() as conn:
            for key, path in paths.items():
                digest = file_hash(path)
                existing = conn.execute('SELECT id FROM ifc_models WHERE model_key=? AND source_file=? AND source_sha256=? AND extraction_version=?', (key, path.name, digest, self.extraction_version)).fetchone()
                elements = None if existing else self.extractor(path)
                if file_hash(path) != digest: raise IfcSyncError(f'IFC source changed during extraction: {path.name}', 'SOURCE_CHANGED')
                if elements is not None:
                    identities = [row.get('identity', {}).get('globalId') for row in elements]
                    if not identities or len(set(identities)) != len(identities) or any(not isinstance(g, str) or not GUID.fullmatch(g) for g in identities) or any(row['identity'].get('modelKey') != key for row in elements):
                        raise IfcSyncError(f'Invalid or duplicate IFC identity: {key}')
                    try: json.dumps(elements, allow_nan=False)
                    except (TypeError, ValueError) as error: raise IfcSyncError(f'Invalid IFC element values: {key}') from error
                staged[key] = {'path': path, 'hash': digest, 'id': existing['id'] if existing else None, 'elements': elements}
        if {p.name for p in discover(self.source)} != {p.name for p in files} or any(file_hash(row['path']) != row['hash'] for row in staged.values()):
            raise IfcSyncError('IFC sources changed while synchronization was running', 'SOURCE_CHANGED')
        digest_input = [(key, staged[key]['hash'], self.extraction_version) for key in sorted(staged)]
        revision = hashlib.sha256(json.dumps(digest_input, ensure_ascii=False, separators=(',', ':')).encode()).hexdigest()
        if revision == old_revision:
            with self.inventory.connect() as conn:
                conn.execute("UPDATE ifc_sync_runs SET status='UNCHANGED',completed_at=?,revision=? WHERE id=?", (now(), revision, run_id))
            return {'status': 'UNCHANGED', 'revision': revision, 'models': len(staged), 'extracted': 0, 'events': 0}
        events = 0
        with self.inventory.connect() as conn:
            conn.execute('BEGIN IMMEDIATE')
            conn.execute('INSERT OR IGNORE INTO ifc_revisions VALUES (?,?)', (revision, now()))
            for key, data in staged.items():
                model_id = data['id']
                if model_id is None:
                    cursor = conn.execute('INSERT INTO ifc_models(model_key,source_file,source_sha256,extraction_version,created_at) VALUES (?,?,?,?,?)', (key, data['path'].name, data['hash'], self.extraction_version, now()))
                    model_id = cursor.lastrowid
                    conn.executemany('INSERT INTO ifc_elements VALUES (?,?,?)', [(model_id, row['identity']['globalId'], json.dumps(row, ensure_ascii=False, sort_keys=True)) for row in data['elements']])
                conn.execute('INSERT OR IGNORE INTO ifc_revision_models VALUES (?,?,?)', (revision, key, model_id))
                if key not in old_models or old_models[key]['id'] == model_id: continue
                old = {r['global_id']: json.loads(r['element_json']) for r in conn.execute('SELECT global_id,element_json FROM ifc_elements WHERE model_id=?', (old_models[key]['id'],))}
                new = {r['global_id']: json.loads(r['element_json']) for r in conn.execute('SELECT global_id,element_json FROM ifc_elements WHERE model_id=?', (model_id,))}
                for guid in sorted(old.keys() | new.keys()):
                    before, after = old.get(guid), new.get(guid)
                    change = differences('ifc', normalise_ifc_element(before), normalise_ifc_element(after)) if before and after else {}
                    kind = 'ADDED' if before is None else 'REMOVED' if after is None else 'MODIFIED' if change else None
                    if kind:
                        conn.execute('INSERT INTO ifc_change_events(revision,model_key,global_id,event_type,previous_json,latest_json,changes_json,detected_at) VALUES(?,?,?,?,?,?,?,?)', (revision, key, guid, kind, json.dumps(before), json.dumps(after), json.dumps(change), now()))
                        events += 1
            conn.execute("INSERT INTO ifc_sync_metadata(key,value) VALUES('active_revision',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (revision,))
            conn.execute("UPDATE ifc_sync_runs SET status='SUCCESS',completed_at=?,revision=? WHERE id=?", (now(), revision, run_id))
        return {'status': 'SUCCESS', 'revision': revision, 'models': len(staged), 'extracted': sum(row['elements'] is not None for row in staged.values()), 'events': events}
