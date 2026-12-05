import json
import sqlite3
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'FOBE-API'))
from storage.itemit_profiles import minimize_profile, public_profile, synchronize_profiles, validate_profiles
from api.itemit_client import ItemitClient
import main as backend

class Client:
    def __init__(self, profiles=None, error=None): self.profiles, self.error = profiles, error
    def get_all_item_profiles(self, force_refresh=False):
        assert force_refresh
        if self.error: raise self.error
        return self.profiles

@pytest.fixture
def db(tmp_path):
    path = tmp_path / 'assets.db'
    with sqlite3.connect(path) as conn:
        conn.executescript("CREATE TABLE items(id TEXT PRIMARY KEY,name TEXT,raw_json TEXT,is_active INTEGER); CREATE TABLE item_locations(item_id TEXT,location TEXT); CREATE TABLE item_collections(item_id TEXT,collection_id TEXT,source TEXT); CREATE TABLE collections(id TEXT,name TEXT); INSERT INTO items VALUES('a','Asset','{\"id\":\"a\",\"name\":\"Asset\"}',1);")
    return path

def test_pagination_and_incomplete_pages():
    pages = {0:{'total':2,'results':[{'id':'a'}]}, 1:{'total':2,'results':[{'id':'b'}]}}
    assert len(ItemitClient._paginate(lambda skip,limit: pages[skip], 'profiles', 1)) == 2
    with pytest.raises(RuntimeError): ItemitClient._paginate(lambda skip,limit: {'total':2,'results':[]}, 'profiles', 1)

def test_complete_profiles_and_preservation_on_failure(db):
    profile = {'id':'a','information':{'total':1,'results':[{'name':'X-axis','text':'0'}]},'tags':{'total':0,'results':[]}}
    assert synchronize_profiles(Client([profile]), [{'id':'a'}], 'now', db) == 'SUCCESS'
    for bad in ([profile,profile], [{'id':'a','information':{'total':2,'results':[]}}], []):
        assert synchronize_profiles(Client(bad), [{'id':'a'}], 'later', db) == 'FAILED'
    assert synchronize_profiles(Client(error=RuntimeError('offline')), [{'id':'a'}], 'later', db) == 'FAILED'
    with sqlite3.connect(db) as conn:
        assert json.loads(conn.execute('select profile_json from itemit_profiles').fetchone()[0]) == minimize_profile(profile)
        assert conn.execute('select status,last_success_at from itemit_profile_sync').fetchone()[0] == 'FAILED'
        assert conn.execute('select last_success_at from itemit_profile_sync').fetchone()[0]

def test_projection_preserves_missing_null_empty_and_filters_private():
    profile = {'information':{'total':2,'results':[{'name':'X-axis','text':'0'},{'name':'email','text':'private@example.com'}]},'tags':{'total':0,'results':[]},'parent':None,'photos':{'results':[{'secret':'x'}]},'seen':{'at':{'timestamp':'2026','address':'private'}}}
    result = public_profile(profile)
    assert 'information' not in result
    assert result['tags'] == [] and result['parent'] is None
    assert 'value' not in result and 'photos' not in result
    assert result['last_seen'] == {'timestamp':'2026'}

def test_existing_and_enriched_asset_responses(db,monkeypatch):
    monkeypatch.setattr(backend, 'DATABASE_PATH', db)
    assert backend.inventory_assets()[0]['name'] == 'Asset'
    assert 'additional_properties' not in backend.inventory_assets()[0]
    assert synchronize_profiles(Client([{'id':'a','tags':{'total':0,'results':[]}}]), [{'id':'a'}], 'now', db) == 'SUCCESS'
    asset = backend.inventory_assets()[0]
    assert asset['additional_properties']['tags'] == []
    assert backend.get_asset('a')['additional_properties'] == asset['additional_properties']
    assert backend.health()['itemit_profile_sync']['status'] == 'SUCCESS'


def test_projection_excludes_unapproved_and_private_data():
    result = public_profile({'information':{'total':1,'results':[{'name':'Salary','text':'5000'}]}, 'value':{'purchasePrice':100}, 'tags':{'total':1,'results':[{'id':'tag-1','uri':'https://private.example/token'}]}, 'assignee':{'name':'Private Name','id':'private'}, 'issues':{'total':1,'results':[{'id':'i','description':'private text','status':'OPEN'}]}})
    assert 'information' not in result and 'value' not in result
    assert result['tags'] == [{'id':'tag-1'}] and result['assignee'] == {'assigned':True}
    assert result['issues'] == [{'id':'i','status':'OPEN'}]

def test_failed_enrichment_exposes_stale_status(db, monkeypatch):
    monkeypatch.setattr(backend, 'DATABASE_PATH', db)
    assert synchronize_profiles(Client([{'id':'a','tags':{'total':0,'results':[]}}]), [{'id':'a'}], 'now', db) == 'SUCCESS'
    assert synchronize_profiles(Client(error=RuntimeError('failure')), [{'id':'a'}], 'later', db) == 'FAILED'
    asset=backend.inventory_assets()[0]
    assert asset['additional_properties_status'] == 'FAILED' and asset['additional_properties']['tags'] == []
