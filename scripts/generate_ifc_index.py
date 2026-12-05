"""Read display-only IFC properties during publishing; never modify a model."""
import json
import sys
import hashlib
import os
import re
import unicodedata
import tempfile
import shutil
import uuid
from datetime import datetime, timezone
from pathlib import Path

import ifcopenshell
import ifcopenshell.util.element as element_util
import ifcopenshell.util.unit as unit_util
import ifcopenshell.util.classification as classification_util


def extract(path):
    model = ifcopenshell.open(path)
    # These names describe actual source properties, not inferred room names.
    allowed = {'manufacturer': 'Manufacturer', 'brand': 'Brand', 'modelnumber': 'Model number',
               'modelreference': 'Model number', 'serialnumber': 'Serial number',
               'reference': 'Reference', 'firerating': 'Fire rating',
               'loadbearing': 'Load bearing', 'isexternal': 'Is external'}
    length_unit = unit_util.get_project_unit(model, 'LENGTHUNIT') if model.by_type('IfcProject') else None
    length_symbol = unit_util.get_unit_symbol(length_unit) if length_unit else None
    result = {}
    for item in model.by_type('IfcRoot'):
        if item.is_a('IfcRelationship') or not item.GlobalId:
            continue
        details = {'name': item.Name, 'ifcType': item.is_a().upper(),
                   'description': item.Description,
                   'objectType': getattr(item, 'ObjectType', None),
                   'tag': getattr(item, 'Tag', None)}
        # Type definitions and spatial entities retain their real attributes,
        # but element relationships and property sets apply to products only.
        if not item.is_a('IfcElement'):
            result[item.GlobalId] = details
            continue
        typ = element_util.get_type(item)
        container = element_util.get_container(item, ifc_class='IfcBuildingStorey')
        if typ and typ.Name:
            details['typeName'] = typ.Name
        if container and container.is_a('IfcBuildingStorey') and container.Name:
            details['storey'] = container.Name
        classifications = sorted({str(value) for ref in classification_util.get_references(item)
                                  for value in (getattr(ref, 'ItemReference', None) or getattr(ref, 'Identification', None) or getattr(ref, 'Name', None),) if value})
        if classifications:
            details['ifcClassification'] = ', '.join(classifications)
        props = {}
        # get_psets uses IFC type relationships and applies instance overrides.
        for group in element_util.get_psets(item, should_inherit=True).values():
            for name, value in group.items():
                canonical = allowed.get(name.replace(' ', '').lower())
                if canonical and canonical not in props and isinstance(value, (str, int, float, bool)) and value != '':
                    props[canonical] = value
        materials = sorted({m.Name for m in element_util.get_materials(item) if m.Name})
        if materials:
            props['Material'] = ', '.join(materials)
        if length_symbol and '?' not in length_symbol:
            for attribute, label in (('OverallWidth', 'Width'), ('OverallHeight', 'Height')):
                value = getattr(item, attribute, None)
                if value is not None:
                    props[label] = f'{value:g} {length_symbol}'
        # Quantities are emitted only if their IFC unit is known; never infer
        # dimensions from geometry or display an unlabelled numeric measure.
        for rel in getattr(item, 'IsDefinedBy', ()) or ():
            if not rel.is_a('IfcRelDefinesByProperties'):
                continue
            qset = rel.RelatingPropertyDefinition
            if not qset.is_a('IfcElementQuantity'):
                continue
            for quantity in qset.Quantities or ():
                label = {'width': 'Width', 'height': 'Height', 'length': 'Length', 'depth': 'Depth'}.get((quantity.Name or '').lower())
                if not label or not quantity.is_a('IfcQuantityLength') or label in props:
                    continue
                unit = quantity.Unit or length_unit
                symbol = unit_util.get_unit_symbol(unit) if unit else None
                if symbol and '?' not in symbol:
                    props[label] = f'{quantity.LengthValue:g} {symbol}'
        if props:
            details['properties'] = props
        result[item.GlobalId] = details
    return result


ROOT = Path(__file__).resolve().parents[1]
GUID = re.compile(r'^[0-3][0-9A-Za-z_$]{21}$')
EXCLUDED = re.compile(r'^(IFCREL|IFCPROPERTY|IFCMATERIAL|IFCPROFILE|IFCSTYLE|IFCSHAPE|IFCGEOMETRIC|IFCCOLOUR|IFCCARTESIAN|IFCDIRECTION|IFCAXIS|IFCLOCALPLACEMENT|IFCMAPCONVERSION|IFCUNIT|IFCMEASURE|IFCOWNERHISTORY|IFCPERSON|IFCORGANIZATION|IFCAPPLICATION|IFCADDRESS|IFCCOST|IFCSCHEDULE|IFCTIME|IFCWORK|IFCPROJECT|IFCLIBRARY|IFCDOCUMENT|IFCCLASSIFICATION)')
BUILDING_TYPES = re.compile(r'^IFC(BEAM|BUILDING|BUILDINGSTOREY|COLUMN|COVERING|CURTAINWALL|DOOR|FOOTING|GRID|MEMBER|OPENINGELEMENT|PLATE|RAILING|RAMP|ROOF|SITE|SLAB|STAIR|WALL|WALLSTANDARDCASE|WINDOW)$')
ASSET_TYPES = re.compile(r'^IFC(AIRTERMINAL|AUDIOVISUALAPPLIANCE|BOILER|CHILLER|CONTROLLER|DISTRIBUTIONBOARD|ELECTRICAPPLIANCE|ELECTRICMOTOR|FAN|FILTER|FLOWMETER|PUMP|SENSOR|SWITCHINGDEVICE|TRANSFORMER|UNITARYEQUIPMENT|VALVE|LIGHTFIXTURE|FURNISHINGELEMENT)$')
BUILDING_WORDS = re.compile(r'\b(partition|wall|floor|ceiling|slab|beam|column|curtain\s*wall|room\s*boundary|opening)\b', re.I)
ASSET_WORDS = re.compile(r'\b(computer|monitor|table|chair|desk|cabinet|storage|projector|display|screen|printer|scanner|server|switch|router|pump|fan|sensor|controller|boiler|chiller|transformer|valve|panel|equipment|device|appliance|unit)\b', re.I)


def discover(directory):
    files = sorted((p for p in Path(directory).iterdir() if p.is_file() and p.suffix.casefold() == '.ifc'), key=lambda p: p.name.casefold())
    seen = set()
    for source in files:
        key = source.stem
        normalized = unicodedata.normalize('NFKC', key).casefold()
        if not key or key in ('.', '..') or re.search(r'[<>:"/\\|?*\x00-\x1f]', key) or key.endswith(('.', ' ')) or normalized in seen:
            raise ValueError(f'Unsafe or conflicting IFC filename: {source.name}')
        seen.add(normalized)
    if not files: raise ValueError('No IFC source files found')
    return files


def classify(ifc_type, details):
    text = ' '.join(str(details.get(key) or '') for key in ('name', 'description', 'objectType'))
    if BUILDING_TYPES.fullmatch(ifc_type) or BUILDING_WORDS.search(text): return {'classification': 'BUILDING_COMPONENT', 'reason': 'ifc-type-or-name'}
    if ASSET_TYPES.fullmatch(ifc_type) or ASSET_WORDS.search(text): return {'classification': 'LIKELY_ASSET', 'reason': 'ifc-type-or-name'}
    return {'classification': 'NEEDS_REVIEW', 'reason': 'insufficient-asset-evidence'}


def index_file(path):
    path = Path(path); key = path.stem
    model = ifcopenshell.open(str(path))
    details = extract(str(path))
    seen, elements = set(), []
    for item in model.by_type('IfcRoot'):
        kind = item.is_a().upper()
        if EXCLUDED.match(kind): continue
        guid = item.GlobalId
        if not isinstance(guid, str) or not GUID.fullmatch(guid): raise ValueError(f'Invalid IFC GlobalId in {key}: {kind}')
        if guid in seen: raise ValueError(f'Duplicate IFC GlobalId in {key}: {guid}')
        seen.add(guid)
        data = dict(details[guid])
        if data.pop('ifcType') != kind: raise ValueError(f'Inconsistent IFC identity: {guid}')
        record = {'identity': {'modelKey': key, 'globalId': guid, 'stableKey': f'{key}:{guid}'},
                  'name': data.pop('name'), 'ifcType': kind, 'description': data.pop('description'),
                  'objectType': data.pop('objectType'), 'tag': data.pop('tag'), 'room': None,
                  'roomSource': 'NOT_INDEXED', 'identifyingProperties': {}, 'candidate': classify(kind, details[guid])}
        record.update(data); elements.append(record)
    if not elements: raise ValueError(f'No valid IFC identities in {path.name}')
    elements.sort(key=lambda row: ((row['name'] or '').casefold(), row['identity']['globalId']))
    return elements


def generate(source_dir, output_dir):
    files = discover(source_dir); output = Path(output_dir).resolve()
    output.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).isoformat(); models = []
    for source in files:
        key = source.stem
        source_hash = hashlib.sha256(source.read_bytes()).hexdigest()
        elements = index_file(source)
        if hashlib.sha256(source.read_bytes()).hexdigest() != source_hash:
            raise ValueError(f'IFC source changed while indexing: {source.name}')
        index = {'schemaVersion': '1.0', 'generatedAt': stamp, 'generator': 'fobe-ifcopenshell-indexer-v1',
                 'modelKey': key, 'sourceFile': source.name, 'sourceSha256': source_hash,
                 'elementCount': len(elements), 'stableIdentityCount': len(elements), 'elements': elements}
        raw = json.dumps(index, ensure_ascii=False, separators=(',', ':'), allow_nan=False).encode('utf8')
        filename = f'{key}.index.json'; (output / filename).write_bytes(raw)
        models.append({'key': key, 'name': key, 'file': filename, 'sourceSha256': source_hash,
                       'indexSha256': hashlib.sha256(raw).hexdigest(), 'elementCount': len(elements)})
        print(f'{key}: {len(elements)} stable IFC identities', flush=True)
    manifest = {'schemaVersion': '1.0', 'generatedAt': stamp, 'generator': 'fobe-ifcopenshell-indexer-v1', 'models': models}
    (output / 'manifest.json').write_bytes(json.dumps(manifest, ensure_ascii=False, indent=2).encode('utf8'))
    sys.path.insert(0, str(ROOT / 'FOBE-API'))
    from ifc_index_store import local_index_bundle
    local_index_bundle(output, expected_models={source.stem for source in files}, require_filename_identity=True)
    return manifest


if __name__ == '__main__':
    source = os.getenv('IFC_SOURCE_DIR') or str(ROOT / 'ifc-source')
    output = os.getenv('IFC_INDEX_OUTPUT_DIR') or str(ROOT / '.ifc-index-candidate')
    resolved_output = Path(output).resolve()
    protected = [(ROOT / 'public' / 'ifc-index').resolve(), (ROOT / 'ifc-index').resolve(), Path(source).resolve()]
    if any(resolved_output == p or p in resolved_output.parents or resolved_output in p.parents for p in protected):
        raise SystemExit('Published IFC index bundles cannot be overwritten by this generator.')
    resolved_output.parent.mkdir(parents=True, exist_ok=True)
    stage = Path(tempfile.mkdtemp(prefix='.ifc-candidate-', dir=resolved_output.parent))
    previous = resolved_output.with_name(resolved_output.name + '.previous-' + uuid.uuid4().hex)
    try:
        generate(source, stage)
        if resolved_output.exists(): os.replace(resolved_output, previous)
        try: os.replace(stage, resolved_output)
        except BaseException:
            if previous.exists(): os.replace(previous, resolved_output)
            raise
        if previous.exists(): shutil.rmtree(previous)
        print(f'Validated candidate: {resolved_output}')
    finally:
        if stage.exists(): shutil.rmtree(stage)


