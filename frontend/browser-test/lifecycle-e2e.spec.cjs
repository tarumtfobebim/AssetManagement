const { test, expect } = require('@playwright/test');
const fs = require('node:fs');
const fsp = require('node:fs/promises');
const path = require('node:path');
const os = require('node:os');
const net = require('node:net');
const http = require('node:http');
const { spawn, spawnSync } = require('node:child_process');

test.setTimeout(180000);
test.use({ actionTimeout: 30000 });
test('isolated browser, gateway, FastAPI, SQLite and Firestore mapping lifecycle', async ({ page }) => {
  const refreshOutcomes = [];
  page.on('response', async response => {
    if (/\/api\/sync\/refresh\/[a-f0-9]+$/.test(response.url()) && response.ok()) {
      try {
        const job = await response.json();
        if (['COMPLETED', 'PARTIALLY_COMPLETED', 'FAILED'].includes(job.status)) refreshOutcomes.push(job);
      } catch { /* Diagnostics must not affect assertions. */ }
    }
  });
  test.skip(process.env.FOBE_RUN_LIFECYCLE_E2E !== '1', 'Explicit isolated lifecycle opt-in required');
  const root = path.resolve(__dirname, '../..'); const build = process.env.FOBE_BROWSER_STATIC_DIR;
  const sqliteFixture = process.env.FOBE_E2E_IFC_DB;
  if (!sqliteFixture) throw Error('FOBE_E2E_IFC_DB must point to an isolated SQLite fixture');
  test.setTimeout(1800000); // Actual IFC extraction is substantially slower than synthetic fixtures.
  if (!build || !fs.existsSync(path.join(build, 'asset-mapping.html'))) throw Error('An isolated Vite build is required');
  const temp = await fsp.mkdtemp(path.join(os.tmpdir(), 'fobe-isolated-e2e-'));
  const python = path.join(root, '.venv', 'Scripts', 'python.exe');
  const emulatorJar = path.join(process.env.USERPROFILE, '.cache', 'firebase', 'emulators', 'cloud-firestore-emulator-v1.22.0.jar');
  if (!fs.existsSync(emulatorJar)) throw Error('Isolated test requires cached Firestore emulator JAR');
  for (const dir of ['FOBE-API', 'api', 'storage', 'handlers']) await fsp.cp(path.join(root, dir), path.join(temp, dir), { recursive: true, filter: source => !/(__pycache__|[\\/]tests(?:[\\/]|$))/.test(source) });
  if (sqliteFixture) {
    const isolatedApi = path.join(temp, 'FOBE-API', 'main.py');
    const original = await fsp.readFile(isolatedApi, 'utf8');
    const signature = 'def refresh_check(sync_ok, set_stage, ifc_outcome=None):';
    if (!original.includes(signature)) throw Error('Unable to configure isolated comparison failure injection');
    await fsp.writeFile(isolatedApi, original.replace(signature, `${signature}\n    if __import__('os').path.exists(__import__('os').environ['FOBE_TEST_COMPARE_FAILURE']): raise RuntimeError('Injected comparison failure')`));
  }
  await fsp.mkdir(path.join(temp, 'scripts')); await fsp.copyFile(path.join(root, 'scripts', 'room_matching_experiment.py'), path.join(temp, 'scripts', 'room_matching_experiment.py'));
  if (sqliteFixture) await fsp.copyFile(path.join(root, 'scripts', 'generate_ifc_index.py'), path.join(temp, 'scripts', 'generate_ifc_index.py'));
  await fsp.copyFile(path.join(root, 'main.py'), path.join(temp, 'main.py'));
  await fsp.mkdir(path.join(temp, 'data'), { recursive: true });
  const adc = path.join(temp, 'fake-adc.json'); await fsp.writeFile(adc, JSON.stringify({ type: 'authorized_user', client_id: 'test', client_secret: 'test', refresh_token: 'test' }));
  const items = [{ id: 'old-asset', name: 'Original Asset', serial: 'OLD', collections: { total: 0, results: [] } }, { id: 'replacement-asset', name: 'Replacement Asset', serial: 'NEW', collections: { total: 0, results: [] } }];
  if (sqliteFixture) for (const name of ['white', 'research', 'foyer']) items.push(
    { id: `${name}-asset`, name: `${name} fixture`, serial: name.toUpperCase(), collections: { total: 0, results: [] } },
    { id: `${name}-replacement`, name: `${name} replacement`, serial: `${name.toUpperCase()}-NEW`, collections: { total: 0, results: [] } });
  if (sqliteFixture && process.env.FOBE_E2E_BATCH_ONLY) items.push(...['one', 'two'].map(name => ({ id: `batch-${name}`, name: `Batch ${name}`, serial: name, collections: { total: 0, results: [] } })));
  const locations = { 'old-asset': 'Black Box, D108C', 'replacement-asset': 'Black Box, D108C', 'white-asset': 'White Box, D108G', 'research-asset': 'Research Room, D108B', 'foyer-asset': 'Foyer, D108' };
  for (const name of ['white', 'research', 'foyer']) locations[`${name}-replacement`] = locations[`${name}-asset`];
  locations['batch-one'] = 'Black Box, D108C'; locations['batch-two'] = 'Black Box, D108C';
  const collections = [{ id: 'test-collection', name: 'Test Collection' }];
  let sourceItems = structuredClone(items);
  let failItemit = false;
  const itemit = http.createServer((req, res) => { const pathname = new URL(req.url, 'http://localhost').pathname; let data = [];
    if (failItemit) { res.writeHead(503, { 'Content-Type': 'application/json' }); res.end('{"detail":"Injected isolated failure"}'); return; }
    if (pathname === '/v1/items') data = sourceItems;
    else if (pathname === '/v1/item-profiles') data = sourceItems.map(item => ({ ...item, tags: { total: 0, results: [] }, items: { total: 0, results: [] } }));
    else if (pathname === '/v1/information') data = [];
    else if (pathname === '/v1/collections') data = collections;
    else if (pathname === '/v1/collection-profiles') data = [{ id: 'test-collection', items: { total: 0, results: [] } }];
    else if (pathname === '/v1/items/usage/locations') data = sourceItems.map(item => ({ id: item.id, usage: { location: locations[item.id], to: null } }));
    else { res.writeHead(404); res.end(); return; }
    res.writeHead(200, { 'Content-Type': 'application/json' }); res.end(JSON.stringify({ total: data.length, results: data })); });
  const reservePort = async () => { const s = net.createServer(); await new Promise(resolve => s.listen(0, '127.0.0.1', resolve)); const port = s.address().port; await new Promise(resolve => s.close(resolve)); return port; };
  const listen = server => new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
  await listen(itemit);
  const emulatorPort = await reservePort(), apiPort = await reservePort(), gatewayPort = await reservePort();
  const project = 'demo-fobe-lifecycle'; const children = []; let diagnostics = ''; let stage = 'starting emulator';
  const forwarding = http.createServer((req, res) => {
    const allowedOrigin = `http://127.0.0.1:${gatewayPort}`;
    if (req.headers.origin === allowedOrigin) {
      res.setHeader('Access-Control-Allow-Origin', allowedOrigin);
      res.setHeader('Vary', 'Origin');
      if (req.method === 'OPTIONS') {
        res.setHeader('Access-Control-Allow-Methods', 'GET, POST, OPTIONS');
        res.setHeader('Access-Control-Allow-Headers', 'Content-Type, X-IFC-Revision');
        res.writeHead(204); res.end(); return;
      }
    }
    const upstream = http.request({ hostname: '127.0.0.1', port: apiPort, path: req.url.replace(/^\/api(?=\/)/, ''), method: req.method, headers: { ...req.headers, host: `127.0.0.1:${apiPort}` } }, response => { res.writeHead(response.statusCode, response.headers); response.pipe(res); });
    upstream.on('error', () => { res.writeHead(502); res.end(); }); req.pipe(upstream);
  });
  await listen(forwarding);
  const env = { ...process.env, FIRESTORE_EMULATOR_HOST: `127.0.0.1:${emulatorPort}`, FOBE_FIREBASE_PROJECT_ID: project, FOBE_FIREBASE_CREDENTIALS: '', GOOGLE_APPLICATION_CREDENTIALS: adc,
    FOBE_ASSET_DB: path.join(temp, 'data', 'asset_sync.db'), FOBE_API_PORT: String(apiPort),
    FOBE_ENABLE_MAPPING_WRITES: 'true', FOBE_MANUAL_REFRESH_ENABLED: 'true', FOBE_MANUAL_RESOLUTION_ENABLED: 'true',
    ITEMIT_BASE_URL: `http://127.0.0.1:${itemit.address().port}/v1`,
    ITEMIT_API_KEY: 'test', ITEMIT_USER_ID: 'test', ITEMIT_USER_TOKEN: 'test', ITEMIT_WORKSPACE_ID: 'test', ITEMIT_REQUESTS_PER_MINUTE: '100', FOBE_NODE_RED_TARGET: `http://127.0.0.1:${forwarding.address().port}`, VITE_API_BASE_URL: '', NO_PROXY: '127.0.0.1,localhost', no_proxy: '127.0.0.1,localhost', HTTP_PROXY: 'http://127.0.0.1:9', HTTPS_PROXY: 'http://127.0.0.1:9', ALL_PROXY: 'http://127.0.0.1:9' };
  if (sqliteFixture) {
    const isolatedSource = path.join(temp, 'ifc-source'); await fsp.mkdir(isolatedSource);
    for (const name of ['building.ifc', 'black-room.ifc', 'white-room.ifc', 'research-room.ifc', 'foyer.ifc']) await fsp.copyFile(path.join(root, 'ifc-source', name), path.join(isolatedSource, name));
    env.IFC_SOURCE_DIR = isolatedSource; env.FOBE_IFC_SYNC_DB = path.join(temp, 'data', 'ifc_sync.db');
    env.FOBE_FRAGMENT_SOURCE_DIR = path.join(temp, 'fragment-source');
    env.FOBE_FRAGMENT_STORE_DIR = path.join(temp, 'data', 'fragment-store');
    await fsp.cp(path.join(root, 'fragment-source'), env.FOBE_FRAGMENT_SOURCE_DIR, { recursive: true });
    await fsp.copyFile(sqliteFixture, env.FOBE_IFC_SYNC_DB);
    env.FOBE_TEST_COMPARE_FAILURE = path.join(temp, 'fail-comparison');
  }
  if (!temp.startsWith(os.tmpdir()) || !project.startsWith('demo-') || !env.ITEMIT_BASE_URL.startsWith('http://127.0.0.1:')) throw Error('Isolation checks failed');
  const start = (command, args, cwd = temp) => { const child = spawn(command, args, { cwd, env, stdio: ['ignore', 'pipe', 'pipe'] }); for (const stream of [child.stdout, child.stderr]) stream.on('data', data => { diagnostics = (diagnostics + data.toString()).slice(-12000); }); children.push(child); return child; };
  const wait = async (url, timeout = 30000) => { const until = Date.now() + timeout; while (Date.now() < until) { try { const response = await fetch(url); if (response.ok) return; } catch {} await new Promise(resolve => setTimeout(resolve, 150)); } throw Error(`Isolated service unavailable: ${url}`); };
  try {
    start('java', ['-jar', emulatorJar, '--host', '127.0.0.1', '--port', String(emulatorPort), '--project_id', project, '--single_project_mode', 'true']);
    await wait(`http://127.0.0.1:${emulatorPort}/`);
    stage = 'seeding SQLite'; const seed = 'from storage.database import save_initial_baseline; import json; from datetime import datetime,timezone; save_initial_baseline(json.loads(' + JSON.stringify(JSON.stringify(items)) + '), json.loads(' + JSON.stringify(JSON.stringify(collections)) + '), json.loads(' + JSON.stringify(JSON.stringify(locations)) + '), run_started_at=datetime.now(timezone.utc).isoformat())';
    const seeded = spawnSync(python, ['-c', seed], { cwd: temp, env, encoding: 'utf8' }); if (seeded.status !== 0) throw Error(`Isolated SQLite seed failed: ${seeded.stderr}`);
    stage = 'starting FastAPI'; start(python, ['-m', 'uvicorn', 'main:app', '--app-dir', path.join(temp, 'FOBE-API'), '--host', '127.0.0.1', '--port', String(apiPort)]);
    await wait(`http://127.0.0.1:${apiPort}/health`);
    stage = 'starting Vite'; start(process.execPath, [path.join(root, 'node_modules/vite/bin/vite.js'), '--config', path.join(root, 'vite.config.js'), '--host', '127.0.0.1', '--port', String(gatewayPort), '--strictPort'], root); await wait(`http://127.0.0.1:${gatewayPort}/AssetManagement/`);
    stage = 'creating mapping';
    await page.goto(`http://127.0.0.1:${gatewayPort}/AssetManagement/asset-mapping.html`);
    const modelKey = 'black-room';
    if (sqliteFixture && process.env.FOBE_E2E_BATCH_ONLY) {
      stage = 'confirming an actual SQLite-backed batch';
      await expect(page.locator(`#model option[value="${modelKey}"]`)).toHaveCount(1, { timeout: 30000 });
      await page.locator('#model').selectOption(modelKey, { force: true });
      await page.locator('#batch-mode').click();
      const rows = page.locator('#ifc-list .list-row');
      await rows.nth(0).locator('input[type=checkbox]').check(); await rows.nth(1).locator('input[type=checkbox]').check();
      for (const name of ['one', 'two']) {
        await page.locator('#asset-list .list-row').filter({ hasText: `Batch ${name}` }).click();
        await expect(page.locator('#assign')).toBeEnabled(); await page.locator('#assign').click();
      }
      await expect(page.locator('#batch-progress')).toHaveText('2 of 2 assigned');
      await page.locator('#confirm').click();
      await expect(page.locator('#message')).toContainText('2 mapping', { timeout: 30000 });
      const docs = await fetch(`http://127.0.0.1:${emulatorPort}/v1/projects/${project}/databases/(default)/documents/ifc_item_mappings`).then(r => r.json());
      const reservations = await fetch(`http://127.0.0.1:${emulatorPort}/v1/projects/${project}/databases/(default)/documents/ifc_item_mapping_assignments`).then(r => r.json());
      expect(docs.documents).toHaveLength(2); expect(reservations.documents).toHaveLength(2);
      const serialized = JSON.stringify(docs); expect(serialized).toContain('batch-one'); expect(serialized).toContain('batch-two');
      return;
    }
    await expect(page.locator(`#model option[value="${modelKey}"]`)).toHaveCount(1, { timeout: sqliteFixture ? 30000 : 5000 }); await page.locator('#model').evaluate((el, key) => { el.value = key; el.dispatchEvent(new Event('change', { bubbles: true })); }, modelKey); const selectedName = await page.locator('#ifc-list .list-row').first().locator('strong').innerText(); await page.locator('#ifc-list .list-row').first().click(); await page.locator('#asset-list .list-row').filter({ hasText: 'Original Asset' }).click();
    await expect(page.locator('#confirm')).toBeEnabled(); await page.locator('#confirm').click(); await expect(page.locator('#message')).toContainText('1 mapping confirmed');
    const firestoreUrl = `http://127.0.0.1:${emulatorPort}/v1/projects/${project}/databases/(default)/documents/ifc_item_mappings`;
    const getDocs = async (collectionUrl = firestoreUrl) => { const r = await fetch(collectionUrl); if (!r.ok) throw Error(`Emulator read failed ${r.status}`); return (await r.json()).documents || []; };
    const itemitFields = doc => doc.fields.itemit?.mapValue?.fields;
    const itemId = doc => itemitFields(doc)?.asset_id?.stringValue || doc.fields.itemit_item_id.stringValue;
    const itemSnapshot = doc => itemitFields(doc)?.verified_snapshot?.mapValue?.fields || doc.fields.verified_snapshots.mapValue.fields.itemit.mapValue.fields;
    const ifcSnapshot = doc => doc.fields.ifc?.mapValue?.fields?.verified_snapshot?.mapValue?.fields || doc.fields.verified_snapshots.mapValue.fields.ifc.mapValue.fields;
    const reservationsUrl = `http://127.0.0.1:${emulatorPort}/v1/projects/${project}/databases/(default)/documents/ifc_item_mapping_assignments`;
    const historyUrl = `http://127.0.0.1:${emulatorPort}/v1/projects/${project}/databases/(default)/documents/ifc_item_mapping_history`;
    const refreshAndComplete = async () => {
      const response = page.waitForResponse(r => r.url().endsWith('/api/sync/refresh') && r.request().method() === 'POST');
      await page.getByRole('button', { name: 'Retrieve all data' }).click();
      const accepted = await response; expect(accepted.status()).toBe(202);
      const job = await accepted.json();
      await expect.poll(async () => (await (await fetch(`http://127.0.0.1:${apiPort}/sync/refresh/${job.job_id}`)).json()).status, { timeout: 240000 }).toBe('COMPLETED');
      await expect(page.getByRole('button', { name: 'Retrieve all data' })).toBeEnabled({ timeout: 60000 });
    };
    const resolveDeleted = async (reviewLabel, originalId, replacementName, replacementId, reason) => {
      const pending = await page.evaluate(async () => (await fetch('/api/mappings/pending-verification')).json());
      const change = pending.find(row => row.itemit_item_id === originalId);
      expect(change).toBeTruthy(); expect(change.verification_status).toBe('ITEMIT_DELETED');
      expect(change.mapping_status).toBe('CONFIRMED');
      expect((await getDocs()).map(itemId)).toContain(originalId);
      expect(await getDocs(reservationsUrl)).toHaveLength(1);
      const review = page.locator('.change-review-row').filter({ hasText: reviewLabel });
      await review.click(); await expect(review).toContainText('ItemIT asset deleted');
      await expect(page.getByRole('button', { name: 'Verify changes' })).toHaveCount(0);
      await page.getByRole('button', { name: 'Resolve mapping' }).click();
      await expect(page.locator('#unmap')).toBeEnabled({timeout:30000});
      await expect(page.locator('#confirm')).toBeHidden();
      const historyBefore = (await getDocs(historyUrl)).length;
      const handleDialog = dialog => dialog.type() === 'prompt' ? dialog.accept(reason) : dialog.accept();
      page.on('dialog', handleDialog);
      try { await page.locator('#unmap').click(); await expect(page.getByText(/Mapping removed/)).toBeVisible(); }
      finally { page.off('dialog', handleDialog); }
      expect(await getDocs()).toHaveLength(0); expect(await getDocs(reservationsUrl)).toHaveLength(0);
      const archived = await getDocs(historyUrl); expect(archived).toHaveLength(historyBefore + 1);
      expect(JSON.stringify(archived)).toContain(reason);
      await page.locator('#asset-list .list-row').filter({ hasText: replacementName }).click();
      await expect(page.locator('#confirm')).toBeEnabled(); await page.locator('#confirm').click();
      await expect(page.locator('#message')).toContainText('1 mapping confirmed');
      const replacement = await getDocs(); expect(replacement).toHaveLength(1); expect(itemId(replacement[0])).toBe(replacementId);
      expect(await getDocs(reservationsUrl)).toHaveLength(1);
    };
    const verificationHistory = doc => doc.fields.legacy_fields?.mapValue?.fields?.verification_history || doc.fields.verification_history;
    let docs = await getDocs(); expect(docs).toHaveLength(1); expect(itemSnapshot(docs[0]).name.stringValue).toBe('Original Asset');
    const initialIfcSnapshot = JSON.stringify(ifcSnapshot(docs[0]));
    if (sqliteFixture) {
      stage = 'testing actual Excel and CSV reports';
      const reportPage = await page.context().newPage();
      try {
        await reportPage.goto(`http://127.0.0.1:${gatewayPort}/AssetManagement/`);
        await expect(reportPage.locator('.export-notice')).toHaveCount(1);
        const reportResponse = reportPage.waitForResponse(response => response.url().includes('/api/mapped-assets.csv?') && response.request().method() === 'GET');
        const downloading = reportPage.waitForEvent('download', { timeout: 90000 });
        await reportPage.getByRole('button', { name: 'Export Excel Report' }).click();
        const response = await reportResponse, download = await downloading;
        expect(response.status()).toBe(200);
        expect(response.headers()['content-type']).toContain('spreadsheetml');
        expect(download.suggestedFilename()).toMatch(/\.xlsx$/i);
        const workbook = path.join(temp, 'download.xlsx'); await download.saveAs(workbook);
        const verify = 'from openpyxl import load_workbook; import sys; w=load_workbook(sys.argv[1],read_only=True); assert w.sheetnames==["Summary","Asset Register","Confirmed Mappings","Unmapped IFC","Unmapped itemit","Detected Changes"]; s=w["Confirmed Mappings"]; rows=list(s.values); h={v:i for i,v in enumerate(rows[1])}; assert rows[2][h["IFC Model"]]=="black-room"; assert rows[2][h["itemit Serial Number"]]=="OLD"';
        const checked = spawnSync(python, ['-c', verify, workbook], { cwd: temp, env, encoding: 'utf8' });
        if (checked.status !== 0) throw Error(`Downloaded workbook failed validation: ${checked.stderr}`);
        const csv = await reportPage.evaluate(async () => { const r = await fetch('/api/mapped-assets.csv?report=complete&format=csv'); return { status: r.status, type: r.headers.get('content-type'), disposition: r.headers.get('content-disposition'), text: await r.text() }; });
        expect(csv.status).toBe(200); expect(csv.type).toContain('text/csv'); expect(csv.disposition).toMatch(/\.csv/i);
        expect(csv.text).toContain('black-room'); expect(csv.text).toContain('OLD');
      } finally { await reportPage.close(); }
      stage = 'testing revision preconditions through the browser gateway';
      const reservationsUrl = `http://127.0.0.1:${emulatorPort}/v1/projects/${project}/databases/(default)/documents/ifc_item_mapping_assignments`;
      const initialMapping = JSON.stringify(docs), initialReservations = JSON.stringify(await getDocs(reservationsUrl));
      const revision = (await fetch(`http://127.0.0.1:${apiPort}/ifc/revisions/active`).then(r => r.json())).revision;
      const results = await page.evaluate(async ({ revision, crossOrigin }) => {
        const paths = ['/mappings', '/mappings/verify', '/mappings/establish-baseline', '/mappings/remap', '/mappings/unlink'];
        const outcomes = [];
        for (const route of paths) for (const header of [null, 'f'.repeat(64), revision]) {
          const response = await fetch(`/api${route}`, { method: 'POST', headers: { 'Content-Type': 'application/json', ...(header ? { 'X-IFC-Revision': header } : {}) }, body: '{}' });
          outcomes.push(response.status);
        }
        const cross = await fetch(`${crossOrigin}/api/mappings/verify`, { method: 'POST', headers: { 'Content-Type': 'application/json', 'X-IFC-Revision': revision }, body: '{}' });
        return { outcomes, corsStatus: cross.status };
      }, { revision, crossOrigin: `http://127.0.0.1:${forwarding.address().port}` });
      expect(results.outcomes).toEqual(Array(5).fill([409, 409, 422]).flat());
      expect(results.corsStatus).toBe(422);
      expect(JSON.stringify(await getDocs())).toBe(initialMapping);
      expect(JSON.stringify(await getDocs(reservationsUrl))).toBe(initialReservations);
      stage = 'testing concurrent browser refresh requests';
      const otherContext = await page.context().browser().newContext();
      try {
        const other = await otherContext.newPage();
        await other.goto(`http://127.0.0.1:${gatewayPort}/AssetManagement/asset-mapping.html`);
        await expect(other.locator(`#model option[value="${modelKey}"]`)).toHaveCount(1);
        const starts = [];
        for (const client of [page, other]) client.on('response', response => { if (response.url().endsWith('/api/sync/refresh') && response.request().method() === 'POST') starts.push(response.status()); });
        await Promise.all([page.getByRole('button', { name: 'Retrieve all data' }).click(), other.getByRole('button', { name: 'Retrieve all data' }).click()]);
        await expect.poll(() => starts.length, { timeout: 30000 }).toBe(2);
        expect(starts.sort()).toEqual([202, 409]);
        await expect(page.getByRole('button', { name: 'Retrieve all data' })).toBeEnabled({ timeout: 60000 });
        await expect(other.getByRole('button', { name: 'Retrieve all data' })).toBeEnabled({ timeout: 60000 });
      } finally { await otherContext.close(); }
      stage = 'testing unavailable IFC source and recovery';
      const sourcePath = path.join(env.IFC_SOURCE_DIR, 'black-room.ifc');
      const heldPath = path.join(temp, 'black-room-unavailable.ifc');
      await fsp.rename(sourcePath, heldPath);
      try {
        await page.getByRole('button', { name: 'Retrieve all data' }).click();
        await expect(page.getByText(/Refresh: PARTIALLY COMPLETED/)).toBeVisible({ timeout: 60000 });
        const duringFailure = await getDocs();
        expect(duringFailure).toHaveLength(1);
        expect(JSON.stringify(ifcSnapshot(duringFailure[0]))).toBe(initialIfcSnapshot);
        const pending = await fetch(`http://127.0.0.1:${apiPort}/mappings/pending-verification`).then(r => r.json());
        expect(JSON.stringify(pending)).not.toContain('IFC_DELETED');
      } finally { await fsp.rename(heldPath, sourcePath); }
      await page.getByRole('button', { name: 'Retrieve all data' }).click();
      await expect(page.getByText(/Refresh: COMPLETED/)).toBeVisible({ timeout: 60000 });
      stage = 'testing ItemIT and combined source failure';
      const failedRefresh = async expectedIfc => {
        const started = page.waitForResponse(response => response.url().endsWith('/api/sync/refresh') && response.request().method() === 'POST');
        await page.getByRole('button', { name: 'Retrieve all data' }).click();
        const accepted = await started; expect(accepted.status()).toBe(202);
        const job = await accepted.json();
        let result;
        await expect.poll(async () => { result = await fetch(`http://127.0.0.1:${apiPort}/sync/refresh/${job.job_id}`).then(r => r.json()); return ['FAILED', 'PARTIALLY_COMPLETED', 'COMPLETED'].includes(result.status); }, { timeout: 60000 }).toBe(true);
        expect(result.itemit_outcome.status).toBe('FAILED'); expect(result.ifc_outcome.status).toBe(expectedIfc);
        expect(result.status).not.toBe('COMPLETED');
        await expect(page.getByRole('button', { name: 'Retrieve all data' })).toBeEnabled({ timeout: 30000 });
        expect(JSON.stringify(ifcSnapshot((await getDocs())[0]))).toBe(initialIfcSnapshot);
      };
      failItemit = true;
      try {
        await failedRefresh('UNCHANGED');
        await fsp.rename(sourcePath, heldPath);
        try { await failedRefresh('FAILED'); } finally { await fsp.rename(heldPath, sourcePath); }
      } finally { failItemit = false; }
      await page.getByRole('button', { name: 'Retrieve all data' }).click();
      await expect(page.getByText(/Refresh: COMPLETED/)).toBeVisible({ timeout: 60000 });
      stage = 'testing frontend inventory retrieval failure';
      await page.route('**/api/ifc/revisions/active', route => route.fulfill({ status: 503, json: { detail: 'Injected inventory retrieval failure' } }), { times: 1 });
      await page.getByRole('button', { name: 'Retrieve all data' }).click();
      await expect(page.locator('#index-state')).toContainText('stale', { timeout: 60000 });
      await expect(page.getByRole('button', { name: 'Retrieve all data' })).toBeEnabled({ timeout: 30000 });
      expect(JSON.stringify(ifcSnapshot((await getDocs())[0]))).toBe(initialIfcSnapshot);
      await page.getByRole('button', { name: 'Retrieve all data' }).click();
      await expect(page.getByText(/Refresh: COMPLETED/)).toBeVisible({ timeout: 60000 });
    }
    const reviewName = 'Original Asset';
    let previousRevision;
    if (sqliteFixture) {
      stage = 'creating an existing pending change';
      sourceItems = sourceItems.map(item => item.id === 'old-asset' ? { ...item, serial: 'PENDING-SERIAL' } : item);
      await page.getByRole('button', { name: 'Retrieve all data' }).click();
      await expect(page.getByRole('button', { name: 'Retrieve all data' })).toBeEnabled({ timeout: 60000 });
      await expect(page.getByText(/Refresh: COMPLETED/)).toBeVisible({ timeout: 60000 });
      await expect(page.locator('.change-review-row').filter({ hasText: reviewName })).toBeVisible({ timeout: 30000 });
      stage = 'modifying copied IFC source';
      const active = await fetch(`http://127.0.0.1:${apiPort}/ifc/revisions/active`).then(r => r.json());
      previousRevision = active.revision;
      const index = await fetch(`http://127.0.0.1:${apiPort}/ifc/revisions/${active.revision}/models/${modelKey}`).then(r => r.json());
      const target = index.elements.find(element => element.name === selectedName);
      if (!target) throw Error('Could not find selected source element in the active revision');
      const edit = 'import ifcopenshell,sys; f=ifcopenshell.open(sys.argv[1]); e=f.by_guid(sys.argv[2]); e.Description="Phase 6B actual IFC modification"; f.write(sys.argv[1])';
      const editStarted = Date.now();
      const edited = spawnSync(python, ['-c', edit, path.join(env.IFC_SOURCE_DIR, 'black-room.ifc'), target.identity.globalId], { cwd: temp, env, encoding: 'utf8', timeout: 180000 });
      console.log(`Isolated IFC copy edit took ${Date.now() - editStarted} ms`);
      if (edited.status !== 0) throw Error(`Isolated IFC edit failed: ${edited.stderr}`);
      // A new IFC revision requires a newly converted fragment. Reusing the
      // original would correctly keep the refresh partial due to stale geometry.
      const converter = `import { IfcImporter } from '@thatopen/fragments'; import fs from 'node:fs'; import path from 'node:path';
        const importer = new IfcImporter();
        importer.wasm = {path: path.resolve('node_modules/web-ifc') + path.sep, absolute: true};
        const output = await importer.process({bytes: new Uint8Array(fs.readFileSync(process.argv[1]))});
        fs.writeFileSync(process.argv[2], output);`;
      const converted = spawnSync(process.execPath, ['--input-type=module', '-e', converter, path.join(env.IFC_SOURCE_DIR, 'black-room.ifc'), path.join(env.FOBE_FRAGMENT_SOURCE_DIR, 'black-room.frag')], { cwd: root, env, encoding: 'utf8', timeout: 240000 });
      if (converted.status !== 0) throw Error(`Isolated fragment conversion failed: ${converted.stderr}`);
      stage = 'injecting comparison failure after IFC activation';
      const pendingBefore = JSON.stringify((await getDocs())[0]);
      await fsp.writeFile(env.FOBE_TEST_COMPARE_FAILURE, 'fail');
      try {
        const responsePromise = page.waitForResponse(response => response.url().endsWith('/api/sync/refresh') && response.request().method() === 'POST');
        await page.getByRole('button', { name: 'Retrieve all data' }).click();
        const accepted = await responsePromise; const job = await accepted.json(); let result;
        let lastStatus;
        await expect.poll(async () => {
          result = await fetch(`http://127.0.0.1:${apiPort}/sync/refresh/${job.job_id}`).then(r => r.json());
          if (result.status !== lastStatus) { console.log(`IFC recovery job: ${result.status}`); lastStatus = result.status; }
          return result.status;
        }, { timeout: 240000 }).toBe('FAILED');
        expect(result.ifc_outcome.status).toBe('SUCCESS'); expect(result.comparison_outcome).toBe('FAILED');
        expect(result.ifc_outcome.revision).not.toBe(previousRevision);
        expect((await fetch(`http://127.0.0.1:${apiPort}/ifc/revisions/active`).then(r => r.json())).revision).toBe(result.ifc_outcome.revision);
        expect(JSON.stringify((await getDocs())[0])).toBe(pendingBefore);
        await expect(page.getByRole('button', { name: 'Retrieve all data' })).toBeEnabled({ timeout: 30000 });
      } finally { await fsp.rm(env.FOBE_TEST_COMPARE_FAILURE, { force: true }); }
      stage = 'injecting partial model retrieval failure';
      const beforeList = await page.locator('#ifc-list').innerText();
      await page.route('**/api/ifc/revisions/*/models/foyer', route => route.fulfill({ status: 503, json: { detail: 'Injected model retrieval failure' } }), { times: 1 });
      await page.getByRole('button', { name: 'Retrieve all data' }).click();
      await expect(page.locator('#index-state')).toContainText('stale', { timeout: 60000 });
      await expect(page.getByRole('button', { name: 'Retrieve all data' })).toBeEnabled({ timeout: 30000 });
      expect(await page.locator('#ifc-list').innerText()).toBe(beforeList);
      const staleWrite = await page.evaluate(async old => (await fetch('/api/mappings', { method: 'POST', headers: { 'Content-Type': 'application/json', 'X-IFC-Revision': old }, body: '{}' })).status, previousRevision);
      expect(staleWrite).toBe(409);
    }
    stage = 'detecting serial modification'; sourceItems = sourceItems.map(item => item.id === 'old-asset' ? { ...item, serial: 'UPDATED-SERIAL' } : item);
    const serialRefresh = page.waitForResponse(response => response.url().endsWith('/api/sync/refresh') && response.request().method() === 'POST');
    await page.getByRole('button', { name: 'Retrieve all data' }).click();
    const serialJob = await (await serialRefresh).json();
    await expect.poll(async () => (await (await fetch(`http://127.0.0.1:${apiPort}/sync/refresh/${serialJob.job_id}`)).json()).status, { timeout: 240000 }).toBe('COMPLETED');
    await expect(page.getByRole('button', { name: 'Retrieve all data' })).toBeEnabled({ timeout: 60000 });
    await page.locator('.change-review-row').filter({ hasText: reviewName }).click();
    await expect(page.locator('.change-review-table')).toContainText('OLD'); await expect(page.locator('.change-review-table')).toContainText('UPDATED-SERIAL');
    if (sqliteFixture) await expect(page.locator('.change-review-table')).toContainText('Phase 6B actual IFC modification');
    docs = await getDocs(); expect(itemId(docs[0])).toBe('old-asset');
    if (sqliteFixture) expect(JSON.stringify(ifcSnapshot(docs[0]))).toBe(initialIfcSnapshot);
    await page.getByRole('button', { name: 'Review later' }).click(); await expect(page.getByText('Review saved for later.')).toBeVisible();
    await refreshAndComplete();
    await page.locator('.change-review-row').filter({ hasText: reviewName }).click();
    page.once('dialog', dialog => dialog.accept()); await page.getByRole('button', { name: 'Verify changes' }).click();
    await expect(page.getByText('Verification saved. The mapping relationship is unchanged.')).toBeVisible();
    docs = await getDocs(); expect(itemSnapshot(docs[0]).serial.stringValue).toBe('UPDATED-SERIAL');
    if (sqliteFixture) expect(JSON.stringify(ifcSnapshot(docs[0]))).toContain('Phase 6B actual IFC modification');
    expect(itemId(docs[0])).toBe('old-asset'); expect(verificationHistory(docs[0]).arrayValue.values.length).toBeGreaterThan(0);
    stage = 'detecting deletion'; sourceItems = sourceItems.filter(item => item.id !== 'old-asset');
    await refreshAndComplete();
    await resolveDeleted(reviewName, 'old-asset', 'Replacement Asset', 'replacement-asset', 'Fixture item removed');
    const history = await getDocs(historyUrl); expect(history).toHaveLength(1);
    expect(JSON.stringify(history[0])).toContain('UPDATED-SERIAL');
    const apiHistory = await page.evaluate(async () => (await fetch('/api/mappings/history')).json()); expect(JSON.stringify(apiHistory)).toContain('Fixture item removed');
    await page.reload(); await expect(page.getByRole('heading', { name: 'Mapping review' })).toBeVisible();
    stage = 'unmapping replacement';
    await page.locator('#model').selectOption(modelKey, { force: true });
    await page.locator('#ifc-list .list-row').filter({ hasText: selectedName }).first().click();
    await expect(page.locator('#unmap')).toBeEnabled();
    const cleanupDialog = dialog => dialog.type() === 'prompt' ? dialog.accept('Isolated lifecycle cleanup') : dialog.accept();
    page.on('dialog', cleanupDialog);
    await page.locator('#unmap').click();
    await expect(page.getByText(/Mapping removed/)).toBeVisible();
    page.off('dialog', cleanupDialog);
    expect(await getDocs()).toHaveLength(0);
    expect(await getDocs(`http://127.0.0.1:${emulatorPort}/v1/projects/${project}/databases/(default)/documents/ifc_item_mapping_assignments`)).toHaveLength(0);
    expect(await getDocs(`http://127.0.0.1:${emulatorPort}/v1/projects/${project}/databases/(default)/documents/ifc_item_mapping_history`)).toHaveLength(2);
    if (sqliteFixture) {
      for (const [room, asset] of [['white-room', 'white'], ['research-room', 'research'], ['foyer', 'foyer']]) {
        stage = `mapping and unmapping ${room}`;
        await page.locator('#model').selectOption(room, { force: true });
        const roomElementName = await page.locator('#ifc-list .list-row').first().locator('strong').innerText();
        await page.locator('#ifc-list .list-row').first().click();
        await expect(page.locator('#asset-list .list-row').filter({ hasText: `${asset} fixture` })).toBeVisible();
        await page.locator('#asset-list .list-row').filter({ hasText: `${asset} fixture` }).click();
        await expect(page.locator('#confirm')).toBeEnabled(); await page.locator('#confirm').click();
        await expect(page.locator('#message')).toContainText('1 mapping confirmed');
        docs = await getDocs(); expect(docs).toHaveLength(1); expect(itemId(docs[0])).toBe(`${asset}-asset`);
        const verifiedBefore = JSON.stringify(ifcSnapshot(docs[0]));
        const active = await fetch(`http://127.0.0.1:${apiPort}/ifc/revisions/active`).then(r => r.json());
        const index = await fetch(`http://127.0.0.1:${apiPort}/ifc/revisions/${active.revision}/models/${room}`).then(r => r.json());
        const target = index.elements.find(element => element.name === roomElementName);
        if (!target) throw Error(`Selected ${room} element is missing from the active index`);
        const description = `Phase 6C ${room} modification`;
        const edit = 'import ifcopenshell,sys; f=ifcopenshell.open(sys.argv[1]); e=f.by_guid(sys.argv[2]); e.Description=sys.argv[3]; f.write(sys.argv[1])';
        const edited = spawnSync(python, ['-c', edit, path.join(env.IFC_SOURCE_DIR, `${room}.ifc`), target.identity.globalId, description], { cwd: temp, env, encoding: 'utf8' });
        if (edited.status !== 0) throw Error(`Isolated ${room} IFC edit failed: ${edited.stderr}`);
        const converter = `import { IfcImporter } from '@thatopen/fragments'; import fs from 'node:fs'; import path from 'node:path'; const importer = new IfcImporter(); importer.wasm = {path: path.resolve('node_modules/web-ifc') + path.sep, absolute: true}; fs.writeFileSync(process.argv[2], await importer.process({bytes:new Uint8Array(fs.readFileSync(process.argv[1]))}));`;
        const converted = spawnSync(process.execPath, ['--input-type=module', '-e', converter, path.join(env.IFC_SOURCE_DIR, `${room}.ifc`), path.join(env.FOBE_FRAGMENT_SOURCE_DIR, `${room}.frag`)], { cwd: root, env, encoding: 'utf8', timeout: 240000 });
        if (converted.status !== 0) throw Error(`Isolated ${room} fragment conversion failed: ${converted.stderr}`);
        await refreshAndComplete();
        await page.locator('.change-review-row').filter({ hasText: `${asset} fixture` }).click();
        await expect(page.locator('.change-review-table')).toContainText(description);
        expect(JSON.stringify(ifcSnapshot((await getDocs())[0]))).toBe(verifiedBefore);
        page.once('dialog', dialog => dialog.accept());
        await page.getByRole('button', { name: 'Verify changes' }).click();
        await expect(page.getByText('Verification saved. The mapping relationship is unchanged.')).toBeVisible();
        expect(JSON.stringify(ifcSnapshot((await getDocs())[0]))).toContain(description);
        sourceItems = sourceItems.filter(item => item.id !== `${asset}-asset`);
        await refreshAndComplete();
        await resolveDeleted(`${asset} fixture`, `${asset}-asset`, `${asset} replacement`, `${asset}-replacement`, 'Isolated replacement');
        await page.getByRole('button', { name: /Mapping Review/i }).first().click();
        await page.locator('#ifc-list .list-row').filter({ hasText: roomElementName }).first().click();
        await expect(page.locator('#unmap')).toBeEnabled(); page.on('dialog', cleanupDialog); await page.locator('#unmap').click();
        await expect(page.getByText(/Mapping removed/)).toBeVisible();
        page.off('dialog', cleanupDialog);
        expect(await getDocs()).toHaveLength(0);
        expect(await getDocs(`http://127.0.0.1:${emulatorPort}/v1/projects/${project}/databases/(default)/documents/ifc_item_mapping_assignments`)).toHaveLength(0);
      }
    }
  } catch (error) {
    throw Error(`Lifecycle test failed during ${stage}: ${error.message}\nRefresh outcomes:\n${JSON.stringify(refreshOutcomes)}\nIsolated service output:\n${diagnostics}`);
  } finally {
    for (const child of children.reverse()) if (child.pid) spawnSync('taskkill.exe', ['/pid', String(child.pid), '/t', '/f'], { stdio: 'ignore' });
    itemit.closeAllConnections(); forwarding.closeAllConnections();
    await Promise.all([new Promise(resolve => itemit.close(resolve)), new Promise(resolve => forwarding.close(resolve))]);
  }
});
