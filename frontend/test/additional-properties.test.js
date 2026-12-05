import test from 'node:test';
import assert from 'node:assert/strict';
import { additionalValue, additionalGroups } from '../src/additional-properties.js';
test('additional values preserve missing, empty, false and zero', () => {
 assert.equal(additionalValue(undefined,false), 'Not available'); assert.equal(additionalValue(null), 'Not provided');
 assert.equal(additionalValue([]), 'None'); assert.equal(additionalValue(false), 'No'); assert.equal(additionalValue(0), '0');
});
test('additional groups omit unapproved content and handle older records', () => {
 assert.deepEqual(additionalGroups({}), []);
 const groups=JSON.stringify(additionalGroups({additional_properties:{tags:[{id:'tag'}],children:[],information:[{text:'secret'}],value:{purchasePrice:100}}}));
 assert.match(groups,/tag/); assert.doesNotMatch(groups,/secret|100/);
});
