import test from 'node:test';
import assert from 'node:assert/strict';
import { createViewerRefresh } from '../src/viewer-refresh.js';

test('viewer refresh reads inventory and mappings and coalesces requests', async () => {
  const calls = []; let release;
  const wait = new Promise(resolve => { release = resolve; });
  const refresh = createViewerRefresh({ loadInventory: async () => { calls.push('inventory'); await wait; }, loadMappings: async () => { calls.push('mappings'); } });
  const first = refresh(), second = refresh();
  assert.equal(first, second); assert.deepEqual(calls, ['inventory', 'mappings']);
  release(); await first; await refresh();
  assert.deepEqual(calls, ['inventory', 'mappings', 'inventory', 'mappings']);
});

test('a failed viewer read does not prevent the other read or lock later refreshes', async () => {
  let calls = 0;
  const refresh = createViewerRefresh({ loadInventory: async () => { throw new Error('unavailable'); }, loadMappings: async () => { calls++; } });
  const result = await refresh(); assert.equal(result[0].status, 'rejected'); assert.equal(result[1].status, 'fulfilled');
  await refresh(); assert.equal(calls, 2);
});
