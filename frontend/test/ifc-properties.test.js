import test from 'node:test';
import assert from 'node:assert/strict';
import { ifcPropertyGroups } from '../src/ifc-properties.js';
import { verifiedIfcElement } from '../src/mapping-presentation.js';
test('groups omit empty values and retain false, zero and units', () => {
 const element={identity:{modelKey:'room',globalId:'g'},name:'Asset',properties:{'Load bearing':false,'Is external':true, Width:'0 mm', Height:0, Reference:'', Material:'Steel', 'Thermal transmittance':42}};
 const data=JSON.stringify(ifcPropertyGroups(element));
 assert.match(data,/Load bearing/); assert.match(data,/No/); assert.match(data,/0 mm/); assert.doesNotMatch(data,/Height|Thermal transmittance|Reference/);
 assert.deepEqual(ifcPropertyGroups(null), []);
});
test('verified groups never use absent fields from current element', () => {
 const mapping={model_key:'r',ifc_global_id:'g',ifc_verified_available:true,ifc_name:'Old',ifc_display_properties:{Reference:'Verified reference'}};
 const current={identity:{modelKey:'r',globalId:'g'},name:'New',properties:{Manufacturer:'Current only'}};
 const verified=JSON.stringify(ifcPropertyGroups(verifiedIfcElement(mapping,current)));
 assert.match(verified,/Verified reference/); assert.doesNotMatch(verified,/Current only|New/);
});
