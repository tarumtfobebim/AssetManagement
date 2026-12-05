const { test, expect } = require('@playwright/test');
const { spawn, spawnSync } = require('node:child_process');
const http = require('node:http');
const net = require('node:net');
const fs = require('node:fs');
const fsp = require('node:fs/promises');
const os = require('node:os');
const path = require('node:path');

test('SQLite frontend loads the complete five-model inventory through the gateway', async ({ page }) => {
  test.skip(!process.env.FOBE_E2E_IFC_DB, 'Requires an explicitly supplied isolated five-model IFC database');
  test.setTimeout(600000); // Five fragments plus synchronization of a copied IFC source.
  const root = path.resolve(__dirname, '../..');
  const temp = await fsp.mkdtemp(path.join(os.tmpdir(), 'fobe-sqlite-browser-'));
  const db = path.join(temp, 'ifc.db'); await fsp.copyFile(process.env.FOBE_E2E_IFC_DB, db);
  const freePort = async () => { const socket = net.createServer(); await new Promise(resolve => socket.listen(0, '127.0.0.1', resolve)); const port = socket.address().port; await new Promise(resolve => socket.close(resolve)); return port; };
  const apiPort = await freePort(), vitePort = await freePort();
  const gateway = http.createServer((req, res) => {
    const upstream = http.request({ hostname: '127.0.0.1', port: apiPort, path: req.url.replace(/^\/api(?=\/)/, ''), method: req.method, headers: req.headers }, response => { res.writeHead(response.statusCode, response.headers); response.pipe(res); });
    upstream.on('error', () => { res.writeHead(502); res.end(); }); req.pipe(upstream);
  });
  await new Promise(resolve => gateway.listen(0, '127.0.0.1', resolve));
  const env = { ...process.env, FOBE_IFC_SYNC_DB: db, FOBE_ASSET_DB: path.join(temp, 'assets.db'), FOBE_UNMAPPED_DB: path.join(temp, 'monitor.db'), FOBE_NODE_RED_TARGET: `http://127.0.0.1:${gateway.address().port}` };
  const children = [];
  const start = (exe, args, cwd) => { const child = spawn(exe, args, { cwd, env, stdio: 'ignore' }); children.push(child); };
  const wait = async url => { for (let i = 0; i < 200; i++) { try { if ((await fetch(url)).ok) return; } catch {} await new Promise(resolve => setTimeout(resolve, 150)); } throw Error(`Isolated service unavailable: ${url}`); };
  try {
    start(path.join(root, '.venv/Scripts/python.exe'), ['-m', 'uvicorn', 'main:app', '--host', '127.0.0.1', '--port', String(apiPort)], path.join(root, 'FOBE-API'));
    await wait(`http://127.0.0.1:${apiPort}/ifc/revisions/active`);
    start(process.execPath, [path.join(root, 'node_modules/vite/bin/vite.js'), '--host', '127.0.0.1', '--port', String(vitePort), '--strictPort'], root);
    await wait(`http://127.0.0.1:${vitePort}/AssetManagement/`);
    await page.route('**/api/**', route => new URL(route.request().url()).pathname.startsWith('/api/ifc/') || (new URL(route.request().url()).pathname === '/api/mappings' && route.request().method() === 'POST') ? route.continue() : route.fulfill({ json: [] }));
    const requests = []; page.on('request', req => requests.push(req.url()));
    await page.goto(`http://127.0.0.1:${vitePort}/AssetManagement/asset-mapping.html`);
    await expect(page.locator('#model option')).toHaveCount(5, { timeout: 30000 });
    const results = await page.evaluate(async () => {
      const active = await (await fetch('/api/ifc/revisions/active')).json();
      const models = await Promise.all(active.models.map(async model => (await (await fetch(`/api/ifc/revisions/${active.revision}/models/${encodeURIComponent(model.modelKey)}`)).json())));
      return { active, counts: Object.fromEntries(models.map(model => [model.modelKey, model.elements.length])) };
    });
    expect(results.counts).toEqual({ building: 1353, 'black-room': 535, 'white-room': 521, 'research-room': 142, foyer: 430 });
    expect(requests.some(url => /\/ifc-index\/.*\.json/.test(url))).toBe(false);
    expect(requests.some(url => url.includes(`/api/ifc/revisions/${results.active.revision}/models/`))).toBe(true);
    let syncSource = null;
    if (!process.env.FOBE_E2E_VIEWER_ONLY) {
    const source = path.join(temp, 'source'); await fsp.mkdir(source);
    syncSource = source;
    for (const name of ['building.ifc', 'black-room.ifc', 'white-room.ifc', 'research-room.ifc', 'foyer.ifc']) await fsp.copyFile(path.join(root, 'ifc-source', name), path.join(source, name));
    const foyer = await page.evaluate(async revision => (await fetch(`/api/ifc/revisions/${revision}/models/foyer`)).json(), results.active.revision);
    const edit = 'import ifcopenshell,sys; f=ifcopenshell.open(sys.argv[1]); f.by_guid(sys.argv[2]).Description="Isolated concurrent revision test"; f.write(sys.argv[1])';
    const python = path.join(root, '.venv/Scripts/python.exe');
    const changed = spawnSync(python, ['-c', edit, path.join(source, 'foyer.ifc'), foyer.elements[0].identity.globalId], { cwd: root, env, encoding: 'utf8' });
    if (changed.status !== 0) throw Error(`Unable to modify copied IFC: ${changed.stderr}`);
    const otherContext = await page.context().browser().newContext();
    try {
      const other = await otherContext.newPage();
      await other.route('**/api/**', route => new URL(route.request().url()).pathname.startsWith('/api/ifc/') ? route.continue() : route.fulfill({ json: [] }));
      await other.goto(`http://127.0.0.1:${vitePort}/AssetManagement/asset-mapping.html`);
      await expect(other.locator('#model option')).toHaveCount(5, { timeout: 30000 });
      const sync = spawn(python, ['-c', 'from ifc_sync import IfcSynchronizer; import sys; IfcSynchronizer(sys.argv[1],sys.argv[2]).synchronize()', db, source], { cwd: path.join(root, 'FOBE-API'), env, stdio: ['ignore', 'ignore', 'pipe'] });
      let errors = ''; sync.stderr.on('data', part => { errors += part; });
      const completed = new Promise((resolve, reject) => { sync.on('error', reject); sync.on('exit', code => code === 0 ? resolve() : reject(Error(`Isolated IFC sync failed: ${errors}`))); });
      const oldIndexes = await page.evaluate(async ({ revision, models }) => Promise.all(models.map(async model => {
        const response = await fetch(`/api/ifc/revisions/${revision}/models/${encodeURIComponent(model.modelKey)}`);
        return { status: response.status, model: await response.json() };
      })), { revision: results.active.revision, models: results.active.models });
      for (let i = 0; i < oldIndexes.length; i++) {
        expect(oldIndexes[i].status).toBe(200);
        expect(oldIndexes[i].model.sourceSha256).toBe(results.active.models[i].sourceSha256);
      }
      expect(sync.exitCode, 'The old-revision reads must finish while synchronization is still running').toBeNull();
      await completed;
      const newActive = await (await fetch(`http://127.0.0.1:${apiPort}/ifc/revisions/active`)).json();
      expect(newActive.revision).not.toBe(results.active.revision);
      const stale = await page.evaluate(async old => (await fetch('/api/mappings', { method: 'POST', headers: { 'Content-Type': 'application/json', 'X-IFC-Revision': old }, body: '{}' })).status, results.active.revision);
      expect(stale).toBe(409);
      for (const client of [page, other]) {
        await client.reload(); await expect(client.locator('#model option')).toHaveCount(5, { timeout: 30000 });
        const observed = await client.evaluate(async () => (await (await fetch('/api/ifc/revisions/active')).json()).revision);
        expect(observed).toBe(newActive.revision);
      }
    } finally { await otherContext.close(); }
    }
    const overviewCases = await page.evaluate(async () => {
      const active = await (await fetch('/api/ifc/revisions/active')).json();
      const indexes = await Promise.all(active.models.map(async model => (await (await fetch(`/api/ifc/revisions/${active.revision}/models/${encodeURIComponent(model.modelKey)}`)).json())));
      const building = indexes.find(index => index.modelKey === 'building');
      const rooms = indexes.filter(index => index.modelKey !== 'building');
      const candidates = building.elements.map(element => ({ element, matches: rooms.flatMap(index => index.elements.filter(other => other.identity.globalId === element.identity.globalId).map(other => other.identity.modelKey)) }));
      const unique = candidates.find(candidate => candidate.matches.length === 1 && !candidate.element.ifcType.endsWith('TYPE'));
      const unresolved = candidates.find(candidate => candidate.matches.length !== 1);
      return { unique, unresolved };
    });
    expect(overviewCases.unique).toBeTruthy(); expect(overviewCases.unresolved).toBeTruthy();
    const mappingBase = `http://127.0.0.1:${vitePort}/AssetManagement/asset-mapping.html`;
    await page.goto(`${mappingBase}?${new URLSearchParams({ model_key: 'building', ifc_global_id: overviewCases.unique.element.identity.globalId })}`);
    await expect(page.locator('#model')).toHaveValue(overviewCases.unique.matches[0], { timeout: 30000 });
    await page.goto(`${mappingBase}?${new URLSearchParams({ model_key: 'building', ifc_global_id: overviewCases.unresolved.element.identity.globalId })}`);
    await expect(page.locator('#message')).toContainText('does not resolve to one mapping model', { timeout: 30000 });
    const fragments = new Map();
    page.on('response', response => {
      const url = new URL(response.url());
      const match = url.pathname.match(/\/models\/([^/]+)\/fragment$/);
      if (match && url.searchParams.get('version')) fragments.set(decodeURIComponent(match[1]), response.status());
    });
    await page.goto(`http://127.0.0.1:${vitePort}/AssetManagement/`);
    await expect(page.locator('#model-status')).toContainText('building ready', { timeout: 60000 });
    await expect(page.locator('#viewer canvas')).toBeVisible();
    const selections = []; const pickerEvents = [];
    page.on('console', async message => {
      if (message.text().startsWith('[FOBE picker]')) {
        const detail = await message.args()[1]?.jsonValue().catch(() => null);
        if (detail) pickerEvents.push(detail);
        if (detail?.event === 'locate-success') selections.push(detail);
      }
    });
    for (const key of ['building', 'black-room', 'white-room', 'research-room', 'foyer']) {
      if (key !== 'building') {
        await page.locator('#model-select').evaluate((el, value) => { el.value = value; el.dispatchEvent(new Event('change', { bubbles: true })); }, key);
        await expect(page.locator('#model-status')).toContainText(`${key} ready`, { timeout: 60000 });
        await expect(page.locator('#active-model')).toHaveText(key);
        await expect(page.locator('#selected-element')).toHaveText('Select an element or mapped item to focus it');
      }
      const canvas = page.locator('#viewer canvas'); const bounds = await canvas.boundingBox();
      for (const [x, y] of [[.5,.5],[.4,.5],[.6,.5],[.5,.4],[.5,.6],[.445,.2],[.53,.2],[.445,.65],[.53,.65]]) {
        const priorEvents = pickerEvents.length;
        await canvas.click({ position: { x: bounds.width * x, y: bounds.height * y } });
        await expect.poll(() => pickerEvents.slice(priorEvents).some(event => event.activeModelId === key && event.event === 'raycast-result'), { timeout: 30000 }).toBe(true);
        if (pickerEvents.slice(priorEvents).some(event => event.activeModelId === key && event.event === 'raycast-result' && event.hit)) {
          await expect.poll(() => selections.some(event => event.activeModelId === key), { timeout: 30000 }).toBe(true);
          break;
        }
      }
      if (!selections.some(event => event.activeModelId === key)) await page.screenshot({ path: test.info().outputPath(`${key}-selection-failure.png`) });
      expect(selections.some(event => event.activeModelId === key), `No renderable element was picked in ${key}: ${JSON.stringify(pickerEvents.filter(event => event.activeModelId === key).slice(-15))}`).toBe(true);
      await expect(page.locator('#selected-element')).toContainText('Selected IFC GlobalId:', { timeout: 30000 });
      await expect.poll(async () => {
        const caption = (await page.locator('#selected-element').innerText()).replace('Selected IFC GlobalId:', '').trim();
        const inspector = await page.locator('#asset-selection code').first().innerText().catch(() => '');
        return Boolean(caption && caption === inspector);
      }, { timeout: 30000 }).toBe(true);
      const selected = await page.locator('#asset-selection code').first().innerText();
      const indexed = await page.evaluate(async ({ revision, key, selected }) => (await (await fetch(`/api/ifc/revisions/${revision}/models/${key}`)).json()).elements.some(element => element.identity.globalId === selected), { revision: results.active.revision, key, selected });
      expect(indexed, `Picked GlobalId is absent from ${key}`).toBe(true);
      if (key === 'building') {
        const matches = await page.evaluate(async ({ revision, selected }) => {
          const active = await (await fetch('/api/ifc/revisions/active')).json();
          const models = active.models.filter(model => model.modelKey !== 'building');
          const indexes = await Promise.all(models.map(async model => (await (await fetch(`/api/ifc/revisions/${revision}/models/${encodeURIComponent(model.modelKey)}`)).json())));
          return indexes.flatMap(index => index.elements.filter(element => element.identity.globalId === selected).map(element => element.identity.modelKey));
        }, { revision: results.active.revision, selected });
        if (matches.length !== 1) await expect(page.getByRole('button', { name: 'Map this element' })).toHaveCount(0);
      }
      if (key !== 'building') {
        const navigate = page.getByRole('button', { name: 'Map this element' });
        await expect(navigate).toBeVisible({ timeout: 30000 });
        await navigate.click(); await page.waitForURL('**/asset-mapping.html?*');
        const url = new URL(page.url());
        expect(url.searchParams.get('model_key')).toBe(key);
        expect(url.searchParams.get('ifc_global_id')).toBe(selected);
        await page.goBack(); await expect(page.locator('#model-status')).toContainText('building ready', { timeout: 60000 });
      }
    }
    for (const key of ['building', 'black-room', 'white-room', 'research-room', 'foyer']) expect(fragments.get(key)).toBe(200);
    await page.route('**/api/ifc/revisions/active', route => route.fulfill({ status: 503, json: { detail: 'Injected isolated failure' } }), { times: 1 });
    await page.evaluate(() => window.dispatchEvent(new PageTransitionEvent('pageshow', { persisted: true })));
    await expect(page.locator('#model-status')).toContainText('IFC inventory is out of date', { timeout: 30000 });
    await expect(page.locator('#viewer canvas')).toBeVisible();
    await page.evaluate(() => window.dispatchEvent(new PageTransitionEvent('pageshow', { persisted: true })));
    await expect(page.locator('#model-status')).toContainText('IFC inventory reloaded', { timeout: 30000 });
    if (syncSource) {
      const activeModelBefore = await page.locator('#active-model').innerText();
      const before = await (await fetch(`http://127.0.0.1:${apiPort}/ifc/revisions/active`)).json();
      const black = await (await fetch(`http://127.0.0.1:${apiPort}/ifc/revisions/${before.revision}/models/black-room`)).json();
      const editAgain = 'import ifcopenshell,sys; f=ifcopenshell.open(sys.argv[1]); f.by_guid(sys.argv[2]).Description="Isolated viewer revision test"; f.write(sys.argv[1])';
      const python = path.join(root, '.venv/Scripts/python.exe');
      const editResult = spawnSync(python, ['-c', editAgain, path.join(syncSource, 'black-room.ifc'), black.elements[0].identity.globalId], { cwd: root, env, encoding: 'utf8' });
      if (editResult.status !== 0) throw Error(`Unable to modify copied viewer source: ${editResult.stderr}`);
      const updated = spawnSync(python, ['-c', 'from ifc_sync import IfcSynchronizer; import sys; IfcSynchronizer(sys.argv[1],sys.argv[2]).synchronize()', db, syncSource], { cwd: path.join(root, 'FOBE-API'), env, encoding: 'utf8' });
      if (updated.status !== 0) throw Error(`Unable to synchronize copied viewer source: ${updated.stderr}`);
      const after = await (await fetch(`http://127.0.0.1:${apiPort}/ifc/revisions/active`)).json();
      expect(after.revision).not.toBe(before.revision);
      await page.evaluate(() => window.dispatchEvent(new PageTransitionEvent('pageshow', { persisted: true })));
      await expect.poll(() => requests.some(url => url.includes(`/api/ifc/revisions/${after.revision}/models/`)), { timeout: 30000 }).toBe(true);
      await expect(page.locator('#viewer canvas')).toBeVisible();
      await expect(page.locator('#active-model')).toHaveText(activeModelBefore);
    }
  } finally {
    for (const child of children.reverse()) if (child.pid && child.exitCode === null) spawnSync('taskkill.exe', ['/pid', String(child.pid), '/t', '/f'], { stdio: 'ignore' });
    gateway.closeAllConnections(); await new Promise(resolve => gateway.close(resolve));
    await fsp.rm(temp, { recursive: true, force: true });
  }
});
