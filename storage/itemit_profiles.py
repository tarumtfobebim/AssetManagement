"""Optional ItemIT profile enrichment; inventory remains authoritative."""
import json
import re
import sqlite3
from datetime import datetime, timezone
from storage.database_config import asset_database_path, connect_sqlite

NESTED = ('information', 'tags', 'items', 'issues', 'reminders')
PRIVATE = re.compile(r'email|phone|mobile|contact|person|staff|employee|address|gps|coordinate', re.I)
EMAIL = re.compile(r'\b[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}\b')
PHONE = re.compile(r'(?<!\w)\+?\d[\d ()-]{7,}\d(?!\w)')


def validate_profiles(profiles, items):
    if not isinstance(profiles, list):
        raise ValueError('Invalid profile snapshot')
    expected = {item['id'] for item in items if isinstance(item, dict) and item.get('id')}
    if len(expected) != len(items):
        raise ValueError('Invalid item identities')
    identities = set()
    for profile in profiles:
        if not isinstance(profile, dict) or not isinstance(profile.get('id'), str) or not profile['id'] or profile['id'] in identities:
            raise ValueError('Missing or duplicate profile identity')
        identities.add(profile['id'])
        for field in NESTED:
            value = profile.get(field)
            if value is None:
                continue
            if not isinstance(value, dict) or not isinstance(value.get('results'), list) or not isinstance(value.get('total'), int) or isinstance(value.get('total'), bool) or value['total'] < 0 or value['total'] != len(value['results']):
                raise ValueError(f'Incomplete profile {field}')
    if identities != expected:
        raise ValueError('Profile identities do not match inventory')


def _initialize(conn):
    conn.execute('''CREATE TABLE IF NOT EXISTS itemit_profiles (
        item_id TEXT PRIMARY KEY, profile_json TEXT NOT NULL, retrieved_at TEXT NOT NULL)''')
    conn.execute('''CREATE TABLE IF NOT EXISTS itemit_profile_sync (
        id INTEGER PRIMARY KEY CHECK(id=1), status TEXT NOT NULL,
        attempted_at TEXT NOT NULL, completed_at TEXT, last_success_at TEXT, profile_count INTEGER)''')


def synchronize_profiles(client, items, started_at, db_path):
    """Record independent outcome, replacing data only after complete validation."""
    try:
        profiles = client.get_all_item_profiles(force_refresh=True)
        validate_profiles(profiles, items)
        now = datetime.now(timezone.utc).isoformat()
        with connect_sqlite(asset_database_path(db_path)) as conn:
            _initialize(conn)
            conn.executemany('INSERT OR REPLACE INTO itemit_profiles(item_id,profile_json,retrieved_at) VALUES(?,?,?)',
                [(p['id'], json.dumps(minimize_profile(p), ensure_ascii=False, sort_keys=True), now) for p in profiles])
            conn.execute('DELETE FROM itemit_profiles WHERE item_id NOT IN (SELECT id FROM items)')
            conn.execute('''INSERT OR REPLACE INTO itemit_profile_sync VALUES(1,'SUCCESS',?,?,?,?)''',
                         (started_at, now, now, len(profiles)))
        return 'SUCCESS'
    except Exception:
        try:
            with connect_sqlite(asset_database_path(db_path)) as conn:
                _initialize(conn)
                conn.execute('''INSERT INTO itemit_profile_sync(id,status,attempted_at,completed_at)
                    VALUES(1,'FAILED',?,?) ON CONFLICT(id) DO UPDATE SET status='FAILED',
                    attempted_at=excluded.attempted_at,completed_at=excluded.completed_at''',
                    (started_at, datetime.now(timezone.utc).isoformat()))
        except sqlite3.Error:
            pass
        return 'FAILED'


def _safe_scalar(value):
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, str) and not EMAIL.search(value) and not PHONE.search(value):
        return value
    return None


def _select(obj, fields):
    if obj is None:
        return None
    if not isinstance(obj, dict):
        return None
    return {key: _safe_scalar(obj[key]) for key in fields if key in obj}


def minimize_profile(profile):
    """Keep only the structural profile fields consumed by ``public_profile``.

    Validation occurs before this projection is stored. The retained shape is
    intentionally compatible with ``public_profile`` so API responses do not
    change while unneeded upstream response data is never persisted.
    """
    if not isinstance(profile, dict):
        raise ValueError('Invalid ItemIT profile')
    result = {}
    for key in ('parent', 'template'):
        if key in profile:
            result[key] = _select(profile[key], ('id', 'name', 'type'))
    if 'assignee' in profile:
        result['assignee'] = None if profile['assignee'] is None else {'assigned': bool(profile['assignee'])}
    for key, fields in (
        ('tags', ('id',)),
        ('items', ('id', 'name', 'type')),
        ('issues', ('id', 'status', 'priority', 'resolved')),
        ('reminders', ('id', 'date', 'status')),
    ):
        if key not in profile:
            continue
        container = profile[key]
        if container is None:
            result[key] = None
        elif isinstance(container, dict) and isinstance(container.get('results'), list):
            result[key] = {
                'total': len(container['results']),
                'results': [_select(row, fields) for row in container['results'] if isinstance(row, dict)],
            }
    if 'seen' in profile:
        seen = profile['seen']
        result['seen'] = None if seen is None else {'at': _select(seen.get('at'), ('timestamp',))} if isinstance(seen, dict) else None
    return result


def public_profile(profile):
    """Expose only approved, non-personal structural asset fields."""
    if not isinstance(profile, dict):
        return None
    result = {}
    for key in ('parent', 'template'):
        if key in profile:
            result[key] = _select(profile[key], ('id', 'name', 'type'))
    if 'assignee' in profile:
        result['assignee'] = None if profile['assignee'] is None else {'assigned': bool(profile['assignee'])}
    for key, output, fields in (
        ('tags', 'tags', ('id',)),
        ('items', 'children', ('id', 'name', 'type')),
        ('issues', 'issues', ('id', 'status', 'priority', 'resolved')),
        ('reminders', 'reminders', ('id', 'date', 'status')),
    ):
        if key not in profile:
            continue
        container = profile[key]
        if container is None:
            result[output] = None
        elif isinstance(container, dict) and isinstance(container.get('results'), list):
            result[output] = [_select(item, fields) for item in container['results'] if isinstance(item, dict)]
    if 'seen' in profile:
        seen = profile['seen']
        if seen is None: result['last_seen'] = None
        elif isinstance(seen, dict): result['last_seen'] = _select(seen.get('at'), ('timestamp',))
    return result
