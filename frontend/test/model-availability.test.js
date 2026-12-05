import test from 'node:test';
import assert from 'node:assert/strict';
import { associationAvailability, fragmentAvailability, inventoryAvailability, statusTone, viewerAvailability } from '../src/model-availability.js';

test('IFC inventory, fragments, association, and viewer statuses remain independent', () => {
  const complete = { available: true, attemptStatus: 'SUCCESS', associationStatus: 'UNVERIFIED', ifcSourceSha256: 'a', fragmentSha256: 'b' };
  assert.equal(inventoryAvailability({ inventoryStatus: 'AVAILABLE' }, true), 'Available');
  assert.equal(inventoryAvailability({ inventoryStatus: 'UNAVAILABLE' }, true), 'Unavailable');
  assert.equal(fragmentAvailability({ available: false }), 'Unavailable');
  assert.equal(viewerAvailability('LOADED'), 'Loaded');
  assert.equal(inventoryAvailability({ inventoryStatus: 'UNAVAILABLE' }, false), 'Unavailable');
  assert.equal(fragmentAvailability(complete), 'Available');
  assert.equal(viewerAvailability('LOADING'), 'Loading');
  assert.equal(inventoryAvailability(null, false), 'Unavailable');
  assert.equal(fragmentAvailability(null), 'Unavailable');
  assert.equal(associationAvailability(complete), 'Unverified');
  assert.equal(associationAvailability({ available: true }), 'Missing provenance');
  assert.equal(fragmentAvailability({ ...complete, attemptStatus: 'VALIDATION_REQUIRED' }), 'Validation required');
  assert.equal(viewerAvailability('FAILED'), 'Failed');
  assert.equal(statusTone('Available'), 'healthy');
  assert.equal(statusTone('Validation required'), 'attention');
  assert.equal(statusTone('Failed'), 'unavailable');
});
