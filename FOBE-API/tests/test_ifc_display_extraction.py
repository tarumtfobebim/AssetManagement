import importlib.util
from pathlib import Path

import ifcopenshell
import ifcopenshell.guid


spec = importlib.util.spec_from_file_location('ifc_display_extraction', Path(__file__).resolve().parents[2] / 'scripts' / 'generate_ifc_index.py')
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


def test_extracts_actual_inherited_properties_storey_and_zero_with_units(tmp_path):
    model = ifcopenshell.file(schema='IFC4')
    guid = ifcopenshell.guid.new()
    wall = model.create_entity('IfcWall', GlobalId=guid, Name='Fixture wall', Tag='1022768')
    manufacturer = model.create_entity('IfcPropertySingleValue', Name='Manufacturer', NominalValue=model.create_entity('IfcLabel', 'Example Co'))
    external = model.create_entity('IfcPropertySingleValue', Name='IsExternal', NominalValue=model.create_entity('IfcBoolean', False))
    type_pset = model.create_entity('IfcPropertySet', GlobalId=ifcopenshell.guid.new(), Name='Pset_ManufacturerTypeInformation', HasProperties=[manufacturer, external])
    wall_type = model.create_entity('IfcWallType', GlobalId=ifcopenshell.guid.new(), Name='Fixture type', HasPropertySets=[type_pset])
    model.create_entity('IfcRelDefinesByType', GlobalId=ifcopenshell.guid.new(), RelatedObjects=[wall], RelatingType=wall_type)
    floor = model.create_entity('IfcBuildingStorey', GlobalId=ifcopenshell.guid.new(), Name='Level 1')
    model.create_entity('IfcRelContainedInSpatialStructure', GlobalId=ifcopenshell.guid.new(), RelatedElements=[wall], RelatingStructure=floor)
    unit = model.create_entity('IfcSIUnit', UnitType='LENGTHUNIT', Prefix='MILLI', Name='METRE')
    width = model.create_entity('IfcQuantityLength', Name='Width', Unit=unit, LengthValue=0.0)
    quantities = model.create_entity('IfcElementQuantity', GlobalId=ifcopenshell.guid.new(), Name='Qto_WallBaseQuantities', Quantities=[width])
    model.create_entity('IfcRelDefinesByProperties', GlobalId=ifcopenshell.guid.new(), RelatedObjects=[wall], RelatingPropertyDefinition=quantities)
    source = tmp_path / 'fixture.ifc'; model.write(str(source))
    result = module.extract(str(source))[guid]
    assert result['name'] == 'Fixture wall' and result['ifcType'] == 'IFCWALL' and result['tag'] == '1022768'
    assert result['typeName'] == 'Fixture type' and result['storey'] == 'Level 1'
    assert result['properties']['Manufacturer'] == 'Example Co'
    assert result['properties']['Is external'] is False
    assert result['properties']['Width'] == '0 mm'
    indexed = module.index_file(source)
    generated = next(row for row in indexed if row['identity']['globalId'] == guid)
    assert generated['tag'] == '1022768' and generated['typeName'] == 'Fixture type'
    assert generated['storey'] == 'Level 1' and generated['candidate']['classification'] == 'BUILDING_COMPONENT'


def test_discovery_preserves_filename_and_rejects_collision(tmp_path):
    import pytest
    (tmp_path / 'A Room.IFC').touch()
    assert module.discover(tmp_path)[0].stem == 'A Room'
    (tmp_path / 'Ａ Room.ifc').touch()
    with pytest.raises(ValueError, match='conflicting'):
        module.discover(tmp_path)


def test_duplicate_or_invalid_ifc_global_id_is_rejected(tmp_path):
    import pytest
    for values in [('0abcdefghijklmnopqrstu', '0abcdefghijklmnopqrstu'), ('4abcdefghijklmnopqrstu',)]:
        model = ifcopenshell.file(schema='IFC4')
        for guid in values: model.create_entity('IfcWall', GlobalId=guid, Name='Wall')
        source = tmp_path / 'fixture.ifc'; model.write(str(source))
        with pytest.raises(ValueError, match='GlobalId'):
            module.index_file(source)


def test_storey_is_found_through_space_aggregation(tmp_path):
    model = ifcopenshell.file(schema='IFC4')
    wall = model.create_entity('IfcWall', GlobalId=ifcopenshell.guid.new(), Name='Wall')
    storey = model.create_entity('IfcBuildingStorey', GlobalId=ifcopenshell.guid.new(), Name='Level 1')
    space = model.create_entity('IfcSpace', GlobalId=ifcopenshell.guid.new(), Name='Space')
    model.create_entity('IfcRelAggregates', GlobalId=ifcopenshell.guid.new(), RelatingObject=storey, RelatedObjects=[space])
    model.create_entity('IfcRelContainedInSpatialStructure', GlobalId=ifcopenshell.guid.new(), RelatedElements=[wall], RelatingStructure=space)
    source = tmp_path / 'fixture.ifc'; model.write(str(source))
    assert module.extract(str(source))[wall.GlobalId]['storey'] == 'Level 1'


def test_verified_projection_preserves_false_and_hides_raw_creator_id():
    import main
    source = {'verified_snapshots': {'ifc': {'ifc_name': 'Old', 'ifc_storey': 'Level 1', 'ifc_display_properties': {'Is external': False, 'Width': '0 mm', 'internal': 'secret'}},
                                    'itemit': {'name': 'Asset', 'archived': False, 'createdBy': 'internal-id', 'createdAt': '2025-01-01T00:00:00Z', 'created': {'by': {'id': 'internal-id', 'name': 'Example'}}}}}
    result = main.public_mapping(source)
    assert result['ifc_display_properties'] == {'Is external': False, 'Width': '0 mm'}
    assert result['itemit_archived'] is False and result['itemit_created_by_name'] == 'Example'
    assert 'internal-id' not in str(result)
    assert source['verified_snapshots']['ifc']['ifc_display_properties']['internal'] == 'secret'


def test_new_display_properties_do_not_create_verification_changes():
    from mapping_change_detection import compare_sources
    verified = {'ifc': {'ifc_name': 'Wall'}, 'itemit': {'name': 'Asset'}}
    latest = {'ifc': {'ifc_name': 'Wall', 'ifc_storey': 'Level 1', 'ifc_display_properties': {'Width': '0 mm'}}, 'itemit': {'name': 'Asset'}}
    result = compare_sources(verified, latest, {'ifc': True, 'itemit': True})
    assert result['changes'] == [] and result['status'] == 'VERIFIED'
    assert verified == {'ifc': {'ifc_name': 'Wall'}, 'itemit': {'name': 'Asset'}}
