import io
from openpyxl import load_workbook
from asset_reports import build_reports, csv_bytes
from excel_reports import workbook_bytes
from mapping_categories import requires_review


def test_review_categories_and_mapping_counts():
    def mapping(guid, asset, status, **extra):
        return {'model_key': 'Lab', 'ifc_global_id': guid, 'itemit_item_id': asset, 'mapping_status': 'CONFIRMED', 'is_mapped': True, 'verification_status': status, 'verified_snapshots': {'ifc': {'ifc_name': guid}, 'itemit': {'name': asset}}, **extra}
    pending = mapping('b', 'y', 'PENDING_VERIFICATION', detected_changes=[{'source':'ifc','type':'MODIFIED','field':'ifc_name','previous':'A','latest':'B'}, {'source':'itemit','type':'MODIFIED','field':'serial','previous':'1','latest':'2'}])
    mappings = [mapping('a','x','VERIFIED'), pending]
    ifc = [{'model_key':'Lab','ifc_global_id':i,'ifc_type':'IFCFURNISHINGELEMENT'} for i in ('a','b','free')]
    assets = [{'id':i,'is_active':True} for i in ('x','y','free-item')]
    reports = build_reports(mappings, ifc, assets)
    assert len(reports['confirmed'][1]) == 1
    assert len(reports['changes'][1]) == 2
    rows = reports['complete'][1]
    assert len(rows) == 4 and rows[1]['Mapping Status'] == 'Change Review'
    assert not any(r['Record Type'] == 'Unmapped IFC element' and r['IFC GlobalId'] == 'b' for r in rows)
    assert not any(r['Record Type'] == 'Unmapped itemit asset' and r['itemit UUID'] == 'y' for r in rows)
    assert 'Change Review' in csv_bytes(*reports['complete']).decode('utf-8-sig')
    wb = load_workbook(io.BytesIO(workbook_bytes('complete', reports, active_item_ids={'x','y','free-item'})))
    summary = {wb['Summary'].cell(r,1).value: wb['Summary'].cell(r,2).value for r in range(3,wb['Summary'].max_row+1)}
    assert summary['Active mapping relationships'] == 2
    assert summary['Confirmed mapping relationships'] == summary['Relationships awaiting review or resolution'] == 1
    assert wb['Confirmed Mappings'].max_row == 5 and wb['Change Review'].max_row == 5
    assert wb['Unmapped IFC'].max_row == wb['Unmapped ItemIT'].max_row == 4
    assert requires_review({'verification_status':'VERIFIED','room_issue':'unknown'})
    assert requires_review({'verification_status':'VERIFIED','unavailable_sources':['ifc']})
    assert requires_review({'verification_status':'BASELINE_REQUIRED'})
    assert requires_review({'verification_status':'VERIFIED'})
    assert not requires_review({'verification_status':'VERIFIED', 'verified_snapshots': {'ifc': {}, 'itemit': {}}})
