import { test } from 'node:test';
import { strict as assert } from 'node:assert';
import { mappingDisplayName, fullIfcDisplayName, verifiedIfcElement, verifiedItemitAsset, formatOptional, optionalDetails } from '../src/mapping-presentation.js';

test('saved mapping names take precedence even when equal to the asset name', () => {
  const asset = { name: 'Desk' }, element = { name: 'Long IFC element name' };
  assert.equal(mappingDisplayName({ display_name: 'Desk', display_name_source: 'AUTO' }, asset, element), 'Desk');
  assert.equal(mappingDisplayName({ display_name: '  Custom: label  ' }, asset, element), '  Custom: label  ');
  assert.equal(fullIfcDisplayName({}, element), 'Long IFC element name');
});

test('missing saved names use the existing shortest source fallback', () => {
  assert.equal(mappingDisplayName({ display_name: '   ' }, { name: 'Asset' }, { name: 'Long IFC' }), 'Asset');
  assert.equal(mappingDisplayName({}, { name: 'Long asset' }, { name: 'IFC' }), 'IFC');
  assert.equal(mappingDisplayName({}, null, null), 'Unnamed mapped asset');
  assert.equal(mappingDisplayName({}, { name: 'Item' }, { name: 'IFC!' }), 'IFC!');
});

test('optional detail values omit empty fields while preserving false and zero', () => {
  for (const value of [null, undefined, '', '  ', [], {}]) assert.equal(formatOptional(value), '');
  assert.equal(formatOptional(false), 'No');
  assert.equal(formatOptional(true), 'Yes');
  assert.equal(formatOptional(0), '0');
  assert.equal(formatOptional([{ name: 'Office' }, { name: 'Workshop' }]), 'Office, Workshop');
  assert.deepEqual(optionalDetails([{ label: 'Empty', value: ' ' }, { label: 'Zero', value: 0 }]), [{ label: 'Zero', value: '0' }]);
});

test('confirmed IFC presentation uses verified values, not latest source names', () => {
  assert.equal(fullIfcDisplayName({ ifc_verified_available: true, ifc_name: 'Verified IFC name' }, { name: 'Current IFC name' }), 'Verified IFC name');
  assert.equal(fullIfcDisplayName({ ifc_verified_available: false }, { name: 'Current IFC name' }), '');
  assert.equal(mappingDisplayName({ display_name: 'Custom mapping', ifc_verified_available: true, ifc_name: 'Verified IFC name' }, { name: 'Current asset' }, { name: 'Current IFC name' }), 'Custom mapping');
});

test('new details use verified values without borrowing current source data', () => {
  const mapping = { model_key: 'black', ifc_global_id: 'id', ifc_verified_available: true, itemit_verified_available: true, ifc_name: 'Old', itemit_name: 'Asset', itemit_archived: false, ifc_display_properties: { 'Load bearing': false, Width: '0 mm' } };
  const ifc = verifiedIfcElement(mapping, { name: 'New', storey: 'Unverified' });
  assert.equal(ifc.name, 'Old'); assert.equal(ifc.storey, undefined);
  assert.equal(ifc.properties['Load bearing'], false); assert.equal(ifc.properties.Width, '0 mm');
  assert.equal(verifiedItemitAsset(mapping).archived, false);
});
