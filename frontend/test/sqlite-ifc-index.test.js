import test from 'node:test';
import assert from 'node:assert/strict';
import { loadSqliteIfcIndexes } from '../src/ifc-index.js';
import { createApiClient, setIfcInventoryRevision } from '../src/api.js';

const revision = 'a'.repeat(64);
const hash = 'b'.repeat(64);
const model = { modelKey: 'Room One', sourceFile: 'Room One.ifc', sourceSha256: hash, elementCount: 1 };
const active = { revision, models: [model], lastSuccessfulSync: '2026-01-01T00:00:00Z' };
const index = { schemaVersion: '1.0', modelKey: model.modelKey, sourceFile: model.sourceFile, sourceSha256: hash, elements: [{ identity: { modelKey: model.modelKey, globalId: 'one' } }] };

test('loads all indexes using the same pinned revision', async () => {
  const calls = [];
  const result = await loadSqliteIfcIndexes({ getActive: async () => active, getModel: async (...args) => { calls.push(args); return index; } });
  assert.deepEqual(calls, [[revision, model.modelKey]]);
  assert.equal(result.indexes.get(model.modelKey), index);
  assert.equal(result.manifest.models[0].key, model.modelKey);
});

test('rejects stale revisions and inconsistent or unavailable models', async () => {
  await assert.rejects(loadSqliteIfcIndexes({ revision: 'c'.repeat(64), getActive: async () => active }), /revision changed/);
  await assert.rejects(loadSqliteIfcIndexes({ getActive: async () => active, getModel: async () => ({ ...index, sourceSha256: 'c'.repeat(64) }) }), /invalid/);
  await assert.rejects(loadSqliteIfcIndexes({ getActive: async () => active, getModel: async () => { throw new Error('unavailable'); } }), /unavailable/);
  await assert.rejects(loadSqliteIfcIndexes({ getActive: async () => ({ ...active, models: [model, model] }) }), /invalid/);
});

test('retries an expired revision by reading a fresh active revision', async () => {
  let calls = 0;
  const newer = 'c'.repeat(64);
  const result = await loadSqliteIfcIndexes({
    getActive: async () => ({ ...active, revision: calls++ ? newer : revision }),
    getModel: async id => { if (id === revision) throw Object.assign(new Error('expired'), { status: 404 }); return index; },
  });
  assert.equal(result.revision, newer);
});

test('SQLite mapping writes send the pinned revision through the API gateway', async () => {
  const calls = [];
  setIfcInventoryRevision(revision);
  const client = createApiClient({ isDevelopment: true, ifcProvider: 'sqlite', fetchImpl: async (url, options) => { calls.push({ url, options }); return new Response('{}', { status: 200 }); } });
  await client.createMapping({ model_key: 'Room One' });
  assert.equal(calls[0].url, '/api/mappings');
  assert.equal(calls[0].options.headers['X-IFC-Revision'], revision);
  setIfcInventoryRevision(null);
});
