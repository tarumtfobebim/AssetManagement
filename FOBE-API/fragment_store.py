"""Immutable, content-addressed fragments associated with IFC revisions.

An association records observed bytes, not proof of geometry provenance.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import tempfile
import threading
import uuid
from pathlib import Path

from ifc_sync import IfcInventory, IfcSyncError, IfcSynchronizer, file_hash, now
from storage.run_lock import SyncRunLock, SyncAlreadyRunning

ROOT = Path(__file__).resolve().parents[1]
HASH = re.compile(r'^[a-f0-9]{64}$')
_guard_lock = threading.Lock()
_guard = {}


def invalidate_fragment_availability(database):
    """Fail closed before work, including before a database write can fail."""
    key = str(Path(database).resolve())
    with _guard_lock:
        generation = _guard.get(key, (0, None))[0] + 1
        _guard[key] = (generation, None)
        return generation


def _validate_fragment_availability(database, generation, revision):
    key = str(Path(database).resolve())
    with _guard_lock:
        if _guard.get(key) == (generation, None): _guard[key] = (generation, revision)


def _fragment_availability_validated(database, revision):
    with _guard_lock:
        return _guard.get(str(Path(database).resolve()), (0, None))[1] == revision


class FragmentStore:
    def __init__(self, inventory=None, source=None, store=None):
        self.inventory = inventory or IfcInventory()
        def local_path(value):
            path = Path(value)
            return (path if path.is_absolute() else ROOT / path).resolve()
        self.source = local_path(source or os.getenv('FOBE_FRAGMENT_SOURCE_DIR') or 'fragment-source')
        self.store = local_path(store or os.getenv('FOBE_FRAGMENT_STORE_DIR') or 'data/fragment-store')

    def initialize(self):
        with self.inventory.connect() as conn:
            conn.executescript('''
                CREATE TABLE IF NOT EXISTS ifc_fragment_associations (
                    version TEXT PRIMARY KEY, revision TEXT NOT NULL REFERENCES ifc_revisions(revision),
                    model_key TEXT NOT NULL, filename TEXT NOT NULL, fragment_sha256 TEXT,
                    ifc_source_sha256 TEXT NOT NULL, file_size INTEGER, status TEXT NOT NULL,
                    previous_version TEXT REFERENCES ifc_fragment_associations(version), created_at TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS ifc_fragment_heads (
                    revision TEXT NOT NULL, model_key TEXT NOT NULL,
                    version TEXT NOT NULL REFERENCES ifc_fragment_associations(version),
                    PRIMARY KEY(revision, model_key));
                CREATE INDEX IF NOT EXISTS ifc_fragment_model ON ifc_fragment_associations(model_key, created_at);
                CREATE TABLE IF NOT EXISTS ifc_fragment_sync_attempts (
                    sequence INTEGER PRIMARY KEY AUTOINCREMENT, attempt_id TEXT NOT NULL UNIQUE,
                    revision TEXT NOT NULL REFERENCES ifc_revisions(revision), status TEXT NOT NULL,
                    started_at TEXT NOT NULL, completed_at TEXT);
            ''')

    @staticmethod
    def _stable_matches(path, digest, size=None):
        if path.is_symlink() or not path.is_file(): return False
        before = path.stat()
        if not before.st_size or (size is not None and before.st_size != size): return False
        first = file_hash(path)
        middle = path.stat()
        second = file_hash(path)
        after = path.stat()
        def identity(stat): return stat.st_size, stat.st_mtime_ns, stat.st_ino
        return identity(before) == identity(middle) == identity(after) and first == second == digest

    def revalidate_existing(self, ifc_source=None):
        """Validate existing heads without creating revisions, associations or snapshots."""
        generation = invalidate_fragment_availability(self.inventory.path)
        if not self.inventory.path.is_file(): return False
        source = Path(ifc_source).resolve() if ifc_source else IfcSynchronizer().source
        try:
            with SyncRunLock(self.inventory.path.with_suffix('.lock')):
                revision = self.inventory.active_revision()
                if not revision: return False
                models = self.inventory.models(revision)
                if not models or not source.is_dir(): return False
                expected = {m['source_file'] for m in models}
                actual = {p.name for p in source.iterdir() if p.suffix.lower() == '.ifc'}
                if expected != actual: return False
                with self.inventory.connect() as conn:
                    attempt = conn.execute('SELECT status FROM ifc_fragment_sync_attempts WHERE revision=? ORDER BY sequence DESC LIMIT 1', (revision,)).fetchone()
                    if not attempt or attempt['status'] != 'SUCCESS': return False
                    rows = {row['model_key']: dict(row) for row in conn.execute('''SELECT a.* FROM ifc_fragment_heads h JOIN ifc_fragment_associations a ON a.version=h.version WHERE h.revision=?''', (revision,))}
                if set(rows) != {model['model_key'] for model in models}: return False
                for model in models:
                    row = rows[model['model_key']]
                    filename = Path(model['source_file']).with_suffix('.frag').name
                    digest = row['fragment_sha256']
                    if (Path(model['source_file']).name != model['source_file'] or row['revision'] != revision or row['filename'] != filename
                        or row['ifc_source_sha256'] != model['source_sha256'] or row['status'] != 'UNVERIFIED'
                        or not isinstance(digest, str) or not HASH.fullmatch(digest) or not isinstance(row['file_size'], int) or row['file_size'] <= 0):
                        return False
                    if not self._stable_matches(source / model['source_file'], model['source_sha256']): return False
                    if not self._stable_matches(self.source / filename, digest, row['file_size']): return False
                    if not self._stable_matches(self.store / digest, digest, row['file_size']): return False
                if self.inventory.active_revision() != revision: return False
                _validate_fragment_availability(self.inventory.path, generation, revision)
                return _fragment_availability_validated(self.inventory.path, revision)
        except (OSError, ValueError, IfcSyncError, SyncAlreadyRunning, sqlite3.Error):
            return False

    def _snapshot(self, filename):
        if Path(filename).name != filename or not filename.lower().endswith('.frag'):
            raise ValueError('Invalid fragment filename')
        source = self.source / filename
        if source.is_symlink() or not source.is_file(): raise OSError('Fragment unavailable')
        self.store.mkdir(parents=True, exist_ok=True)
        descriptor, temp_name = tempfile.mkstemp(prefix='.fragment-', dir=self.store)
        temp = Path(temp_name)
        try:
            with os.fdopen(descriptor, 'wb') as target, source.open('rb') as stream:
                before = os.fstat(stream.fileno())
                digest = hashlib.sha256(); size = 0
                while block := stream.read(1024 * 1024):
                    target.write(block); digest.update(block); size += len(block)
                target.flush(); os.fsync(target.fileno())
                after = os.fstat(stream.fileno())
            current = source.stat()
            if not size or (before.st_size, before.st_mtime_ns, before.st_ino) != (after.st_size, after.st_mtime_ns, after.st_ino) or (after.st_size, after.st_mtime_ns, after.st_ino) != (current.st_size, current.st_mtime_ns, current.st_ino) or file_hash(source) != digest.hexdigest():
                raise OSError('Fragment changed or is empty')
            hexdigest = digest.hexdigest(); destination = self.store / hexdigest
            if destination.exists():
                if not destination.is_file() or destination.is_symlink() or file_hash(destination) != hexdigest: raise OSError('Stored fragment integrity failure')
            else:
                os.replace(temp, destination)
            return hexdigest, size
        finally:
            temp.unlink(missing_ok=True)

    def synchronize(self, revision):
        if not isinstance(revision, str) or not HASH.fullmatch(revision): raise IfcSyncError('Invalid IFC revision')
        generation = invalidate_fragment_availability(self.inventory.path)
        try:
            result = self._synchronize_locked(revision)
            if result['status'] == 'SUCCESS': _validate_fragment_availability(self.inventory.path, generation, revision)
            return result
        except SyncAlreadyRunning:
            # A conflicting IFC run has not begun a fragment attempt. Record
            # failure unless another fragment attempt already makes reads fail
            # closed. Do not supersede an active fragment attempt's outcome.
            self.initialize()
            with self.inventory.connect() as conn:
                conn.execute('BEGIN IMMEDIATE')
                running = conn.execute("SELECT 1 FROM ifc_fragment_sync_attempts WHERE revision=? AND status='RUNNING'", (revision,)).fetchone()
                if not running:
                    conn.execute("INSERT INTO ifc_fragment_sync_attempts(attempt_id,revision,status,started_at,completed_at) VALUES(?,?,'FAILED',?,?)", (uuid.uuid4().hex, revision, now(), now()))
            raise

    def _synchronize_locked(self, revision):
        with SyncRunLock(self.inventory.path.with_suffix('.lock')):
            self.initialize()
            attempt_id = uuid.uuid4().hex
            with self.inventory.connect() as conn:
                conn.execute('BEGIN IMMEDIATE')
                conn.execute("UPDATE ifc_fragment_sync_attempts SET status='INTERRUPTED', completed_at=? WHERE status='RUNNING'", (now(),))
                conn.execute("INSERT INTO ifc_fragment_sync_attempts(attempt_id,revision,status,started_at) VALUES(?,?,'RUNNING',?)", (attempt_id, revision, now()))
            try:
                result = self._synchronize_models(revision)
                with self.inventory.connect() as conn:
                    conn.execute('UPDATE ifc_fragment_sync_attempts SET status=?,completed_at=? WHERE attempt_id=?', ({'SUCCESS': 'SUCCESS', 'INCOMPLETE': 'PARTIAL', 'FAILED': 'FAILED'}[result['status']], now(), attempt_id))
                return result
            except BaseException as error:
                with self.inventory.connect() as conn:
                    conn.execute('UPDATE ifc_fragment_sync_attempts SET status=?,completed_at=? WHERE attempt_id=?', ('FAILED' if isinstance(error, Exception) else 'INTERRUPTED', now(), attempt_id))
                raise

    def _synchronize_models(self, revision):
            models = self.inventory.models(revision)
            results = []
            for model in models:
                key, source_hash = model['model_key'], model['source_sha256']
                filename = Path(model['source_file']).with_suffix('.frag').name
                with self.inventory.connect() as conn:
                    previous = conn.execute('''SELECT a.* FROM ifc_fragment_associations a
                        WHERE a.model_key=? AND a.fragment_sha256 IS NOT NULL ORDER BY a.created_at DESC LIMIT 1''', (key,)).fetchone()
                try:
                    digest, size = self._snapshot(filename)
                    if previous and previous['ifc_source_sha256'] == source_hash and previous['fragment_sha256'] == digest:
                        status = previous['status']
                    elif previous and previous['ifc_source_sha256'] != source_hash and previous['fragment_sha256'] == digest:
                        status = 'IFC_CHANGED_FRAGMENT_UNCHANGED'
                    else:
                        status = 'UNVERIFIED'
                except (OSError, ValueError):
                    digest = size = None; status = 'UNAVAILABLE'
                previous_version = previous['version'] if status == 'UNAVAILABLE' and previous else None
                payload = {'revision': revision, 'model_key': key, 'filename': filename, 'fragment_sha256': digest,
                           'ifc_source_sha256': source_hash, 'file_size': size, 'status': status, 'previous_version': previous_version}
                version = hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(',', ':'), ensure_ascii=False).encode()).hexdigest()
                with self.inventory.connect() as conn:
                    conn.execute('''INSERT OR IGNORE INTO ifc_fragment_associations(version,revision,model_key,filename,fragment_sha256,ifc_source_sha256,file_size,status,previous_version,created_at)
                        VALUES(?,?,?,?,?,?,?,?,?,?)''', (version, revision, key, filename, digest, source_hash, size, status, previous_version, now()))
                    conn.execute('''INSERT INTO ifc_fragment_heads(revision,model_key,version) VALUES(?,?,?)
                        ON CONFLICT(revision,model_key) DO UPDATE SET version=excluded.version''', (revision, key, version))
                results.append({'model_key': key, 'version': version, 'status': status})
            unavailable = sum(row['status'] == 'UNAVAILABLE' for row in results)
            return {'status': 'FAILED' if unavailable == len(results) else 'INCOMPLETE' if unavailable else 'SUCCESS', 'models': results}

    def metadata(self, revision, model_key, version=None):
        with self.inventory.connect() as conn:
            conn.execute('BEGIN')
            if version is None:
                attempt = conn.execute('SELECT status FROM ifc_fragment_sync_attempts WHERE revision=? ORDER BY sequence DESC LIMIT 1', (revision,)).fetchone()
                row = conn.execute('''SELECT a.* FROM ifc_fragment_heads h JOIN ifc_fragment_associations a ON a.version=h.version
                    WHERE h.revision=? AND h.model_key=?''', (revision, model_key)).fetchone()
                if not attempt or attempt['status'] != 'SUCCESS' or not _fragment_availability_validated(self.inventory.path, revision):
                    model = conn.execute('''SELECT m.source_file,m.source_sha256 FROM ifc_revision_models r JOIN ifc_models m ON m.id=r.model_id
                        WHERE r.revision=? AND r.model_key=?''', (revision, model_key)).fetchone()
                    if not model: raise IfcSyncError('Fragment association unavailable')
                    previous = None
                    if row:
                        previous_row = row if row['fragment_sha256'] else conn.execute('SELECT * FROM ifc_fragment_associations WHERE version=?', (row['previous_version'],)).fetchone()
                        if previous_row and previous_row['fragment_sha256']:
                            previous = {'revision': previous_row['revision'], 'version': previous_row['version'], 'fragment_sha256': previous_row['fragment_sha256'], 'stale': True}
                    return {'revision': revision, 'model_key': model_key, 'version': None,
                            'filename': Path(model['source_file']).with_suffix('.frag').name,
                            'fragment_sha256': None, 'ifc_source_sha256': model['source_sha256'],
                            'file_size': None, 'status': 'UNAVAILABLE', 'previous': previous,
                            'created_at': None, 'attempt_status': ('VALIDATION_REQUIRED' if attempt and attempt['status'] == 'SUCCESS' else attempt['status'] if attempt else 'NOT_SYNCHRONIZED')}
            else:
                row = conn.execute('SELECT * FROM ifc_fragment_associations WHERE revision=? AND model_key=? AND version=?', (revision, model_key, version)).fetchone()
            if not row: raise IfcSyncError('Fragment association unavailable')
            data = dict(row)
            if version is None: data['attempt_status'] = 'SUCCESS'
            if data['previous_version']:
                previous = conn.execute('SELECT revision,version,fragment_sha256 FROM ifc_fragment_associations WHERE version=?', (data['previous_version'],)).fetchone()
                data['previous'] = {**dict(previous), 'stale': True} if previous else None
            return data

    def binary(self, metadata):
        digest = metadata.get('fragment_sha256')
        if not isinstance(digest, str) or not HASH.fullmatch(digest): raise IfcSyncError('Fragment unavailable')
        path = self.store / digest
        if path.is_symlink() or not path.is_file() or file_hash(path) != digest or path.stat().st_size != metadata['file_size']:
            raise IfcSyncError('Fragment unavailable')
        return path
