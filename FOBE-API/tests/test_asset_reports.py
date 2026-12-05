import csv
import io
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from asset_reports import build_reports, csv_bytes, timestamp


def test_read_only_reports_join_and_format():
    mapping = {'model_key': 'black', 'ifc_global_id': 'one', 'itemit_item_id': 'asset', 'mapping_status': 'CONFIRMED', 'is_mapped': True, 'display_name': 'Mapped desk', 'display_name_source': 'CUSTOM', 'verification_status': 'PENDING_VERIFICATION', 'created_at': '2026-01-01T00:00:00Z', 'detected_changes': [{'type': 'MODIFIED', 'source': 'itemit', 'field': 'serial', 'previous': '001', 'latest': '=1+1'}, {'type': 'MODIFIED', 'source': 'ifc', 'field': 'ifc_name', 'previous': 'Old', 'latest': 'New'}]}
    ifc = [{'model_key': 'black', 'ifc_global_id': 'one', 'ifc_name': 'New', 'ifc_type': 'IFCFURNISHINGELEMENT'}, {'model_key': 'building', 'ifc_global_id': 'one', 'ifc_type': 'IFCFURNISHINGELEMENT'}, {'model_key': 'black', 'ifc_global_id': 'two', 'ifc_name': 'Unmapped', 'ifc_type': 'IFCFURNISHINGELEMENT'}]
    assets = [{'id': 'asset', 'name': 'Chair, "Blue"', 'serial': '001', 'is_active': True}, {'id': 'free', 'name': '自由\nDesk', 'is_active': True}]
    unmapped = [{'source_category': 'itemit', 'source_identity': 'free', 'source_name': '自由\nDesk', 'changed_fields': {'name': {'previous': 'Old', 'latest': 'New'}}}]
    reports = build_reports([mapping], ifc, assets, unmapped)
    register = reports['complete'][1]
    assert len(register) == 3
    assert [r['Record Type'] for r in register] == ['Confirmed mapping', 'Unmapped IFC element', 'Unmapped itemit asset']
    assert register[0]['Mapping Display Name'] == 'Mapped desk'
    assert register[0]['Review Status'] == 'Pending verification'
    assert register[2]['Review Status'] == 'Not applicable'
    assert register[2]['Detected Changes'] == ''
    assert len(reports['confirmed'][1]) == 0 and len(reports['changes'][1]) == 2
    data = csv_bytes(*reports['changes']); assert data.startswith(b'\xef\xbb\xbf')
    parsed = list(csv.DictReader(io.StringIO(data.decode('utf-8-sig'))))
    assert parsed[0]['Latest Value'] == "'=1+1" and parsed[0]['Previous Value'] == '001'
    assert parsed[1]['Source'] == 'IFC'
    assert timestamp('2026-01-01T00:00:00Z') == '2026-01-01 08:00:00'


def test_legacy_and_v2_mapping_normalization_for_reports():
    from firestore_mapping_store import FirestoreMappingStore
    from mapping_schema import to_v2
    legacy = {'model_key': 'black', 'ifc_global_id': 'guid', 'itemit_item_id': 'asset', 'mapping_status': 'CONFIRMED', 'is_mapped': True, 'verification_status': 'BASELINE_REQUIRED'}
    class Snapshot:
        exists = True
        def __init__(self, data): self.data = data
        def to_dict(self): return self.data
    for raw in (legacy, to_v2(legacy)):
        mapping = FirestoreMappingStore._serialize(Snapshot(raw))
        row = build_reports([mapping], [], [], [])['complete'][1][0]
        assert row['Mapping Status'] == 'Change Review'
        assert row['Review Status'] == 'Source unavailable'
        assert row['IFC GlobalId'] == 'guid' and row['itemit UUID'] == 'asset'


def test_http_report_reads_isolated_sqlite_and_valid_bundle_without_writes(tmp_path, monkeypatch):
    import json
    import sqlite3
    import ifcopenshell
    from fastapi.testclient import TestClient
    from ifc_sync import IfcSynchronizer
    from sqlite_ifc_provider import SqliteIfcProvider
    import main
    source = tmp_path / 'ifc-source'; source.mkdir()
    model = ifcopenshell.file(schema='IFC4')
    model.create_entity('IfcFurnishingElement', GlobalId='0abcdefghijklmnopqrstu', Name='Desk')
    model.write(str(source / 'black.ifc'))
    sync = IfcSynchronizer(tmp_path / 'ifc.db', source); sync.synchronize()
    monkeypatch.setenv('FOBE_IFC_SYNC_DB', str(sync.inventory.path))
    monkeypatch.setattr(main, 'IFC_INDEX_STORE', SqliteIfcProvider(sync.inventory))
    db = tmp_path / 'inventory.db'
    with sqlite3.connect(db) as conn:
        conn.executescript('CREATE TABLE items (id TEXT, name TEXT, raw_json TEXT, is_active INTEGER); CREATE TABLE item_locations (item_id TEXT, location TEXT); CREATE TABLE collections (id TEXT, name TEXT); CREATE TABLE item_collections (item_id TEXT, collection_id TEXT, source TEXT);')
        conn.execute('INSERT INTO items VALUES (?, ?, ?, ?)', ('asset', 'Chair', json.dumps({'id': 'asset', 'name': 'Chair'}), 1))
    class Store:
        def list(self): return [{'model_key': 'black', 'ifc_global_id': '0abcdefghijklmnopqrstu', 'itemit_item_id': 'asset', 'mapping_status': 'CONFIRMED', 'is_mapped': True, 'verification_status': 'VERIFIED', 'verified_snapshots': {'ifc': {'ifc_name': 'Desk'}, 'itemit': {'name': 'Chair'}}}]
        def list_history(self): return []
    monkeypatch.setenv('FOBE_ENABLE_MAPPING_WRITES', 'true')
    monkeypatch.setattr(main, 'DATABASE_PATH', db); monkeypatch.setattr(main, 'mapping_store', lambda: Store())
    monkeypatch.setattr(main, 'current_rooms', lambda: {})
    monkeypatch.setattr(main, 'automatic_compatibility', lambda *args: 'same')
    before = db.read_bytes()
    response = TestClient(main.app).get('/mapped-assets.csv?report=confirmed')
    assert response.status_code == 200
    assert response.content.startswith(b'\xef\xbb\xbf') and 'Confirmed_Mappings_' in response.headers['content-disposition']
    rows = list(csv.DictReader(io.StringIO(response.content.decode('utf-8-sig'))))
    assert len(rows) == 1 and rows[0]['itemit Asset Name'] == 'Chair'
    changed = TestClient(main.app).get('/mapped-assets.csv?report=changes')
    change_rows = list(csv.DictReader(io.StringIO(changed.content.decode('utf-8-sig'))))
    assert change_rows == []
    from openpyxl import load_workbook
    for report in ('complete', 'confirmed', 'changes'):
        csv_response = TestClient(main.app).get(f'/mapped-assets.csv?report={report}&format=csv')
        assert csv_response.status_code == 200 and csv_response.content.startswith(b'\xef\xbb\xbf')
        excel_response = TestClient(main.app).get(f'/mapped-assets.csv?report={report}&format=xlsx')
        assert excel_response.status_code == 200 and excel_response.content.startswith(b'PK\x03\x04')
        assert excel_response.headers['content-type'] == 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
        assert '.xlsx' in excel_response.headers['content-disposition']
        assert load_workbook(io.BytesIO(excel_response.content)).sheetnames[0] == 'Summary'
    assert before == db.read_bytes()
    assert not (tmp_path / 'monitor.db').exists()


def test_confirmed_report_uses_verified_values_until_verification():
    mapping = {'model_key': 'black', 'ifc_global_id': 'one', 'itemit_item_id': 'asset', 'mapping_status': 'CONFIRMED', 'is_mapped': True, 'display_name': 'Custom', 'verification_status': 'PENDING_VERIFICATION', 'verified_snapshots': {'ifc': {'ifc_name': 'Old', 'ifc_description': 'Original'}, 'itemit': {'name': 'Old asset', 'serial': 'OLD'}}}
    ifc = [{'model_key': 'black', 'ifc_global_id': 'one', 'ifc_name': 'New', 'ifc_description': 'Changed'}]
    assets = [{'id': 'asset', 'name': 'New asset', 'serial': 'NEW', 'is_active': True}]
    row = build_reports([mapping], ifc, assets, [])['complete'][1][0]
    assert (row['IFC Element Name'], row['IFC Description'], row['itemit Asset Name'], row['itemit Serial Number'], row['Mapping Display Name']) == ('Old', 'Original', 'Old asset', 'OLD', 'Custom')
    mapping['verified_snapshots'] = {'ifc': ifc[0], 'itemit': assets[0]}
    row = build_reports([mapping], ifc, assets, [])['complete'][1][0]
    assert (row['IFC Element Name'], row['IFC Description'], row['itemit Serial Number']) == ('New', 'Changed', 'NEW')


def test_refresh_checks_only_mapped_sources_without_monitor(tmp_path, monkeypatch):
    import main
    bundle = {'revision': 'a' * 64, 'models': {'Lab': [
        {'ifc_global_id': 'mapped'}, {'ifc_global_id': 'unmapped'}
    ]}}
    mapping = {'model_key': 'Lab', 'ifc_global_id': 'mapped', 'itemit_item_id': 'mapped-item', 'verification_version': 1}
    calls = []
    class Store:
        def list(self): return [mapping]
        def check_verification(self, model, guid, latest, available, version, current_bundle):
            calls.append((model, guid, latest, available))
            return {'verification_status': 'PENDING_VERIFICATION'}
    monkeypatch.setattr(main, 'mapping_store', lambda: Store())
    monkeypatch.setattr(main, 'load_verification_bundle', lambda: bundle)
    monkeypatch.setattr(main, 'source_snapshots', lambda *args: ({'ifc': {'ifc_name': 'Changed'}, 'itemit': {'name': 'Changed'}}, {'ifc': True, 'itemit': True}))
    monkeypatch.setenv('FOBE_UNMAPPED_CHANGE_DB', str(tmp_path / 'absent.db'))
    result = main.refresh_check(True, lambda stage: None)
    assert len(calls) == 1 and calls[0][:2] == ('Lab', 'mapped')
    assert result['checked'] == result['requiring_review'] == result['modified'] == 1
    assert not (tmp_path / 'absent.db').exists()


def test_live_profile_export_preserves_verified_mapping_values():
    from excel_reports import workbook_bytes
    from openpyxl import load_workbook
    mapping={'model_key':'black','ifc_global_id':'g','itemit_item_id':'a','mapping_status':'CONFIRMED','is_mapped':True,'verification_status':'VERIFIED','verified_snapshots':{'ifc':{'ifc_name':'Verified IFC'},'itemit':{'name':'Verified asset'}}}
    assets=[{'id':'a','name':'Live asset','is_active':True,'additional_properties_status':'FAILED','additional_properties':{'tags':[{'id':'T1'}],'parent':{'name':'Cabinet'},'children':[]}}]
    reports=build_reports([mapping],[{'model_key':'black','ifc_global_id':'g','ifc_name':'Current IFC'}],assets)
    row=reports['complete'][1][0]
    assert row['itemit Asset Name']=='Verified asset' and row['Live ItemIT parent']=='Cabinet'
    assert row['Live ItemIT profile status']=='Stale' and row['Live ItemIT tags']=='T1'
    assert b'Live ItemIT parent' in csv_bytes(*reports['complete'])
    workbook=load_workbook(io.BytesIO(workbook_bytes('complete', reports, ifc_records=[{'model_key':'black','ifc_global_id':'g','ifc_name':'Current IFC'}], assets=assets)))
    sheet=workbook['ItemIT Inventory']
    item_headers = {cell.value: cell.column for cell in sheet[3]}
    assert 'Parent Asset' in item_headers and 'Cabinet' in sheet.cell(4, item_headers['Parent Asset']).value


def test_ifc_additional_report_fields_use_separate_verified_and_live_values():
    from excel_reports import workbook_bytes
    from openpyxl import load_workbook
    mapping={'model_key':'black','ifc_global_id':'g','itemit_item_id':'a','mapping_status':'CONFIRMED','is_mapped':True,'verification_status':'VERIFIED','verified_snapshots':{'ifc':{'ifc_name':'Old','ifc_display_properties':{'Load bearing':False,'Width':'0 mm'}},'itemit':{'name':'Asset'}}}
    latest={'model_key':'black','ifc_global_id':'g','ifc_name':'New','ifc_display_properties':{'Manufacturer':'Live maker','Width':123}}
    reports=build_reports([mapping],[latest],[{'id':'a','is_active':True}]); row=reports['complete'][1][0]
    assert row['Verified IFC Load bearing'] is False and row['Verified IFC Width']=='0 mm'
    assert row['Verified IFC Manufacturer'] is None and row['Live IFC Manufacturer']=='Live maker'
    assert row['Live IFC Width'] is None
    parsed=list(csv.DictReader(io.StringIO(csv_bytes(*reports['complete']).decode('utf-8-sig'))))
    assert parsed[0]['Verified IFC Load bearing']=='False' and parsed[0]['Live IFC Manufacturer']=='Live maker'
    sheet=load_workbook(io.BytesIO(workbook_bytes('complete',reports)))['Confirmed Mappings']
    # XLSX confirmed mappings deliberately contain one verified snapshot, while
    # the legacy CSV retains its existing detailed live/verified projection.
    assert 'Verified IFC Manufacturer' not in [c.value for c in sheet[4]]
    assert 'Additional IFC Properties' in [c.value for c in sheet[4]]
