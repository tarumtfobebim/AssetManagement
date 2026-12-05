"""Read display-only IFC properties during publishing; never modify a model."""
import json
import sys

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
        container = element_util.get_container(item)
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


if __name__ == '__main__':
    print(json.dumps(extract(sys.argv[1]), ensure_ascii=True, allow_nan=False))
