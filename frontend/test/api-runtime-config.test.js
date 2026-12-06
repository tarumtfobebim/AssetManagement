import test from 'node:test';
import assert from 'node:assert/strict';
import { createApiClient, createRuntimeConfigResolver, FobeApiError, normalizeApiBaseUrl, runtimeConfigUrl, validateRuntimeConfig, userErrorMessage } from '../src/api.js';

const validConfig = apiBaseUrl => ({ schemaVersion: 1, apiBaseUrl, updatedAt: '2026-11-16T12:00:00.000Z' });

test('runtime config resolves beneath the GitHub Pages base path', () => {
  assert.equal(runtimeConfigUrl('/FOBE-Asset/'), '/FOBE-Asset/config/backend.json');
  assert.equal(runtimeConfigUrl('/'), '/config/backend.json');
});

test('runtime config accepts only an absolute HTTPS /api endpoint', () => {
  assert.equal(normalizeApiBaseUrl('https://demo.trycloudflare.com/api/'), 'https://demo.trycloudflare.com/api');
  assert.equal(normalizeApiBaseUrl('http://demo.trycloudflare.com/api'), null);
  assert.equal(normalizeApiBaseUrl('https://demo.trycloudflare.com'), null);
  assert.throws(() => validateRuntimeConfig(validConfig('https://demo.trycloudflare.com/not-api')), FobeApiError);
});

test('production resolver caches valid configuration and reports missing configuration', async () => {
  let calls = 0; let now = 1;
  const resolver = createRuntimeConfigResolver({ basePath: '/FOBE-Asset/', now: () => now, fetchImpl: async () => { calls += 1; return new Response(JSON.stringify(validConfig('https://one.trycloudflare.com/api'))); } });
  assert.equal(await resolver.resolve(), 'https://one.trycloudflare.com/api');
  now += 1;
  assert.equal(await resolver.resolve(), 'https://one.trycloudflare.com/api');
  assert.equal(calls, 1);
  await assert.rejects(() => createRuntimeConfigResolver({ fetchImpl: async () => new Response('', { status: 404 }) }).resolve(), FobeApiError);
});

test('placeholder runtime config falls back to the temporary build-time URL', async () => {
  const resolver = createRuntimeConfigResolver({ fallbackBaseUrl: 'https://fallback.trycloudflare.com/api', fetchImpl: async () => new Response(JSON.stringify(validConfig('https://example.trycloudflare.com/api'))) });
  assert.equal(await resolver.resolve(), 'https://fallback.trycloudflare.com/api');
});

test('development resolver preserves the local Vite /api proxy', async () => {
  const resolver = createRuntimeConfigResolver({ isDevelopment: true, fallbackBaseUrl: '/api', fetchImpl: async () => { throw new Error('should not fetch'); } });
  assert.equal(await resolver.resolve(), '/api');
});

test('development ignores an absolute tunnel URL and sends POST through Vite', async () => {
  const requests = [];
  const resolver = createRuntimeConfigResolver({ isDevelopment: true, fallbackBaseUrl: 'https://old.trycloudflare.com/api' });
  const client = createApiClient({ isDevelopment: true, resolver, fetchImpl: async (url, options) => { requests.push({ url, options }); return new Response('{}', { status: 200 }); } });
  await client.updateDisplayName({ model_key: 'black', ifc_global_id: 'guid', display_name: 'New name' });
  assert.equal(requests[0].url, '/api/mappings/display-name');
  assert.equal(requests[0].options.method, 'POST');
  assert.equal(requests[0].options.headers['Content-Type'], 'application/json');
});

test('successful mapping mutations notify other tabs, but failed mutations do not', async () => {
  const original = globalThis.localStorage; const changes = []; let succeed = true;
  globalThis.localStorage = { setItem: (key, value) => changes.push([key, value]) };
  try {
    const client = createApiClient({ isDevelopment: true, fetchImpl: async () => new Response('{}', { status: succeed ? 200 : 409 }) });
    await client.updateDisplayName({ model_key: 'black', ifc_global_id: 'guid', display_name: 'New' });
    assert.equal(changes.length, 1); assert.equal(changes[0][0], 'fobe.mapping-invalidation');
    succeed = false; await assert.rejects(() => client.updateDisplayName({ model_key: 'black', ifc_global_id: 'guid', display_name: 'Other' }));
    assert.equal(changes.length, 1);
  } finally { if (original === undefined) delete globalThis.localStorage; else globalThis.localStorage = original; }
});

test('mapping conflicts are translated without status codes or backend field names', async () => {
  const client = createApiClient({ isDevelopment: true, fetchImpl: async () => new Response(JSON.stringify({ detail: 'This itemit asset is already mapped. Refresh the list and choose another asset.' }), { status: 409 }) });
  await assert.rejects(() => client.createMapping({}), error => {
    assert.equal(error.status, 409);
    assert.equal(error.message, 'This itemit asset is already mapped. Refresh the list and choose another asset.');
    assert.equal(error.message.includes('409'), false);
    assert.equal(error.message.includes('itemit_item_id'), false);
    return true;
  });
});

test('unknown API failures use a safe generic fallback', () => {
  assert.equal(userErrorMessage({ status: 500 }), 'Something went wrong. Refresh the page and try again.');
  assert.equal(userErrorMessage({ status: 503 }), 'The mapping service is temporarily unavailable. Try again later.');
});

test('API connection failure refreshes runtime configuration and preserves endpoint paths', async () => {
  let configRead = 0; const requested = [];
  const resolver = createRuntimeConfigResolver({ fetchImpl: async url => {
    configRead += 1;
    return new Response(JSON.stringify(validConfig(configRead === 1 ? 'https://old.trycloudflare.com/api' : 'https://new.trycloudflare.com/api')));
  } });
  const client = createApiClient({ resolver, fetchImpl: async url => {
    requested.push(url);
    if (url.startsWith('https://old.')) throw new TypeError('network failure');
    return new Response(JSON.stringify([]), { status: 200 });
  } });
  assert.deepEqual(await client.getAssets(), []);
  assert.deepEqual(requested, ['https://old.trycloudflare.com/api/assets?active_only=true&limit=500', 'https://new.trycloudflare.com/api/assets?active_only=true&limit=500']);
  assert.equal(configRead, 2);
});

test('production client does not silently use a stale build-time fallback when runtime config is unavailable', async () => {
  const resolver = createRuntimeConfigResolver({ fallbackBaseUrl: null, fetchImpl: async () => new Response('', { status: 404 }) });
  const client = createApiClient({ resolver, fetchImpl: async () => { throw new Error('must not call an old tunnel'); } });
  await assert.rejects(() => client.getAssets(), /Can’t connect to the service/);
});

test('CSV download refreshes runtime config after a tunnel connection failure', async () => {
  let configRead = 0; const requested = [];
  const resolver = createRuntimeConfigResolver({ fetchImpl: async () => new Response(JSON.stringify(validConfig(++configRead === 1 ? 'https://old.trycloudflare.com/api' : 'https://new.trycloudflare.com/api'))) });
  const client = createApiClient({ resolver, fetchImpl: async url => {
    requested.push(url);
    if (url.startsWith('https://old.')) throw new TypeError('network failure');
    return new Response('csv', { status: 200 });
  } });
  assert.equal(await (await client.downloadMappedAssetsCsv()).text(), 'csv');
  assert.deepEqual(requested, ['https://old.trycloudflare.com/api/mapped-assets.csv', 'https://new.trycloudflare.com/api/mapped-assets.csv']);
});
