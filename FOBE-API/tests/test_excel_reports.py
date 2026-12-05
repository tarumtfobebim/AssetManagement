import io
import sys
from pathlib import Path

from openpyxl import load_workbook

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from asset_reports import build_reports, csv_bytes
from excel_reports import workbook_bytes


def mapping(element, asset, **extra):
    return {'model_key': element['model_key'], 'ifc_global_id': element['ifc_global_id'], 'itemit_item_id': asset['id'], 'mapping_status': 'CONFIRMED', 'is_mapped': True, 'verification_status': 'VERIFIED', 'verified_snapshots': {'ifc': element, 'itemit': asset}, **extra}


def export(mappings, elements, assets):
    reports = build_reports(mappings, elements, assets)
    return load_workbook(io.BytesIO(workbook_bytes('complete', reports, ifc_sync='2026-01-01T00:00:00Z', itemit_sync='2026-01-02T00:00:00Z', ifc_records=elements, assets=assets)))


def values(ws, row):
    return [cell.value for cell in ws[row]]


def test_seven_sheets_and_independent_source_inventories():
    elements = [
        {'model_key': 'black', 'ifc_global_id': 'mapped', 'ifc_name': 'Mapped', 'ifc_type': 'IFCFURNITURE', 'ifc_display_properties': {'Material': 'Steel', 'Load bearing': False, 'Width': 0}},
        {'model_key': 'white', 'ifc_global_id': 'free', 'ifc_name': 'Free', 'ifc_type': 'IFCFURNITURE'},
        {'model_key': 'black', 'ifc_global_id': 'type', 'ifc_type': 'IFCFURNITURETYPE'},
    ]
    assets = [
        {'id': 'mapped-item', 'name': 'Mapped', 'is_active': True},
        {'id': 'free-item', 'name': 'Free', 'serial': '0007', 'is_active': True, 'additional_properties_status': 'SUCCESS', 'additional_properties': {'tags': [{'id': 'tag'}], 'parent': {'name': 'Cabinet'}, 'children': [], 'issues': [], 'reminders': []}},
        {'id': 'archived', 'name': 'Archived', 'is_active': False},
    ]
    wb = export([mapping(elements[0], assets[0])], elements, assets)
    assert wb.sheetnames == ['Summary', 'IFC Inventory', 'ItemIT Inventory', 'Confirmed Mappings', 'Unmapped IFC', 'Unmapped ItemIT', 'Change Review']
    assert values(wb['IFC Inventory'], 3) == ['GlobalId', 'Element Name', 'Model', 'IFC Type', 'Description', 'Object Type', 'Tag', 'Storey', 'Type Name', 'Material', 'Additional IFC Properties']
    assert values(wb['ItemIT Inventory'], 3) == ['Asset Name', 'UUID', 'Serial Number', 'Description', 'Location', 'Collections', 'Asset Type', 'Archived Status', 'Tags', 'Parent Asset', 'Child Assets', 'Issues', 'Reminders', 'Profile Retrieval Status', 'Last Profile Retrieval']
    assert 'Mapping ID' not in values(wb['IFC Inventory'], 3) and 'IFC GlobalId' not in values(wb['ItemIT Inventory'], 3)
    assert wb['IFC Inventory'].max_row == 5 and wb['ItemIT Inventory'].max_row == 5
    assert 'Load bearing: False' in wb['IFC Inventory']['K4'].value and 'Width: 0' in wb['IFC Inventory']['K4'].value
    assert wb['ItemIT Inventory']['N5'].value == 'Retrieved'


def test_confirmed_uses_verified_values_and_batch_assets_remain_traceable():
    live = [
        {'model_key': 'black', 'ifc_global_id': 'one', 'ifc_name': 'Live one', 'ifc_type': 'IFCFURNITURE'},
        {'model_key': 'black', 'ifc_global_id': 'two', 'ifc_name': 'Live two', 'ifc_type': 'IFCFURNITURE'},
    ]
    asset = {'id': 'shared', 'name': 'Live asset', 'serial': 'LIVE', 'is_active': True}
    verified_asset = {**asset, 'name': 'Verified asset', 'serial': 'VERIFIED'}
    mappings = [mapping({**live[0], 'ifc_name': 'Verified one'}, verified_asset, mapping_id='one'), mapping({**live[1], 'ifc_name': 'Verified two'}, verified_asset, mapping_id='two')]
    wb = export(mappings, live, [asset]); ws = wb['Confirmed Mappings']
    columns = {cell.value: cell.column for cell in ws[4]}
    assert ws.max_row == 6 and ws['A3'].value == 'IFC Information'
    assert ws.cell(5, columns['IFC Element Name']).value == 'Verified one'
    assert ws.cell(5, columns['ItemIT Asset Name']).value == 'Verified asset'
    assert [ws.cell(row, columns['ItemIT UUID']).value for row in (5, 6)] == ['shared', 'shared']
    summary = {wb['Summary'].cell(row, 1).value: wb['Summary'].cell(row, 2).value for row in range(3, 20)}
    assert summary['Active mapping relationships'] == 2 and summary['Unique ItemIT assets with an active mapping'] == 1


def test_unmapped_excludes_pending_mappings_and_scopes_reconcile():
    elements = [{'model_key': 'model', 'ifc_global_id': item, 'ifc_type': 'IFCFURNITURE'} for item in ('confirmed', 'pending', 'free')] + [{'model_key': 'building', 'ifc_global_id': 'free', 'ifc_type': 'IFCFURNITURE'}]
    assets = [{'id': item, 'is_active': True} for item in ('confirmed', 'pending', 'free')]
    pending = mapping(elements[1], assets[1], verification_status='PENDING_VERIFICATION', detected_changes=[{'type': 'MODIFIED', 'source': 'ifc', 'field': 'ifc_name', 'previous': 'Old', 'latest': 'New'}])
    wb = export([mapping(elements[0], assets[0]), pending], elements, assets)
    assert wb['Unmapped IFC'].max_row == 4 and wb['Unmapped IFC']['A4'].value == 'free'
    assert wb['Unmapped ItemIT'].max_row == 4 and wb['Unmapped ItemIT']['B4'].value == 'free'
    assert wb['Change Review'].max_row == 4
    summary = {wb['Summary'].cell(row, 1).value: wb['Summary'].cell(row, 2).value for row in range(3, 20)}
    assert summary['Eligible IFC elements'] == summary['Unique IFC elements with an active mapping'] + summary['Unmapped IFC elements'] == 3
    assert summary['Active ItemIT assets'] == summary['Unique ItemIT assets with an active mapping'] + summary['Unmapped ItemIT assets'] == 3


def test_csv_projection_remains_compatible():
    element = {'model_key': 'black', 'ifc_global_id': 'guid', 'ifc_name': 'Desk', 'ifc_type': 'IFCFURNITURE'}
    asset = {'id': 'item', 'name': 'Desk', 'current_location': 'Black Box, D108C', 'is_active': True}
    assert 'Live ItemIT profile status' in csv_bytes(*build_reports([mapping(element, asset)], [element], [asset])['complete']).decode('utf-8-sig')
