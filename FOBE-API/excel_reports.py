"""Professional XLSX projection for the read-only Complete Asset Register."""
from datetime import datetime, timezone, timedelta
from io import BytesIO

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.table import Table, TableStyleInfo

from asset_reports import EXCLUDED_TYPES

MALAYSIA = timezone(timedelta(hours=8))
IFC_INVENTORY_COLUMNS = ['GlobalId', 'Element Name', 'Model', 'IFC Type', 'Description', 'Object Type', 'Tag', 'Storey', 'Type Name', 'Material', 'Additional IFC Properties']
ITEMIT_INVENTORY_COLUMNS = ['Asset Name', 'UUID', 'Serial Number', 'Description', 'Location', 'Collections', 'Asset Type', 'Archived Status', 'Tags', 'Parent Asset', 'Child Assets', 'Issues', 'Reminders', 'Profile Retrieval Status', 'Last Profile Retrieval']
CONFIRMED_GROUPS = [
    ('IFC Information', ['IFC GlobalId', 'IFC Element Name', 'IFC Model', 'IFC Type', 'IFC Description', 'Object Type', 'Tag', 'Storey', 'Type Name', 'Material', 'Additional IFC Properties'], 'DCE8F7'),
    ('ItemIT Information', ['ItemIT UUID', 'ItemIT Asset Name', 'Serial Number', 'Description', 'Location', 'Collections', 'Asset Type', 'Archived Status'], 'F9EBCE'),
    ('Mapping Information', ['Mapping ID', 'Mapping Display Name', 'Room', 'Mapping Method', 'Mapping Created At (UTC+8)', 'Last Verified At (UTC+8)'], 'D9EFE3'),
]
CHANGE_COLUMNS = ['Asset Name', 'Mapping Display Name', 'Room', 'Change Type', 'Source', 'Changed Property', 'Previous Value', 'Latest Value', 'Detected At (UTC+8)', 'Last Verified At (UTC+8)', 'Review Status', 'IFC GlobalId', 'ItemIT UUID', 'Mapping ID']
DATE_COLUMNS = {'Mapping Created At (UTC+8)', 'Last Verified At (UTC+8)', 'Detected At (UTC+8)', 'Last Profile Retrieval'}
TEXT_COLUMNS = {'GlobalId', 'IFC GlobalId', 'UUID', 'ItemIT UUID', 'Serial Number', 'Mapping ID'}


def human(value):
    if value is None:
        return ''
    if isinstance(value, dict):
        return '; '.join(f'{str(key).replace("_", " ")}: {human(item)}' for key, item in value.items())
    if isinstance(value, (list, tuple)):
        return ', '.join(human(item) for item in value)
    return str(value)


def as_date(value):
    if not value:
        return None
    try:
        if isinstance(value, datetime):
            return (value.astimezone(MALAYSIA) if value.tzinfo else value).replace(tzinfo=None)
        text = str(value)
        if len(text) == 19:
            return datetime.strptime(text, '%Y-%m-%d %H:%M:%S')
        parsed = datetime.fromisoformat(text.replace('Z', '+00:00'))
        return (parsed.astimezone(MALAYSIA) if parsed.tzinfo else parsed).replace(tzinfo=None)
    except (TypeError, ValueError):
        return None


def _props(record):
    return record.get('ifc_display_properties') if isinstance(record.get('ifc_display_properties'), dict) else {}


def _additional_props(record):
    excluded = {'object type', 'type name', 'storey', 'material', 'description', 'tag', 'globalid', 'global id', 'ifc type', 'model', 'element name'}
    return {key: value for key, value in _props(record).items() if str(key).strip().casefold() not in excluded}


def _profile_label(asset, profile):
    status = asset.get('additional_properties_status')
    if status == 'SUCCESS':
        return 'Retrieved'
    if status == 'FAILED':
        return 'Previous profile retained; retrieval failed' if profile else 'Retrieval failed'
    return 'Retrieval status unavailable' if profile else 'Not yet retrieved'


def ifc_inventory_row(record):
    props = _props(record)
    return {
        'GlobalId': record.get('ifc_global_id'), 'Element Name': record.get('ifc_name'), 'Model': record.get('model_key'),
        'IFC Type': record.get('ifc_type'), 'Description': record.get('ifc_description'), 'Object Type': record.get('ifc_object_type'),
        'Tag': record.get('ifc_tag'), 'Storey': record.get('ifc_storey'), 'Type Name': record.get('ifc_type_name'),
        'Material': record.get('ifc_material') or props.get('Material'), 'Additional IFC Properties': _additional_props(record),
    }


def itemit_inventory_row(asset):
    profile = asset.get('additional_properties') if isinstance(asset.get('additional_properties'), dict) else {}
    return {
        'Asset Name': asset.get('name'), 'UUID': asset.get('id'), 'Serial Number': asset.get('serial'),
        'Description': asset.get('description'), 'Location': asset.get('current_location'), 'Collections': asset.get('collections'),
        'Asset Type': asset.get('type'), 'Archived Status': asset.get('archived'), 'Tags': profile.get('tags'),
        'Parent Asset': profile.get('parent'), 'Child Assets': profile.get('children'), 'Issues': profile.get('issues'),
        'Reminders': profile.get('reminders'), 'Profile Retrieval Status': _profile_label(asset, profile),
        'Last Profile Retrieval': asset.get('additional_properties_retrieved_at'),
    }


def eligible_ifc_records(records):
    """The reportable IFC population, excluding generated building copies."""
    candidates, non_building_guids = [], set()
    for record in records or []:
        ifc_type = str(record.get('ifc_type') or '').upper().strip()
        if ifc_type.endswith('TYPE') or ifc_type in EXCLUDED_TYPES:
            continue
        candidates.append(record)
        if record.get('model_key') != 'building':
            non_building_guids.add(record.get('ifc_global_id'))
    return [record for record in candidates if not (record.get('model_key') == 'building' and record.get('ifc_global_id') in non_building_guids)]


def inventory_rows(ifc_records, assets):
    return ([ifc_inventory_row(record) for record in eligible_ifc_records(ifc_records)], [itemit_inventory_row(asset) for asset in assets or [] if asset.get('is_active')])


def _style_title(ws, title, width):
    ws.sheet_view.showGridLines = False
    ws.merge_cells(start_row=1, start_column=1, end_row=1, end_column=width)
    cell = ws.cell(1, 1, title)
    cell.font = Font(name='Calibri', size=15, bold=True, color='204463')
    cell.alignment = Alignment(vertical='center')
    ws.row_dimensions[1].height = 27


def _write_headers(ws, row, columns, groups=None):
    border = Border(bottom=Side(style='thin', color='DEE3EA'))
    if groups:
        start = 1
        for title, fields, color in groups:
            end = start + len(fields) - 1
            if end > start:
                ws.merge_cells(start_row=row, start_column=start, end_row=row, end_column=end)
            cell = ws.cell(row, start, title)
            cell.fill = PatternFill('solid', fgColor=color)
            cell.font = Font(name='Calibri', size=10, bold=True, color='24344A')
            cell.alignment = Alignment(horizontal='center', vertical='center')
            for index in range(start, end + 1):
                ws.cell(row, index).fill = PatternFill('solid', fgColor=color)
            start = end + 1
        row += 1
    for index, label in enumerate(columns, 1):
        cell = ws.cell(row, index, label)
        cell.font = Font(name='Calibri', size=10, bold=True, color='25344A')
        cell.fill = PatternFill('solid', fgColor='E8EEF5')
        cell.alignment = Alignment(horizontal='center', vertical='center', wrap_text=True)
        cell.border = border
        ws.column_dimensions[get_column_letter(index)].width = 18 if label in TEXT_COLUMNS else 42 if label in {'Description', 'IFC Description', 'Additional IFC Properties', 'Issues', 'Reminders', 'Previous Value', 'Latest Value'} else 28 if label in {'Tags', 'Parent Asset', 'Child Assets', 'Collections'} else 20
    ws.row_dimensions[row].height = 32
    return row


def _add_rows(ws, header_row, columns, rows):
    border = Border(bottom=Side(style='thin', color='DEE3EA'))
    font = Font(name='Calibri', size=10, color='24344A')
    alignment = Alignment(vertical='top', wrap_text=True)
    for row_number, row in enumerate(rows, header_row + 1):
        for index, column in enumerate(columns, 1):
            value, cell = row.get(column), ws.cell(row_number, index)
            if column in DATE_COLUMNS:
                cell.value = as_date(value); cell.number_format = 'yyyy-mm-dd hh:mm:ss'
            elif column in TEXT_COLUMNS:
                cell.value = '' if value is None else str(value); cell.data_type = 's'; cell.number_format = '@'
            elif isinstance(value, (bool, int, float)) or value is None:
                cell.value = value
            else:
                cell.value = human(value); cell.data_type = 's'
            cell.font = font; cell.alignment = alignment; cell.border = border
            cell.fill = PatternFill('solid', fgColor='FFFFFF' if row_number % 2 else 'F5F7FA')
        longest = max((len(human(row.get(column))) for column in columns if column in {'Description', 'IFC Description', 'Additional IFC Properties', 'Issues', 'Reminders', 'Previous Value', 'Latest Value'}), default=0)
        ws.row_dimensions[row_number].height = min(120, max(22, 15 * (1 + longest // 48)))
    return header_row + len(rows)


def add_source_sheet(wb, name, columns, rows, table_name):
    ws = wb.create_sheet(name)
    _style_title(ws, name, len(columns))
    header_row = _write_headers(ws, 3, columns)
    last_row = _add_rows(ws, header_row, columns, rows)
    table = Table(displayName=table_name, ref=f'A{header_row}:{get_column_letter(len(columns))}{max(header_row, last_row)}')
    table.tableStyleInfo = TableStyleInfo(name='TableStyleMedium2', showFirstColumn=False, showLastColumn=False, showRowStripes=True, showColumnStripes=False)
    ws.add_table(table); ws.freeze_panes = f'A{header_row + 1}'


def add_confirmed_sheet(wb, rows):
    columns = [column for _, fields, _ in CONFIRMED_GROUPS for column in fields]
    ws = wb.create_sheet('Confirmed Mappings')
    _style_title(ws, 'Confirmed Mappings', len(columns))
    header_row = _write_headers(ws, 3, columns, CONFIRMED_GROUPS)
    last_row = _add_rows(ws, header_row, columns, rows)
    table = Table(displayName='ConfirmedMappings', ref=f'A{header_row}:{get_column_letter(len(columns))}{max(header_row, last_row)}')
    table.tableStyleInfo = TableStyleInfo(name='TableStyleMedium2', showFirstColumn=False, showLastColumn=False, showRowStripes=True, showColumnStripes=False)
    ws.add_table(table); ws.freeze_panes = f'A{header_row + 1}'


def _confirmed_row(row):
    additional = {label.removeprefix('Verified IFC '): row.get(label) for label in row if label.startswith('Verified IFC ') and label not in {'Verified IFC Object type', 'Verified IFC Storey', 'Verified IFC Type name', 'Verified IFC Material'} and row.get(label) is not None}
    return {
        'IFC GlobalId': row.get('IFC GlobalId'), 'IFC Element Name': row.get('IFC Element Name'), 'IFC Model': row.get('IFC Model'),
        'IFC Type': row.get('IFC Element Type'), 'IFC Description': row.get('IFC Description'), 'Object Type': row.get('Verified IFC Object type'),
        'Tag': row.get('IFC Tag'), 'Storey': row.get('Verified IFC Storey'), 'Type Name': row.get('Verified IFC Type name'),
        'Material': row.get('Verified IFC Material'), 'Additional IFC Properties': additional,
        'ItemIT UUID': row.get('itemit UUID'), 'ItemIT Asset Name': row.get('itemit Asset Name'), 'Serial Number': row.get('itemit Serial Number'),
        'Description': row.get('itemit Description'), 'Location': row.get('itemit Location'), 'Collections': row.get('itemit Collection'),
        'Asset Type': row.get('itemit Asset Type'), 'Archived Status': None, 'Mapping ID': row.get('Mapping ID'),
        'Mapping Display Name': row.get('Mapping Display Name'), 'Room': row.get('Room'), 'Mapping Method': row.get('Mapping Method'),
        'Mapping Created At (UTC+8)': row.get('Mapping Created At (UTC+8)'), 'Last Verified At (UTC+8)': row.get('Last Verified At (UTC+8)'),
    }


def _change_row(row):
    return {'Asset Name': row.get('Asset Name'), 'Mapping Display Name': row.get('Mapping Display Name'), 'Room': row.get('Room'), 'Change Type': row.get('Change Type'), 'Source': row.get('Source'), 'Changed Property': row.get('Changed Property'), 'Previous Value': row.get('Previous Value'), 'Latest Value': row.get('Latest Value'), 'Detected At (UTC+8)': row.get('Detected At (UTC+8)'), 'Last Verified At (UTC+8)': row.get('Last Verified At (UTC+8)'), 'Review Status': row.get('Review Status'), 'IFC GlobalId': row.get('IFC GlobalId'), 'ItemIT UUID': row.get('itemit UUID'), 'Mapping ID': row.get('Mapping ID')}


def _summary_sheet(wb, **counts):
    ws = wb.active; ws.title = 'Summary'; ws.sheet_view.showGridLines = False
    ws.column_dimensions['A'].width = 48; ws.column_dimensions['B'].width = 26
    ws['A1'] = 'FOBE Complete Asset Register'; ws['A1'].font = Font(name='Calibri', size=18, bold=True, color='204463'); ws.row_dimensions[1].height = 32
    values = [('Exported at (Malaysia time, UTC+8)', datetime.now(MALAYSIA).replace(tzinfo=None)), ('Latest ItemIT synchronization (UTC+8)', as_date(counts['itemit_sync'])), ('IFC inventory published at (UTC+8)', as_date(counts['ifc_sync'])), ('Eligible IFC elements', counts['total_ifc']), ('Active ItemIT assets', counts['total_item']), ('Active mapping relationships', counts['active_relationships']), ('Confirmed mapping relationships', counts['confirmed_relationships']), ('Relationships awaiting review or resolution', counts['active_relationships'] - counts['confirmed_relationships']), ('Unique IFC elements with an active mapping', counts['mapped_ifc']), ('Unique ItemIT assets with an active mapping', counts['mapped_items']), ('Unmapped IFC elements', counts['unmapped_ifc']), ('Unmapped ItemIT assets', counts['unmapped_items']), ('Confirmed IFC mapping completion', counts['confirmed_relationships'] / counts['total_ifc'] if counts['total_ifc'] else None), ('Active IFC mapping coverage', counts['mapped_ifc'] / counts['total_ifc'] if counts['total_ifc'] else None), ('Active ItemIT mapping coverage', counts['mapped_items'] / counts['total_item'] if counts['total_item'] else None)]
    for index, (label, value) in enumerate(values, 3):
        ws.cell(index, 1, label).font = Font(name='Calibri', bold=True, color='24344A')
        cell = ws.cell(index, 2, value if value is not None else 'Not available'); cell.font = Font(name='Calibri', color='24344A'); cell.fill = PatternFill('solid', fgColor='F3F7FB')
        if isinstance(value, datetime): cell.number_format = 'yyyy-mm-dd hh:mm:ss'
        elif ('coverage' in label.casefold() or 'completion' in label.casefold()) and value is not None: cell.number_format = '0.0%'


def workbook_bytes(report, reports, *, ifc_sync=None, itemit_sync=None, active_item_ids=None, ifc_records=None, assets=None):
    """Create the same seven reader-facing sheets for every XLSX report request."""
    all_rows = reports['complete'][1]
    mapping_rows = [row for row in all_rows if row.get('Record Type') == 'Confirmed mapping']
    confirmed_rows = [_confirmed_row(row) for row in reports['confirmed'][1]]
    changes = [_change_row(row) for row in reports['changes'][1]]
    ifc_records, assets = ifc_records or [], assets or []
    ifc_rows, item_rows = inventory_rows(ifc_records, assets)
    active_ifc = {(row.get('IFC Model'), row.get('IFC GlobalId')) for row in mapping_rows}
    active_items = {row.get('itemit UUID') for row in mapping_rows}
    eligible = eligible_ifc_records(ifc_records)
    unmapped_ifc = [ifc_inventory_row(record) for record in eligible if (record.get('model_key'), record.get('ifc_global_id')) not in active_ifc]
    active_assets = [asset for asset in assets if asset.get('is_active')]
    unmapped_itemit = [itemit_inventory_row(asset) for asset in active_assets if asset.get('id') not in active_items]
    if not ifc_records:
        unmapped_ifc = [{'GlobalId': row.get('IFC GlobalId'), 'Element Name': row.get('IFC Element Name'), 'Model': row.get('IFC Model'), 'IFC Type': row.get('IFC Element Type'), 'Description': row.get('IFC Description'), 'Tag': row.get('IFC Tag')} for row in all_rows if row.get('Record Type') == 'Unmapped IFC element']
    if not assets:
        unmapped_itemit = [{'Asset Name': row.get('itemit Asset Name'), 'UUID': row.get('itemit UUID'), 'Serial Number': row.get('itemit Serial Number'), 'Description': row.get('itemit Description'), 'Location': row.get('itemit Location'), 'Collections': row.get('itemit Collection'), 'Asset Type': row.get('itemit Asset Type')} for row in all_rows if row.get('Record Type') == 'Unmapped itemit asset']
    eligible_identities = {(record.get('model_key'), record.get('ifc_global_id')) for record in eligible}
    active_ids = {asset.get('id') for asset in active_assets}
    mapped_ifc = len(active_ifc & eligible_identities) if ifc_records else len(active_ifc)
    mapped_items = len(active_items & active_ids) if assets else len(active_items)
    wb = Workbook()
    _summary_sheet(wb, ifc_sync=ifc_sync, itemit_sync=itemit_sync, total_ifc=len(ifc_rows), total_item=len(item_rows), active_relationships=len(mapping_rows), confirmed_relationships=len(confirmed_rows), mapped_ifc=mapped_ifc, mapped_items=mapped_items, unmapped_ifc=len(unmapped_ifc), unmapped_items=len(unmapped_itemit))
    add_source_sheet(wb, 'IFC Inventory', IFC_INVENTORY_COLUMNS, ifc_rows, 'IfcInventory')
    add_source_sheet(wb, 'ItemIT Inventory', ITEMIT_INVENTORY_COLUMNS, item_rows, 'ItemitInventory')
    add_confirmed_sheet(wb, confirmed_rows)
    add_source_sheet(wb, 'Unmapped IFC', IFC_INVENTORY_COLUMNS, unmapped_ifc, 'UnmappedIfc')
    add_source_sheet(wb, 'Unmapped ItemIT', ITEMIT_INVENTORY_COLUMNS, unmapped_itemit, 'UnmappedItemit')
    add_source_sheet(wb, 'Change Review', CHANGE_COLUMNS, changes, 'ChangeReview')
    output = BytesIO(); wb.save(output)
    return output.getvalue()
