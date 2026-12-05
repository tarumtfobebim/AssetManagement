import test from 'node:test';
import assert from 'node:assert/strict';
import { mappingCategory, mappingForIfc, matchesMappingState } from '../src/mapping-selection.js';

test('review mappings stay active and are never unmapped', () => {
  const m = { model_key: 'room', ifc_global_id: 'guid', itemit_item_id: 'asset', mapping_status: 'CONFIRMED' };
  assert.equal(mappingCategory(m, [], true), 'CONFIRMED');
  assert.equal(mappingCategory(m, [m], true), 'REVIEW');
  assert.equal(mappingCategory(m, [], false), 'UNKNOWN');
  assert.equal(mappingCategory(null, [], true), 'UNMAPPED');
  assert.equal(mappingForIfc([m], 'room', 'guid'), m);
});

test('mapped filter includes active relationships regardless of review status', () => {
  for (const verification_status of ['VERIFIED', 'PENDING_VERIFICATION', 'UNABLE_TO_VERIFY', 'IFC_DELETED']) {
    const mapping = { mapping_status: 'CONFIRMED', verification_status };
    assert.equal(matchesMappingState(mapping, 'CONFIRMED'), true);
    assert.equal(matchesMappingState(mapping, 'UNMAPPED'), false);
  }
  assert.equal(matchesMappingState(null, 'UNMAPPED'), true);
  assert.equal(matchesMappingState(null, 'CONFIRMED'), false);
});
