import test from 'node:test';
import assert from 'node:assert/strict';
import { catalogFromIndexes } from '../src/model-catalog.js';

test('catalog uses source filenames and keeps discovered keys', () => {
  const models = [{ key: 'New Room', name: 'New Room' }];
  assert.deepEqual(catalogFromIndexes({ models }, new Map([['New Room', { sourceFile: 'New Room.IFC' }]])),
    [{ key: 'New Room', name: 'New Room', frag: 'New Room.frag' }]);
  assert.throws(() => catalogFromIndexes({ models }, new Map([['New Room', { sourceFile: '../other.ifc' }]])));
});
