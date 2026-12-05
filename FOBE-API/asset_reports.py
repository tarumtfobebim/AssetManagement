"""Read-only reports: verified values for mappings and current values for unmapped assets."""
import csv
import io
import json
import re
import sys
from pathlib import Path
from datetime import datetime, timezone, timedelta

from firestore_mapping_store import is_active_mapping, mapping_document_id
from display_name import resolved_display_name
from mapping_categories import requires_review
root = str(Path(__file__).resolve().parents[1])
if root not in sys.path: sys.path.insert(0, root)
from storage.change_properties import meaningful_mapped_changes

REGISTER_COLUMNS = ['No.', 'Record Type', 'Mapping Display Name', 'Mapping Status', 'Review Status', 'Room', 'IFC Element Name', 'IFC Element Type', 'IFC Model', 'IFC Description', 'IFC Tag', 'itemit Asset Name', 'itemit Serial Number', 'itemit Location', 'itemit Description', 'itemit Collection', 'itemit Asset Type', 'Mapping Method', 'Mapping Created At (UTC+8)', 'Last Verified At (UTC+8)', 'Last Checked At (UTC+8)', 'Detected Changes', 'IFC Source Availability', 'itemit Source Availability', 'IFC GlobalId', 'itemit UUID', 'Mapping ID']
LIVE_COLUMNS = ['Live ItemIT tags', 'Live ItemIT parent', 'Live ItemIT children', 'Live ItemIT profile status']
IFC_ADDITIONAL = ['Object type', 'Type name', 'Storey', 'IFC classification', 'Reference', 'Manufacturer', 'Material', 'Model number', 'Serial number', 'Width', 'Height', 'Length', 'Depth', 'Is external', 'Load bearing', 'Fire rating']
IFC_DETAIL_COLUMNS = [f'{prefix} IFC {field}' for prefix in ('Verified', 'Live') for field in IFC_ADDITIONAL]
REGISTER_COLUMNS += LIVE_COLUMNS + IFC_DETAIL_COLUMNS
CHANGE_COLUMNS = ['No.', 'Asset Name', 'Mapping Display Name', 'Mapping Status', 'Review Status', 'Room', 'Change Type', 'Source', 'Changed Property', 'Previous Value', 'Latest Value', 'Detected At (UTC+8)', 'Last Verified At (UTC+8)', 'IFC GlobalId', 'itemit UUID', 'Mapping ID']
STATUS = {'VERIFIED': 'Verified', 'PENDING_VERIFICATION': 'Pending verification', 'BASELINE_REQUIRED': 'Initial verification required', 'UNABLE_TO_VERIFY': 'Source unavailable', 'IFC_DELETED': 'Source deleted', 'ITEMIT_DELETED': 'Source deleted', 'BOTH_DELETED': 'Source deleted'}
EXCLUDED_TYPES = {'IFCPROJECT', 'IFCSITE', 'IFCBUILDING', 'IFCBUILDINGSTOREY', 'IFCSPACE', 'IFCGROUP', 'IFCGRID', 'IFCMATERIAL', 'IFCSURFACESTYLE', 'IFCOPENINGELEMENT', 'IFCDISTRIBUTIONPORT'}

def timestamp(value):
    if not value: return ''
    try:
        dt = value if isinstance(value, datetime) else datetime.fromisoformat(str(value).replace('Z', '+00:00'))
        if dt.tzinfo is None: dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone(timedelta(hours=8))).strftime('%Y-%m-%d %H:%M:%S')
    except (TypeError, ValueError): return ''

def safe(value):
    if value is None: return ''
    if isinstance(value, (dict, list)): value = json.dumps(value, ensure_ascii=False, sort_keys=True)
    value = str(value)
    if value.lstrip(' \t\r\n').startswith(('=', '+', '-', '@')) or value.startswith(('\t', '\r', '\n')): value = "'" + value
    return value

def property_name(value):
    return {'serial': 'Serial number', 'name': 'Asset name', 'ifc_name': 'Element name', 'ifc_type': 'IFC type', 'ifc_description': 'Description', 'ifc_object_type': 'Object type', 'ifc_tag': 'Tag', 'ifc_classification': 'Classification', 'description': 'Description', 'type': 'Asset type', 'current_location': 'Location', 'collections': 'Collections', 'archived': 'Archived status'}.get(value, str(value or '').replace('_', ' ').capitalize())

def review(mapping):
    if mapping.get('unavailable_sources'): return 'Source unavailable'
    snapshots = mapping.get('verified_snapshots') or {}
    if any(not isinstance(snapshots.get(source), dict) for source in ('ifc', 'itemit')) and mapping.get('verification_status') == 'VERIFIED': return 'Initial verification required'
    return STATUS.get(mapping.get('review_status') or mapping.get('verification_status'), 'Initial verification required')

def csv_bytes(columns, rows):
    output = io.StringIO(newline=''); writer = csv.writer(output, lineterminator='\r\n'); writer.writerow(columns)
    for number, row in enumerate(rows, 1): writer.writerow([number, *(safe(row.get(key)) for key in columns[1:])])
    return ('\ufeff' + output.getvalue()).encode('utf-8')

def build_reports(mappings, ifc_records, assets, unmapped=None):
    mappings = [{**m, 'detected_changes': meaningful_mapped_changes(m.get('detected_changes'))} for m in mappings if is_active_mapping(m)]
    ifc = {(x['model_key'], x['ifc_global_id']): x for x in ifc_records}; items = {x['id']: x for x in assets}
    mapped_ifc = {(m['model_key'], m['ifc_global_id']) for m in mappings}; mapped_items = {m['itemit_item_id'] for m in mappings}
    # One ItemIT asset may intentionally be related to several IFC elements in
    # a batch mapping. An IFC element, however, must not have two active
    # relationships: that would make its mapping state ambiguous.
    if len(mapped_ifc) != len(mappings): raise ValueError('Duplicate active IFC mapping identities')
    register, confirmed, changes = [], [], []
    def record(mapping=None, element=None, asset=None):
        mapping, element, asset = mapping or {}, element or {}, asset or {}
        model = mapping.get('model_key') or element.get('model_key'); guid = mapping.get('ifc_global_id') or element.get('ifc_global_id'); item_id = mapping.get('itemit_item_id') or asset.get('id')
        active = bool(mapping)
        current_element, current_asset = element, asset
        if active:
            snapshots = mapping.get('verified_snapshots') or {}
            element = snapshots.get('ifc') if isinstance(snapshots.get('ifc'), dict) else {}
            asset = snapshots.get('itemit') if isinstance(snapshots.get('itemit'), dict) else {}
        name = resolved_display_name(mapping, element.get('ifc_name'), asset.get('name')) if active else ''
        status = review(mapping) if active else 'Not applicable'
        if active and status != 'Source deleted' and (not current_element or not current_asset): status = 'Source unavailable'
        result = {'Record Type': 'Confirmed mapping' if active else ('Unmapped IFC element' if guid else 'Unmapped itemit asset'), 'Mapping Display Name': name, 'Mapping Status': 'Confirmed' if active else 'Not mapped', 'Review Status': status, 'Room': model or '', 'IFC Element Name': element.get('ifc_name'), 'IFC Element Type': element.get('ifc_type'), 'IFC Model': model or '', 'IFC Description': element.get('ifc_description'), 'IFC Tag': element.get('ifc_tag'), 'itemit Asset Name': asset.get('name'), 'itemit Serial Number': asset.get('serial'), 'itemit Location': asset.get('current_location'), 'itemit Description': asset.get('description'), 'itemit Collection': ', '.join(asset.get('collections') or []), 'itemit Asset Type': asset.get('type'), 'Mapping Method': mapping.get('mapping_method'), 'Mapping Created At (UTC+8)': timestamp(mapping.get('created_at')), 'Last Verified At (UTC+8)': timestamp(mapping.get('last_verified_at')), 'Last Checked At (UTC+8)': timestamp(mapping.get('last_checked_at')), 'Detected Changes': ', '.join(property_name(c.get('field')) for c in mapping.get('detected_changes', []) if c.get('type') == 'MODIFIED'), 'IFC Source Availability': ('Unavailable' if 'ifc' in mapping.get('unavailable_sources', []) else ('Available' if current_element else ('Missing' if active else ''))), 'itemit Source Availability': ('Unavailable' if 'itemit' in mapping.get('unavailable_sources', []) else ('Available' if current_asset else ('Missing' if active else ''))), 'IFC GlobalId': guid, 'itemit UUID': item_id, 'Mapping ID': mapping.get('mapping_id') or (mapping_document_id(model, guid) if active else '')}
        def ifc_extra(source, prefix):
            if not isinstance(source, dict): return
            props = source.get('ifc_display_properties') if isinstance(source.get('ifc_display_properties'), dict) else {}
            direct = {'Object type':'ifc_object_type', 'Type name':'ifc_type_name', 'Storey':'ifc_storey', 'IFC classification':'ifc_source_classification'}
            for field in IFC_ADDITIONAL:
                value = source.get(direct[field]) if field in direct else props.get(field)
                if field in ('Width', 'Height', 'Length', 'Depth') and not (isinstance(value, str) and re.match(r'^\s*[+-]?(?:\d+(?:\.\d*)?|\.\d+)\s*[^\d\s]', value)):
                    value = None
                result[f'{prefix} IFC {field}'] = value
        if active: ifc_extra(element, 'Verified')
        ifc_extra(current_element, 'Live')
        profile = (current_asset or {}).get('additional_properties')
        if profile is not None:
            def names(value):
                if value is None: return 'Not provided'
                return ', '.join(str(item.get('name') or item.get('id') or '') for item in value if isinstance(item, dict)) if value else 'None'
            parent = profile.get('parent')
            result.update({'Live ItemIT tags': names(profile.get('tags')), 'Live ItemIT parent': (parent.get('name') or parent.get('id') or 'Not available') if isinstance(parent, dict) else 'Not provided', 'Live ItemIT children': names(profile.get('children')), 'Live ItemIT profile status': 'Stale' if (current_asset or {}).get('additional_properties_status') == 'FAILED' else 'Live, not verified' if (current_asset or {}).get('additional_properties_status') == 'SUCCESS' else 'Retrieval status unavailable'})
        elif current_asset:
            result['Live ItemIT profile status'] = 'Retrieval failed' if current_asset.get('additional_properties_status') == 'FAILED' else 'Not yet retrieved'
        return result
    for mapping in mappings:
        row = record(mapping, ifc.get((mapping['model_key'], mapping['ifc_global_id'])), items.get(mapping['itemit_item_id'])); register.append(row)
        needs_review = requires_review(mapping) or row['Review Status'] == 'Source unavailable'
        if needs_review:
            row['Mapping Status'] = 'Change Review'
        else:
            confirmed.append(row)
        for change in mapping.get('detected_changes', []):
            if change.get('type') != 'MODIFIED': continue
            changes.append({'Asset Name': row['itemit Asset Name'] or row['IFC Element Name'], 'Mapping Display Name': row['Mapping Display Name'], 'Mapping Status': row['Mapping Status'], 'Review Status': row['Review Status'], 'Room': row['Room'], 'Change Type': 'Modified property', 'Source': 'IFC' if change.get('source') == 'ifc' else 'itemit', 'Changed Property': property_name(change.get('field')), 'Previous Value': change.get('previous'), 'Latest Value': change.get('latest'), 'Detected At (UTC+8)': timestamp(mapping.get('detected_at')), 'Last Verified At (UTC+8)': row['Last Verified At (UTC+8)'], 'IFC GlobalId': row['IFC GlobalId'], 'itemit UUID': row['itemit UUID'], 'Mapping ID': row['Mapping ID']})
        for change in mapping.get('detected_changes', []):
            if change.get('type') not in ('DELETED', 'RESTORED'): continue
            changes.append({'Asset Name': row['itemit Asset Name'] or row['IFC Element Name'], 'Mapping Display Name': row['Mapping Display Name'], 'Mapping Status': row['Mapping Status'], 'Review Status': row['Review Status'], 'Room': row['Room'], 'Change Type': 'Source deleted' if change['type'] == 'DELETED' else 'Source restored', 'Source': 'IFC' if change.get('source') == 'ifc' else 'itemit', 'Detected At (UTC+8)': timestamp(mapping.get('detected_at')), 'Last Verified At (UTC+8)': row['Last Verified At (UTC+8)'], 'IFC GlobalId': row['IFC GlobalId'], 'itemit UUID': row['itemit UUID'], 'Mapping ID': row['Mapping ID']})
        for source in mapping.get('unavailable_sources', []):
            changes.append({'Asset Name': row['itemit Asset Name'] or row['IFC Element Name'], 'Mapping Display Name': row['Mapping Display Name'], 'Mapping Status': row['Mapping Status'], 'Review Status': 'Source unavailable', 'Room': row['Room'], 'Change Type': 'Source unavailable', 'Source': 'IFC' if source == 'ifc' else 'itemit', 'Detected At (UTC+8)': timestamp(mapping.get('detected_at')), 'Last Verified At (UTC+8)': row['Last Verified At (UTC+8)'], 'IFC GlobalId': row['IFC GlobalId'], 'itemit UUID': row['itemit UUID'], 'Mapping ID': row['Mapping ID']})
        if mapping.get('room_issue') or mapping.get('eligibility_issue') or (needs_review and not any(change.get('Mapping ID') == row['Mapping ID'] for change in changes)):
            issue = ('Room mismatch' if mapping.get('room_issue') == 'mismatch' else 'Location unavailable' if mapping.get('room_issue') else 'Eligibility issue' if mapping.get('eligibility_issue') else row['Review Status'])
            changes.append({'Asset Name': row['itemit Asset Name'] or row['IFC Element Name'], 'Mapping Display Name': row['Mapping Display Name'], 'Mapping Status': 'Change Review', 'Review Status': issue, 'Room': row['Room'], 'Change Type': issue, 'Detected At (UTC+8)': timestamp(mapping.get('detected_at')), 'Last Verified At (UTC+8)': row['Last Verified At (UTC+8)'], 'IFC GlobalId': row['IFC GlobalId'], 'itemit UUID': row['itemit UUID'], 'Mapping ID': row['Mapping ID']})
    by_guid = {}
    for model, guid in ifc:
        if model != 'building': by_guid.setdefault(guid, []).append(model)
    for identity, element in ifc.items():
        model, guid = identity
        if identity in mapped_ifc or (model == 'building' and len(by_guid.get(guid, [])) == 1): continue
        ifc_type = str(element.get('ifc_type') or '').upper().strip()
        if ifc_type.endswith('TYPE') or ifc_type in EXCLUDED_TYPES: continue
        register.append(record(element=element))
    for item_id, asset in items.items():
        if item_id not in mapped_items and asset.get('is_active'): register.append(record(asset=asset))
    return {'complete': (REGISTER_COLUMNS, register), 'confirmed': (REGISTER_COLUMNS, confirmed), 'changes': (CHANGE_COLUMNS, changes)}
