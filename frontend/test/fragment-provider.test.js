import test from 'node:test';
import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { createApiClient } from '../src/api.js';
import { fragmentAssociation, fragmentBytes, currentFragmentRequest } from '../src/fragment-provider.js';
import { loadIfcIndexes } from '../src/ifc-index.js';

const revision = 'a'.repeat(64), version = 'b'.repeat(64), source = 'c'.repeat(64);
const payload = new TextEncoder().encode('fragment');
const digest = createHash('sha256').update(payload).digest('hex');
const model = { key: 'Room One', sourceSha256: source };
const metadata = { revision, modelKey: model.key, version, ifcSourceSha256: source, fragmentSha256: digest, size: payload.length, available: true, associationStatus: 'UNVERIFIED' };

test('metadata and binary requests preserve revision, model and association version', async () => {
  const requests = [];
  const client = createApiClient({ isDevelopment: true, fetchImpl: async (url) => { requests.push(url); return url.includes('/metadata') ? new Response(JSON.stringify(metadata)) : new Response(payload); } });
  const association = await fragmentAssociation(revision, model, { metadata: client.getFragmentMetadata });
  assert.deepEqual(await fragmentBytes(revision, model, association, { binary: client.getFragmentBinary }), payload);
  assert.equal(requests[0], `/api/ifc/revisions/${revision}/models/Room%20One/fragment/metadata`);
  assert.equal(requests[1], `/api/ifc/revisions/${revision}/models/Room%20One/fragment?version=${version}`);
});

test('fragment-only association versions are obtained anew for the same IFC revision', async () => {
  let next = metadata; const get = () => fragmentAssociation(revision, model, { metadata: async () => next });
  assert.equal((await get()).version, version);
  next = { ...metadata, version: 'd'.repeat(64) };
  assert.equal((await get()).version, 'd'.repeat(64));
});

test('unavailable, stale and mismatched associations fail closed', async () => {
  for (const value of [{ ...metadata, version: null, available: false, associationStatus: 'UNAVAILABLE', attemptStatus: 'FAILED', previous: { stale: true } }, { ...metadata, attemptStatus: 'RUNNING' }, { ...metadata, associationStatus: 'IFC_CHANGED_FRAGMENT_UNCHANGED' }, { ...metadata, revision: 'f'.repeat(64) }, { ...metadata, ifcSourceSha256: 'f'.repeat(64) }]) {
    await assert.rejects(fragmentAssociation(revision, model, { metadata: async () => value }));
  }
});

test('binary errors and corrupt or incomplete data are rejected', async () => {
  await assert.rejects(fragmentBytes(revision, model, metadata, { binary: async () => { throw new Error('offline'); } }), /offline/);
  await assert.rejects(fragmentBytes(revision, model, metadata, { binary: async () => new Uint8Array() }), /incomplete/);
  await assert.rejects(fragmentBytes(revision, model, metadata, { binary: async () => new Uint8Array(payload.length) }), /integrity/);
});

test('outdated requests cannot be current across either ticket or revision changes', () => {
  assert.equal(currentFragmentRequest(1, 1, revision, revision), true);
  assert.equal(currentFragmentRequest(1, 2, revision, revision), false);
  assert.equal(currentFragmentRequest(1, 1, revision, 'f'.repeat(64)), false);
});

test('a delayed binary response is rejected by the request gate after a newer selection', async () => {
  let release; const pending = new Promise(resolve => { release = resolve; }); let current = 1;
  const operation = (async () => { const bytes = await fragmentBytes(revision, model, metadata, { binary: () => pending }); return currentFragmentRequest(1, current, revision, revision) ? bytes : null; })();
  current = 2; release(payload);
  assert.equal(await operation, null);
});

