const { test, expect, chromium } = require('@playwright/test');
const { spawn, spawnSync } = require('node:child_process');
const net = require('node:net');
const fs = require('node:fs');
const path = require('node:path');
const os = require('node:os');

let server, base, ifcFixture, ifcTemp;
const fixtureRooms = { rooms: [
  { modelKey: 'black', displayName: 'Black', locations: ['Black Box, D108C', 'D108C, Black Box', 'BIM Centre, D108C, Black Box'] },
  { modelKey: 'white', displayName: 'White', locations: ['White Box, D108G', 'D108G, White Box', 'BIM Centre, D108G, White Box'] },
  { modelKey: 'research', displayName: 'Research', locations: ['Research Room, D108B', 'Research Room, D108B, BIM Centre'] },
  { modelKey: 'foyer', displayName: 'Foyer', locations: ['Foyer, D108', 'D108, Foyer', 'BIM Centre, D108, Foyer'] }
] };
test.beforeAll(async () => {
  const root = path.resolve(__dirname, '../..');
  ifcTemp = fs.mkdtempSync(path.join(os.tmpdir(), 'fobe-change-review-'));
  const script = `import sqlite3,sys,json\nsys.path.insert(0,sys.argv[1]+'/FOBE-API')\nfrom ifc_sync import IfcInventory\ns=sqlite3.connect('file:'+sys.argv[1].replace(chr(92),'/')+'/data/ifc_sync.db?mode=ro',uri=True);d=sqlite3.connect(sys.argv[2]);s.backup(d);d.close();s.close()\ni=IfcInventory(sys.argv[2]);r=i.active_revision();models=i.models(r);print(json.dumps({'revision':r,'models':models,'indexes':{m['model_key']:i.index(m['model_key'],r) for m in models}}))`;
  const copied = spawnSync(path.join(root, '.venv/Scripts/python.exe'), ['-c', script, root, path.join(ifcTemp, 'ifc.db')], { encoding: 'utf8', maxBuffer: 30 * 1024 * 1024 });
  if (copied.status !== 0) throw new Error(`Unable to prepare isolated IFC inventory: ${copied.stderr}`);
  const raw = JSON.parse(copied.stdout), names = { 'black-room': 'black', 'white-room': 'white', 'research-room': 'research' };
  const indexes = Object.fromEntries(Object.entries(raw.indexes).map(([original, index]) => {
    const key = names[original] || original;
    return [key, { ...index, modelKey: key, sourceFile: `${key}.ifc`, elements: index.elements.map(element => ({ ...element, identity: { ...element.identity, modelKey: key } })) }];
  }));
  const models = raw.models.map(model => ({ modelKey: names[model.model_key] || model.model_key, sourceFile: `${names[model.model_key] || model.model_key}.ifc`, sourceSha256: model.source_sha256, elementCount: model.element_count }));
  models.sort((a, b) => Number(b.modelKey === 'foyer') - Number(a.modelKey === 'foyer'));
  ifcFixture = { revision: raw.revision, indexes, models };
  const socket = net.createServer(); await new Promise(resolve => socket.listen(0, '127.0.0.1', resolve));
  const port = socket.address().port; await new Promise(resolve => socket.close(resolve));
  base = `http://127.0.0.1:${port}/AssetManagement/`;
  server = spawn(process.execPath, ['node_modules/vite/bin/vite.js', '--host', '127.0.0.1', '--port', String(port), '--strictPort'], { cwd: path.resolve(__dirname, '../..'), stdio: 'ignore' });
  for (let i = 0; i < 100; i++) { try { if ((await fetch(base)).ok) return; } catch {} await new Promise(resolve => setTimeout(resolve, 100)); }
  throw new Error('Isolated Vite server did not start');
});
test.afterAll(async () => { if (server && !server.killed) server.kill(); if (ifcTemp) fs.rmSync(ifcTemp, { recursive: true, force: true }); });

async function installMocks(page, internal, options = {}) {
  const record = { model_key: 'black', ifc_global_id: 'fixture-guid', itemit_item_id: 'fixture-asset', mapping_status: 'CONFIRMED', is_mapped: true, display_name: '  Fixture: Display  ', display_name_source: 'CUSTOM', mapping_lifecycle_id: 'fixture-life', verification_version: 2, verification_status: 'PENDING_VERIFICATION', source_revision: 'a'.repeat(64), verified_snapshots: { ifc: { ifc_name: 'Old' }, itemit: { name: 'Asset' } }, detected_sources: { ifc: { ifc_name: 'New' }, itemit: { name: 'Asset', current_location: 'D108C, Black Box' } }, detected_changes: [{ source: 'ifc', field: 'ifc_name', previous: 'Old', latest: 'New', type: 'MODIFIED' }] };
  let rows = options.noPending ? [] : options.twoBaselines ? [0, 1].map(n => ({ ...record, ifc_global_id: `baseline-${n}`, display_name: `Baseline ${n + 1}`, verification_status: 'BASELINE_REQUIRED', verified_snapshots: null, detected_changes: [], detected_sources: { ifc: { ifc_name: `Desk ${n + 1}` }, itemit: { name: `Current asset ${n + 1}`, serial: 'LATEST' } } })) : [{ ...record, ...(options.record || {}) }], verifications = 0, created = [], resolutions = [], edited = null, selectedMapping = null, refreshed = false, refreshStarts = 0, pendingReads = 0;
  let releaseWait, baselined = false; const waitForSync = new Promise(resolve => { releaseWait = resolve; });
  await page.route('**/internal-access.json', route => route.fulfill({ status: internal ? 200 : 404, contentType: 'application/json', body: internal ? '{"mode":"internal"}' : '{}' }));
  await page.route('**/api/**', async route => {
    const url = new URL(route.request().url()); const pathname = url.pathname.replace(/^\/api/, '');
    let result = [];
    if (pathname === '/ifc/revisions/active') result = { revision: ifcFixture.revision, models: ifcFixture.models, lastSuccessfulSync: '2026-01-01T00:00:00Z' };
    else if (/^\/ifc\/revisions\/[^/]+\/models\/[^/]+$/.test(pathname)) result = ifcFixture.indexes[decodeURIComponent(pathname.split('/').pop())];
    else if (pathname === '/rooms') result = fixtureRooms;
    else if (pathname === '/mappings/verification-capability') { if (options.missingCapability) { await route.fulfill({ status: 404, contentType: 'text/html', body: 'Not found' }); return; } result = { can_read: internal, can_verify: internal }; }
    else if (pathname === '/mappings/resolution-capability') result = { can_read_history: Boolean(options.resolution), can_unlink: Boolean(options.resolution), can_remap: Boolean(options.resolution) };
    else if (pathname === '/mappings/history') result = options.historyRecords || [];
    else if (pathname === '/mappings/management') result = { model_key: url.searchParams.get('model_key'), ifc_global_id: url.searchParams.get('ifc_global_id'), itemit_item_id: 'fixture-asset', baseline_required: Boolean(options.baseline) && !baselined, current_sources: { ifc: { ifc_name: 'Current IFC' }, itemit: { name: 'Current asset' } }, available: { ifc: true, itemit: true }, current_revision: 'a'.repeat(64), source_revision: null, verification_version: 0, mapping_lifecycle_id: 'fixture-life' };
    else if (pathname === '/mappings/establish-baseline') { rows = []; baselined = true; result = { verification_status: 'VERIFIED' }; }
    else if (pathname === '/mappings/pending-verification') { pendingReads++; result = rows; }
    else if (pathname === '/changes/unmapped') result = options.unmappedChanges || [];
    else if (pathname === '/sync/refresh-capability') result = { available: options.refresh !== false };
    else if (pathname === '/sync/refresh') { refreshed = true; refreshStarts++; result = { job_id: 'fixture-job', status: options.waiting ? 'WAITING_FOR_SYNC' : options.refreshFail ? 'FAILED' : 'COMPLETED', last_successful_itemit_sync: '2026-01-01', last_successful_ifc_retrieval: '2026-01-01', summary: { requiring_review: rows.length, modified: rows.length, deleted: 0 }, warnings: [] }; }
    else if (pathname === '/sync/refresh/fixture-job') { await waitForSync; result = { job_id: 'fixture-job', status: 'COMPLETED', summary: { requiring_review: rows.length }, warnings: [] }; }
    else if (pathname === '/health') result = { status: 'ok', last_successful_sync: null };
    else if (pathname === '/assets') result = [...(refreshed && options.deleted ? [] : [{ id: 'fixture-asset', name: 'Asset', type: 'asset', current_location: 'D108, Foyer', serial: refreshed && options.changed ? 'new-serial' : 'serial', is_active: true, collections: [] }]), ...(options.resolution ? [{ id: 'replacement-asset', name: 'Replacement', current_location: options.unmapped ? 'D108, Foyer' : 'D108C, Black Box', is_active: true, collections: [] }] : []), ...(options.extraAssets || [])];
    else if (pathname === '/assets/fixture-asset') { if (refreshed && options.deleted) { await route.fulfill({ status: 404, json: { detail: 'not found' } }); return; } result = { id: 'fixture-asset', name: 'Asset', type: 'asset', current_location: 'D108, Foyer', serial: 'serial', is_active: true, collections: [] }; }
    else if (pathname === '/assets/replacement-asset') result = { id: 'replacement-asset', name: 'Replacement', current_location: options.unmapped ? 'D108, Foyer' : 'D108C, Black Box', is_active: true, collections: [] };
    else if (pathname.startsWith('/assets/') && options.extraAssets?.some(asset => pathname === `/assets/${asset.id}`)) result = options.extraAssets.find(asset => pathname === `/assets/${asset.id}`);
    else if (pathname === '/mappings/status' && options.dynamicMapped) { selectedMapping = { ...record, ...(edited ? { display_name: edited.display_name, display_name_source: 'CUSTOM' } : {}), model_key: url.searchParams.get('model_key'), ifc_global_id: url.searchParams.get('ifc_global_id') }; result = selectedMapping; }
    else if (pathname === '/mappings/status' && options.unmapped) { await route.fulfill({ status: 404, contentType: 'application/json', body: '{"detail":"not found"}' }); return; }
    else if (pathname === '/mappings/display-name' && route.request().method() === 'POST') { edited = route.request().postDataJSON(); result = { ...selectedMapping, display_name: edited.display_name, display_name_source: 'CUSTOM' }; }
    else if (pathname === '/mappings' && route.request().method() === 'POST') { created.push(route.request().postDataJSON()); result = record; }
    else if (pathname === '/mappings/unlink' || pathname === '/mappings/remap') {
      resolutions.push({ path: pathname, payload: route.request().postDataJSON() });
      if (options.resolutionStale) { await route.fulfill({ status: 409, contentType: 'application/json', body: '{"detail":"stale"}' }); return; }
      rows = []; result = { resolution: pathname.endsWith('unlink') ? 'UNLINK' : 'REMAP' };
    }
    else if (pathname === '/mappings') result = options.unmapped ? [] : [record];
    else if (pathname === '/mappings/verify') {
      verifications++;
      if (options.stale) { await route.fulfill({ status: 409, contentType: 'application/json', body: '{"detail":"stale"}' }); return; }
      const payload = route.request().postDataJSON(); rows = rows.filter(row => row.model_key !== payload.model_key || row.ifc_global_id !== payload.ifc_global_id); result = { ...record, verification_status: 'VERIFIED' };
    }
    await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(result) });
  });
  return { count: () => verifications, rows: () => rows, setRows: value => { rows = value; }, created: () => created, edited: () => edited, resolutions: () => resolutions, refreshStarts: () => refreshStarts, pendingReads: () => pendingReads, releaseWait };
}

test('all models show initially and specific models filter both inventories', async ({ page }) => {
  await installMocks(page, true, { unmapped: true, extraAssets: [
    { id: 'black', name: 'Black item', current_location: 'Black Box, D108C', is_active: true },
    { id: 'white', name: 'White item', current_location: 'White Box, D108G', is_active: true },
    { id: 'research', name: 'Research item', current_location: 'Research Room, D108B', is_active: true }
  ] });
  await page.goto(base + 'asset-mapping.html');
  await expect(page.locator('#index-state')).toContainText('4 mapping models');
  await expect(page.locator('#model')).toHaveValue('');
  await expect(page.locator('#asset-list')).toContainText('Asset');
  await expect(page.locator('#asset-list')).toContainText('Black item');
  const allCount = Number((await page.locator('#ifc-count').innerText()).split(' ')[0]);
  await page.locator('#model').selectOption('foyer', { force: true });
  const foyerCount = Number((await page.locator('#ifc-count').innerText()).split(' ')[0]);
  expect(allCount).toBeGreaterThan(foyerCount);
  for (const [key, name] of [['black', 'Black item'], ['white', 'White item'], ['research', 'Research item'], ['foyer', 'Asset']]) {
    await page.locator('#model').selectOption(key, { force: true });
    await expect(page.locator('#asset-list')).toContainText(name);
  }
  await page.locator('#model').evaluate(el => { el.add(new Option('Building Overview', 'building')); el.value = 'building'; el.dispatchEvent(new Event('change', { bubbles: true })); });
  await expect(page.locator('#asset-list')).toContainText('Black item');
  await expect(page.locator('#asset-list')).toContainText('White item');
});

test('automatic room recommendations filter without authorizing mapping', async ({ page }) => {
  await installMocks(page, true, { unmapped: true, extraAssets: [{ id: 'black-auto', name: 'Suggested asset', current_location: 'Black Box, D108C', is_active: true }] });
  await page.route('**/api/rooms', route => route.fulfill({ json: { rooms: [
    { modelKey: 'black', displayName: 'Black', locations: [], recommendedLocations: ['Black Box, D108C'] },
    { modelKey: 'foyer', displayName: 'Foyer', locations: ['Foyer, D108'], recommendedLocations: [] }
  ] } }));
  await page.goto(base + 'asset-mapping.html');
  await expect(page.locator('#index-state')).toContainText('4 mapping models');
  await page.locator('#model').selectOption('black', { force: true });
  await expect(page.locator('#asset-list')).toContainText('Suggested asset');
  await page.locator('#ifc-list .list-row').first().click();
  await page.getByRole('button', { name: /Suggested asset/ }).click();
  await expect(page.locator('#confirm')).toBeDisabled();
});

test('room filtering applies after a delayed registry response', async ({ page }) => {
  await installMocks(page, true, { unmapped: true, extraAssets: [{ id: 'black', name: 'Black item', current_location: 'Black Box, D108C', is_active: true }] });
  let release; const waiting = new Promise(resolve => { release = resolve; });
  await page.route('**/api/rooms', async route => { await waiting; await route.fulfill({ json: fixtureRooms }); });
  await page.goto(base + 'asset-mapping.html');
  release();
  await expect(page.locator('#index-state')).toContainText('4 mapping models');
  await expect(page.locator('#model')).toHaveValue('');
  await expect(page.locator('#asset-list')).toContainText('Asset');
  await expect(page.locator('#asset-list')).toContainText('Black item');
  await page.locator('#model').selectOption('foyer', { force: true });
  await expect(page.locator('#asset-list')).not.toContainText('Black item');
});

test('selected IFC enforces room eligibility independently of location filter', async ({ page }) => {
  await installMocks(page, true, { unmapped: true, extraAssets: [
    { id: 'wrong-room', name: 'Wrong room', current_location: 'D108C, Black Box', is_active: true },
    { id: 'no-room', name: 'Unknown room', is_active: true }
  ] });
  await page.goto(base + 'asset-mapping.html');
  await expect(page.locator('#ifc-list .list-row').first()).toBeVisible({ timeout: 60000 });
  await page.locator('#asset-filter-toggle').click();
  const location = page.locator('#location');
  await page.locator('#model').evaluate(el => { el.add(new Option('Building Overview', 'building')); el.value = 'building'; el.dispatchEvent(new Event('change', { bubbles: true })); });
  await expect(location.locator('..').locator('..')).toBeVisible();
  await location.selectOption('location:D108C, Black Box', { force: true });
  await page.locator('#model').selectOption('foyer', { force: true });
  await page.locator('#ifc-list .list-row').first().click();
  await expect(location.locator('..').locator('..')).toBeHidden();
  await expect(location).toHaveValue('');
  await expect(page.getByRole('heading', { name: 'ItemIT assets' })).toBeVisible();
  await expect(page.getByPlaceholder('Search ItemIT assets...')).toBeVisible();
  const collectionBox = await page.locator('#collection + .searchable-select-trigger').boundingBox();
  const stateBox = await page.locator('#asset-status + .searchable-select-trigger').boundingBox();
  expect(Math.abs(collectionBox.width - stateBox.width)).toBeLessThan(1);
  expect(Math.abs(collectionBox.height - stateBox.height)).toBeLessThan(1);
  await expect(page.locator('#eligible-room-notice')).toHaveCount(0);
  await expect(page.locator('#asset-list')).toContainText('Asset');
  await expect(page.locator('#asset-list')).not.toContainText('Wrong room');
  await expect(page.locator('#asset-list')).not.toContainText('Unknown room');
  await page.locator('#asset-query').fill('not in inventory');
  await expect(page.locator('#asset-list')).toHaveText('No assets match your search or filters.');
  await page.locator('#clear-asset-filters').click();
  await expect(page.locator('#asset-list')).not.toContainText('Wrong room');
  await page.locator('#clear-batch').click();
  await page.locator('#model').selectOption('building', { force: true });
  await expect(location.locator('..').locator('..')).toBeVisible();
});

test('empty eligible room shows a simple message', async ({ page }) => {
  await installMocks(page, true, { unmapped: true });
  await page.route('**/api/assets?*', route => route.fulfill({ json: [] }));
  await page.route('**/api/assets', route => route.fulfill({ json: [] }));
  await page.goto(base + 'asset-mapping.html');
  await expect(page.locator('#ifc-list .list-row').first()).toBeVisible({ timeout: 60000 });
  await page.locator('#ifc-list .list-row').first().click();
  await expect(page.locator('#asset-list')).toHaveText('No available assets in this room.');
});

test('batch retains assignments when switching rooms', async ({ page }) => {
  await installMocks(page, true, { unmapped: true, extraAssets: [{ id: 'black-asset', name: 'Black asset', current_location: 'Black Box, D108C', is_active: true }] });
  await page.goto(base + 'asset-mapping.html');
  await page.locator('#batch-mode').click();
  await page.locator('#ifc-list .list-row').first().locator('input').check();
  await page.locator('#asset-list .list-row').filter({ hasText: 'Asset' }).first().click();
  await page.locator('#assign').click();
  await page.locator('#model').selectOption('black', { force: true });
  await page.locator('#ifc-list .list-row').first().locator('input').check();
  await expect(page.locator('.queue-row')).toHaveCount(2);
  await expect(page.locator('.queue-row').first()).toContainText('Asset');
  await expect(page.locator('#asset-list')).toContainText('Black asset');
  await expect(page.locator('#asset-list')).not.toContainText('serial · D108, Foyer');
  await page.locator('.queue-row').first().locator('.queue-select').click();
  await expect(page.locator('#asset-room')).toContainText('Foyer');
  await expect(page.locator('#asset-list')).not.toContainText('Black asset');
});

test('room mismatch is visible and cannot be verified', async ({ page }) => {
  await installMocks(page, true, { record: { detected_sources: { ifc: { ifc_name: 'Desk' }, itemit: { name: 'Asset', current_location: 'D108G, White Box' } } } });
  await page.goto(base + 'asset-mapping.html');
  await page.locator('#change-review-view').click();
  await page.getByRole('button', { name: /Fixture: Display/ }).click();
  await expect(page.locator('.change-review-warning').filter({ hasText: 'different room' })).toBeVisible();
  await expect(page.getByRole('button', { name: 'Verify changes' })).toHaveCount(0);
  await expect(page.getByRole('button', { name: 'Resolve mapping' })).toBeVisible();
});

test('previously verified mappings with a room mismatch remain manageable', async ({ page }) => {
  await installMocks(page, true, { record: { verification_status: 'VERIFIED', room_issue: 'mismatch', room_current_location: 'White Box, D108G', detected_changes: [] } });
  await page.goto(base + 'asset-mapping.html');
  await page.locator('#change-review-view').click();
  const row = page.getByRole('button', { name: /Fixture: Display/ });
  await expect(row).toContainText('Location mismatch');
  await row.click();
  await expect(page.getByRole('button', { name: 'Resolve mapping' })).toBeVisible();
  await expect(page.getByRole('button', { name: 'Verify changes' })).toHaveCount(0);
});

test('review navigation loads persisted records without starting synchronization and survives reload', async ({ page }) => {
  const fixture = await installMocks(page, true, { unmapped: true });
  await page.goto(base + 'asset-mapping.html');
  await expect(page.getByRole('heading', { name: 'Mapping review' })).toBeVisible();
  await expect(page.locator('#change-review-count')).toHaveText('(1)');
  await page.locator('#ifc-list .list-row').first().click(); await page.locator('#asset-list .list-row').first().click();
  const name = await page.locator('#ifc-card strong').first().innerText();
  await page.locator('#asset-query').fill('Asset');
  const reads = fixture.pendingReads();
  await page.locator('#change-review-view').click();
  await expect(page.getByRole('region', { name: 'Change review' })).toBeVisible();
  await expect.poll(() => fixture.pendingReads()).toBeGreaterThan(reads);
  expect(fixture.refreshStarts()).toBe(0);
  await page.locator('#mapping-review-view').click();
  await expect(page.locator('#ifc-card strong').first()).toHaveText(name);
  await expect(page.locator('#asset-query')).toHaveValue('Asset');
  await page.reload(); await expect(page.locator('#change-review-count')).toHaveText('(1)');
  await page.locator('#change-review-view').click(); await expect(page.locator('.change-review-row')).toHaveCount(1);
});

test('empty change review is available without starting a refresh', async ({ page }) => {
  const fixture = await installMocks(page, true, { noPending: true });
  await page.goto(base + 'asset-mapping.html');
  await expect(page.locator('#change-review-count')).toHaveText('(0)');
  await page.locator('#change-review-view').click();
  await expect(page.getByText('No changes require review at the moment.')).toBeVisible();
  expect(fixture.refreshStarts()).toBe(0);
  await page.locator('#mapping-review-view').click();
  await expect(page.getByRole('heading', { name: 'Mapping review' })).toBeVisible();
});

test('change review exposes no history controls', async ({ page }) => {
  await installMocks(page, true, { noPending: true }); await page.goto(base + 'asset-mapping.html');
  await page.locator('#change-review-view').click();
  await expect(page.getByText("You're up to date")).toBeVisible();
  await expect(page.getByRole('button', { name: /history/i })).toHaveCount(0);
});

test('filtered changes show a filter message, not the up-to-date state', async ({ page }) => {
  await installMocks(page, true);
  await page.goto(base + 'asset-mapping.html');
  await page.locator('#change-review-view').click();
  await page.locator('[data-search]').fill('no such mapping');
  await expect(page.getByText('No matching changes. Try another filter.')).toBeVisible();
  await expect(page.getByText("You're up to date")).toBeHidden();
  await expect(page.locator('.review-panel .panel-kicker')).toBeHidden();
});

test('filter dropdown is accessible, unclipped, keyboard navigable and works with search', async ({ page }, testInfo) => {
  const fixture = await installMocks(page, true);
  const first = fixture.rows()[0];
  fixture.setRows([first, { ...first, ifc_global_id: 'deleted-id', display_name: 'Deleted desk', verification_status: 'IFC_DELETED', detected_changes: [] }]);
  await page.setViewportSize({ width: 1366, height: 768 }); await page.goto(base + 'asset-mapping.html');
  await page.locator('#change-review-view').click();
  const trigger = page.getByRole('button', { name: 'Filter detected changes' });
  await trigger.click();
  const menu = page.locator('.searchable-select-portal'); await expect(menu).toBeVisible();
  await expect(menu.locator('.searchable-select-list')).toHaveCSS('scrollbar-width', 'none');
  expect(await menu.getByRole('option', { name: 'All changes' }).evaluate(el => getComputedStyle(el, '::after').content)).toBe('none');
  await page.screenshot({ path: testInfo.outputPath('change-review-filter.png') });
  const labels = ['All changes', 'Modified properties', 'Deleted assets', 'Data unavailable'];
  await expect(menu.getByRole('option')).toHaveText(labels);
  const bounds = await menu.boundingBox(); expect(bounds.x).toBeGreaterThanOrEqual(0); expect(bounds.y + bounds.height).toBeLessThanOrEqual(768);
  await page.keyboard.press('ArrowDown'); await page.keyboard.press('Enter');
  await expect(page.locator('[data-filter]')).toHaveValue('modified');
  await page.locator('[data-search]').fill('deleted'); await expect(page.getByText('No matching changes. Try another filter.')).toBeVisible();
  await page.locator('[data-search]').fill(''); await trigger.click();
  await menu.getByRole('option', { name: 'Deleted assets' }).click();
  await expect(page.getByRole('button', { name: /Deleted desk/ })).toBeVisible();
  await trigger.click(); await page.keyboard.press('Escape'); await expect(menu).toBeHidden();
  await trigger.click(); await page.locator('#change-review-count').click(); await expect(menu).toBeHidden();
});

test('mapped changes expand inline one at a time and unmapped changes remain hidden', async ({ page }) => {
  const fixture = await installMocks(page, true, { unmappedChanges: [{ source_category: 'itemit', source_identity: 'unmapped-a', source_name: 'Unmapped asset', changed_fields: { serial: { previous: 'before', latest: 'after' } } }] });
  const first = fixture.rows()[0];
  fixture.setRows([first, { ...first, ifc_global_id: 'second-guid', itemit_item_id: 'second-asset', display_name: 'Second mapped item' }]);
  await page.goto(base + 'asset-mapping.html'); await page.locator('#change-review-view').click();
  const cards = page.locator('.change-review-card'); await expect(cards).toHaveCount(2);
  const a = cards.nth(0), b = cards.nth(1);
  await a.locator('button.change-review-row').click();
  await expect(a.locator('.change-review-table')).toBeVisible();
  await expect(a.locator('.review-property-source')).toHaveText('IFC');
  await expect(a.locator('.change-review-row')).toContainText('1 modified property');
  await expect(a).not.toContainText('Source revision');
  await expect(a).not.toContainText('Checked:');
  await expect(a.getByRole('button', { name: 'Verify changes' })).toBeVisible();
  await expect(a.locator('details.mapping-details')).not.toHaveAttribute('open');
  await a.locator('details.mapping-details summary').click();
  await expect(a.locator('details.mapping-details')).toContainText('IFC element name');
  await expect(a.locator('details.mapping-details')).toContainText('itemit asset name');
  await b.locator('button.change-review-row').click();
  await expect(a.locator('.change-review-detail')).toHaveCount(0);
  await expect(b.locator('.change-review-table')).toBeVisible();
  await b.locator('button.change-review-row').click(); await expect(b.locator('.change-review-detail')).toHaveCount(0);
  await expect(page.getByRole('button', { name: /Unmapped asset/ })).toHaveCount(0);
  await a.locator('button.change-review-row').click(); await a.getByRole('button', { name: 'Review later' }).click();
  await expect(a.locator('.change-review-detail')).toHaveCount(0); await expect(cards).toHaveCount(2);
  await expect(page.locator('#change-review-count')).toHaveText('(2)');
});

test('grouped filters show mapped and unmapped modifications, deletions and availability issues', async ({ page }) => {
  const fixture = await installMocks(page, true, { unmappedChanges: [{ source_category: 'itemit', source_identity: 'free', source_name: 'Unmapped change', changed_fields: { serial: { previous: 'old', latest: 'new' } } }] });
  const first = fixture.rows()[0];
  fixture.setRows([
    { ...first, display_name: 'Modified item', detected_changes: [{ source: 'itemit', field: 'serial', type: 'MODIFIED', previous: 'a', latest: 'b' }] },
    ...['IFC_DELETED', 'ITEMIT_DELETED', 'BOTH_DELETED'].map((status, i) => ({ ...first, ifc_global_id: `deleted-${i}`, display_name: `Deleted ${i}`, verification_status: status, detected_changes: [] })),
    { ...first, ifc_global_id: 'unavailable', display_name: 'Unavailable item', verification_status: 'UNABLE_TO_VERIFY', unavailable_sources: ['ifc'], detected_changes: [] },
    { ...first, ifc_global_id: 'restored', display_name: 'Restored item', restored_sources: ['ifc'], detected_changes: [{ source: 'ifc', type: 'RESTORED' }] },
    { ...first, ifc_global_id: 'baseline', display_name: 'Baseline item', verification_status: 'BASELINE_REQUIRED' },
  ]);
  await page.goto(base + 'asset-mapping.html'); await page.locator('#change-review-view').click();
  await expect(page.locator('#change-review-count')).toHaveText('(7)');
  const filter = page.locator('[data-filter]');
  await filter.selectOption('modified');
  await expect(page.getByRole('button', { name: /Modified item/ })).toBeVisible();
  await expect(page.getByRole('button', { name: /Unmapped change/ })).toHaveCount(0);
  await expect(page.getByRole('button', { name: /Restored item/ })).toHaveCount(0);
  await filter.selectOption('deleted');
  for (let i = 0; i < 3; i++) await expect(page.getByRole('button', { name: new RegExp(`Deleted ${i}`) })).toBeVisible();
  await filter.selectOption('unavailable');
  await expect(page.getByRole('button', { name: /Unavailable item/ })).toBeVisible();
  await expect(page.getByRole('button', { name: /Restored item/ })).toBeVisible();
  await expect(page.getByRole('button', { name: /Baseline item/ })).toHaveCount(0);
  await page.locator('[data-search]').fill('restored');
  await expect(page.getByRole('button', { name: /Restored item/ })).toBeVisible();
  await expect(page.getByRole('button', { name: /Unavailable item/ })).toHaveCount(0);
});

test('availability filter distinguishes filtered totals and keeps baseline warnings accessible', async ({ page }) => {
  const fixture = await installMocks(page, true);
  const row = fixture.rows()[0];
  fixture.setRows([{ ...row, display_name: 'Modified desk' }, { ...row, ifc_global_id: 'baseline-warning', display_name: 'Offline desk', verification_status: 'BASELINE_REQUIRED', unavailable_sources: ['ifc'], detected_changes: [] }]);
  await page.goto(base + 'asset-mapping.html'); await page.locator('#change-review-view').click();
  await expect(page.locator('#change-review-count')).toHaveText('(2)');
  await expect(page.locator('[data-notice]')).toHaveText('2 changes to review');
  await page.locator('[data-filter]').selectOption('unavailable');
  await expect(page.locator('[data-notice]')).toHaveText('1 change shown · 2 changes to review');
  await expect(page.getByRole('button', { name: /Offline desk/ })).toBeVisible();
  await expect(page.getByText('No matching changes. Try another filter.')).toHaveCount(0);
  await expect(page.getByRole('heading', { name: 'Mapped assets' })).toBeVisible();
  await expect(page.getByRole('heading', { name: 'Unmapped assets' })).toHaveCount(0);
  await page.locator('[data-search]').fill('no match');
  await expect(page.getByText('No matching changes. Try another filter.')).toBeVisible();
});

test('change review scrolls to its verification actions within the centre panel', async ({ page }) => {
  await page.setViewportSize({ width: 1280, height: 600 });
  await installMocks(page, true);
  await page.goto(base + 'asset-mapping.html');
  await page.locator('#change-review-view').click();
  await page.locator('.change-review-row').first().click();
  const review = page.locator('.change-review-body');
  await expect.poll(() => review.evaluate(el => el.scrollHeight > el.clientHeight)).toBe(true);
  await review.evaluate(el => { el.scrollTop = el.scrollHeight; });
  await expect.poll(() => review.evaluate(el => el.scrollTop)).toBeGreaterThan(0);
  await expect(page.getByRole('button', { name: 'Verify changes' })).toBeInViewport();
});

for (const viewport of [{ width: 1920, height: 1080 }, { width: 1366, height: 768 }]) {
  test(`review layout keeps controls and actions visible at ${viewport.width}x${viewport.height}`, async ({ page }, testInfo) => {
    await page.setViewportSize(viewport);
    const fixture = await installMocks(page, true, { resolution: true, historyRecords: [{ resolution: 'UNLINK', reason: 'Replaced', resolved_at: '2026-01-02T12:30:00Z', original_mapping: { display_name: 'Archived monitor', model_key: 'black', ifc_global_id: 'x'.repeat(160), detected_changes: [{ source: 'itemit', field: 'serial', previous: 'old', latest: 'new' }], verified_snapshots: { ifc: { name: 'Monitor' }, itemit: { serial: 'old' } } } }] });
    fixture.setRows(Array.from({ length: 5 }, (_, index) => ({ model_key: 'black', ifc_global_id: `id-${index}`, itemit_item_id: `asset-${index}`, mapping_status: 'CONFIRMED', display_name: `Long mapped asset ${index}`, verification_status: 'PENDING_VERIFICATION', source_revision: 'a'.repeat(64), detected_sources: { ifc: { name: 'IFC' }, itemit: { name: 'Asset' } }, detected_changes: [{ source: 'itemit', field: 'serial', type: 'MODIFIED', previous: 'old', latest: 'new' }] })));
    await page.goto(base + 'asset-mapping.html'); await page.locator('#change-review-view').click(); await page.locator('.change-review-row').first().click();
    const body = page.locator('.change-review-body'); const toolbar = page.locator('.change-review-toolbar');
    await page.getByRole('button', { name: 'Verify changes' }).scrollIntoViewIfNeeded();
    await expect(page.getByRole('button', { name: 'Verify changes' })).toBeInViewport();
    const bounds = await page.evaluate(() => { const t = document.querySelector('.change-review-toolbar').getBoundingClientRect(), b = document.querySelector('.change-review-body').getBoundingClientRect(); return { toolbarBottom: t.bottom, bodyTop: b.top }; });
    expect(bounds.bodyTop).toBeGreaterThanOrEqual(bounds.toolbarBottom - 1);
    await page.screenshot({ path: testInfo.outputPath(`review-${viewport.width}.png`) });
    await expect(toolbar).toBeVisible();
    await expect(page.getByRole('button', { name: /history/i })).toHaveCount(0);
  });
}

test('refresh updates an open review and returns to mapping when no records remain', async ({ page }) => {
  const fixture = await installMocks(page, true);
  await page.goto(base + 'asset-mapping.html');
  await expect(page.locator('#change-review-count')).toHaveText('(1)');
  await page.locator('#change-review-view').click();
  await expect(page.locator('.change-review-row')).toHaveCount(1);
  await page.getByRole('button', { name: 'Retrieve all data' }).click();
  await expect(page.locator('.change-review-row')).toHaveCount(1);
  await expect(page.getByRole('button', { name: 'Retrieve all data' })).toBeEnabled();
  fixture.setRows([]);
  await page.getByRole('button', { name: 'Retrieve all data' }).click();
  await expect(page.getByRole('heading', { name: 'Mapping review' })).toBeVisible();
  await expect(page.locator('#change-review-count')).toHaveText('(0)');
});

test('change review remains accessible while a manual refresh waits for scheduled sync', async ({ page }) => {
  const fixture = await installMocks(page, true, { waiting: true });
  await page.goto(base + 'asset-mapping.html');
  await page.getByRole('button', { name: 'Retrieve all data' }).click();
  await expect(page.getByText('Waiting for scheduled synchronization')).toBeVisible();
  await expect(page.getByRole('button', { name: 'Retrieve all data' })).toBeDisabled();
  await page.locator('#change-review-view').click();
  await expect(page.locator('.change-review-row')).toHaveCount(1);
  await page.locator('#mapping-review-view').click();
  fixture.releaseWait();
  await expect(page.getByRole('button', { name: 'Retrieve all data' })).toBeEnabled();
  await expect(page.getByRole('heading', { name: 'Mapping review' })).toBeVisible();
  await page.locator('#change-review-view').click();
  await expect(page.getByRole('region', { name: 'Change review' })).toBeVisible();
  expect(fixture.refreshStarts()).toBe(1);
});

test('a late pending-review response cannot replace a newer response', async ({ page }) => {
  await installMocks(page, true);
  await page.goto(base + 'asset-mapping.html');
  await expect(page.locator('#change-review-count')).toHaveText('(1)');
  let reads = 0, release, finished = false; const blocked = new Promise(resolve => { release = resolve; });
  await page.route('**/api/mappings/pending-verification', async route => {
    reads++;
    if (reads === 1) { await blocked; await route.fulfill({ json: [{ model_key: 'black', ifc_global_id: 'old', display_name: 'Old response', verification_status: 'PENDING_VERIFICATION' }] }); finished = true; }
    else await route.fulfill({ json: [{ model_key: 'black', ifc_global_id: 'new', display_name: 'New response', verification_status: 'PENDING_VERIFICATION' }, { model_key: 'black', ifc_global_id: 'new', display_name: 'New response', verification_status: 'PENDING_VERIFICATION' }] });
  });
  await page.locator('#change-review-view').click();
  await expect.poll(() => reads).toBe(1);
  await page.locator('#mapping-review-view').click(); await page.locator('#change-review-view').click();
  await expect(page.getByRole('button', { name: /New response/ })).toBeVisible();
  release();
  await expect.poll(() => finished).toBe(true);
  await expect(page.getByRole('button', { name: /New response/ })).toBeVisible();
  await expect(page.getByRole('button', { name: /Old response/ })).toHaveCount(0);
  await expect(page.locator('#change-review-count')).toHaveText('(1)');
});

test('disabled capability is read-only but mapping navigation remains available', async ({ page }) => {
  await installMocks(page, false);
  await page.goto(base + 'asset-mapping.html');
  await expect(page.getByText('Read-only mode: mapping writes are disabled or the API is unavailable.')).toBeVisible();
  await expect(page.locator('#confirm')).toBeDisabled();
  await page.goto(base);
  await expect(page.locator('a[href="./asset-mapping.html"]')).toBeVisible();
});

test('restored IFC shows clear conditions without a zero-property summary', async ({ page }) => {
  await installMocks(page, true, { record: { restored_sources: ['ifc'], detected_changes: [], detected_sources: { ifc: { ifc_global_id: 'fixture-guid' }, itemit: { id: 'fixture-asset', current_location: 'D108C, Black Box' } } } });
  await page.goto(base + 'asset-mapping.html'); await page.locator('#change-review-view').click();
  const card = page.locator('.change-review-card').first();
  await expect(card).toContainText('IFC element restored');
  await expect(card).not.toContainText('0 modified properties');
  await card.locator('.change-review-row').click();
  await expect(card.locator('.change-review-conditions')).toContainText('Previous condition');
  await expect(card.locator('.change-review-conditions')).toContainText('Deleted');
  await expect(card.locator('.change-review-conditions')).toContainText('Restored');
  await expect(card).toContainText('Original GlobalId matched');
  await expect(card).toContainText('No detected property differences');
  await expect(card).toContainText('Room compatibility valid');
  await expect(card).toContainText('Existing mapping retained');
  await expect(card.locator('.mapping-details')).toContainText('GlobalId comparison');
  await expect(card.locator('.mapping-details')).not.toHaveAttribute('open', '');
  await expect(card.locator('.change-review-row')).not.toContainText('Review:');
  await expect(card.getByRole('button', {name:'Confirm restoration'})).toBeEnabled();
});

test('combined restoration and room mismatch retains property comparisons', async ({ page }) => {
  await installMocks(page, true, { record: { restored_sources:['ifc'], room_issue:'mismatch', detected_changes:[{source:'ifc', field:'ifc_name', type:'MODIFIED', previous:'Before', latest:'After'}], detected_sources:{ifc:{ifc_global_id:'fixture-guid'},itemit:{id:'fixture-asset',current_location:'White Box'}} } });
  await page.goto(base + 'asset-mapping.html'); await page.locator('#change-review-view').click();
  const card = page.locator('.change-review-card').first(); await card.locator('.change-review-row').click();
  await expect(card).toContainText('IFC element restored'); await expect(card).toContainText('Location mismatch');
  await expect(card.locator('.change-review-table')).toContainText('Before'); await expect(card.locator('.change-review-table')).toContainText('After');
  await expect(card.getByRole('button', {name:'Resolve mapping'})).toBeVisible();
  await expect(card.getByRole('button', {name:'Confirm restoration'})).toHaveCount(0);
});

test('property modifications retain the Verify changes action', async ({ page }) => {
  const fixture = await installMocks(page, true);
  await page.goto(base + 'asset-mapping.html');
  await page.locator('#change-review-view').click();
  await page.locator('.change-review-row').first().click();
  await expect(page.getByRole('button', { name: 'Remap IFC element' })).toHaveCount(0);
  page.once('dialog', dialog => dialog.accept());
  await page.getByRole('button', { name: 'Verify changes' }).click();
  await expect.poll(() => fixture.count()).toBe(1);
});

test('deleted IFC directs the exact mapping to Mapping Review without resolving it', async ({ page }) => {
  const fixture = await installMocks(page, true, { resolution: true, record: { verification_status: 'IFC_DELETED' } });
  await page.goto(base + 'asset-mapping.html');
  await page.locator('#change-review-view').click();
  await page.locator('.change-review-row').first().click();
  await expect(page.getByRole('button', { name: 'Verify changes' })).toHaveCount(0);
  await expect(page.getByText('Manual resolution')).toHaveCount(0);
  await expect(page.getByLabel('Resolution reason')).toHaveCount(0);
  await page.getByRole('button', { name: 'Resolve mapping' }).click();
  await expect(page.locator('#mapping-review-view')).toHaveAttribute('aria-pressed', 'true');
  await expect(page.locator('#unmap')).toBeVisible();
  await expect(page.locator('#unmap')).toBeEnabled();
  expect(fixture.resolutions()).toHaveLength(0);
});

test('internal display-name editing preserves whitespace and colons', async ({ page }) => {
  const fixture = await installMocks(page, true, { unmapped: true, dynamicMapped: true });
  await page.goto(base + 'asset-mapping.html');
  await page.locator('#ifc-list .list-row').first().click();
  await page.getByRole('button', { name: 'Edit display name' }).click();
  await page.locator('#display-name-input').fill('  New: name  ');
  await page.getByRole('button', { name: 'Save', exact: true }).click();
  await expect(page.locator('#message')).toContainText('Display name saved.');
  expect(fixture.edited().display_name).toBe('  New: name  ');
});

test('confirmed mapping allows three consecutive display-name edits', async ({ page }) => {
  await installMocks(page, true, { unmapped: true, dynamicMapped: true });
  await page.goto(base + 'asset-mapping.html');
  await page.locator('#ifc-list .list-row').first().click();
  for (const name of ['First name', 'Second name', 'Third name']) {
    await page.getByRole('button', { name: 'Edit display name' }).click();
    await page.locator('#display-name-input').fill(name);
    await page.locator('#save-display-name').click();
    await expect(page.locator('#display-name-value')).toHaveText(name);
  }
  await expect(page.locator('#confirm')).toBeHidden();
  await page.reload();
  await page.locator('#ifc-list .list-row').first().click();
  await expect(page.locator('#display-name-value')).toHaveText('Third name');
});

test('display-name POST retains verified names immediately and after reload', async ({ page }) => {
  await installMocks(page, true, { unmapped: true, dynamicMapped: true });
  let mapping;
  await page.route('**/api/mappings/status?*', route => {
    const url = new URL(route.request().url());
    mapping ||= { model_key: url.searchParams.get('model_key'), ifc_global_id: url.searchParams.get('ifc_global_id'), itemit_item_id: 'fixture-asset', mapping_status: 'CONFIRMED', is_mapped: true, display_name: 'Initial', ifc_verified_available: true, itemit_verified_available: true, ifc_name: 'Verified IFC', ifc_type: 'IFCFURNISHINGELEMENT', itemit_name: 'Verified asset', itemit_serial: 'OLD' };
    return route.fulfill({ json: mapping });
  });
  await page.route('**/api/mappings/display-name', route => {
    expect(route.request().method()).toBe('POST');
    mapping = { ...mapping, display_name: route.request().postDataJSON().display_name };
    return route.fulfill({ json: mapping });
  });
  await page.route('**/api/mappings', route => route.request().method() === 'GET' ? route.fulfill({ json: mapping ? [mapping] : [] }) : route.fallback());
  await page.goto(base + 'asset-mapping.html'); await page.locator('#ifc-list .list-row').first().click();
  for (const name of ['First', 'Second', 'Third']) {
    await page.getByRole('button', { name: 'Edit display name' }).click();
    await page.locator('#display-name-input').fill(name); await page.locator('#save-display-name').click();
    await expect(page.locator('#display-name-value')).toHaveText(name);
    await expect(page.locator('#ifc-card')).toContainText('Verified IFC');
    await expect(page.locator('#asset-card')).toContainText('Verified asset');
    await expect(page.locator('#confirm')).toBeHidden();
  }
  await page.reload(); await page.locator('#ifc-list .list-row').first().click();
  await expect(page.locator('#display-name-value')).toHaveText('Third');
  await expect(page.locator('#ifc-card')).toContainText('Verified IFC');
  await expect(page.locator('#asset-card')).toContainText('Verified asset');
});

test('mock refresh shows outcome and reloads pending review count', async ({ page }) => {
  await installMocks(page, true, { refresh: true });
  await page.goto(base + 'asset-mapping.html');
  await page.getByRole('button', { name: 'Retrieve all data' }).click();
  await expect(page.getByText(/Refresh: COMPLETED/)).toBeVisible();
  await expect(page.getByRole('region', { name: 'Change review' })).toBeVisible();
  await expect(page.getByText('1 change to review', { exact: true })).toBeVisible();
});

test('baseline-only records remain visible in the review count after refresh', async ({ page }) => {
  await installMocks(page, true, { missingCapability: true, twoBaselines: true, unmapped: true });
  await page.goto(base + 'asset-mapping.html');
  await page.locator('#ifc-list .list-row').first().click(); await page.locator('#asset-list .list-row').first().click();
  const selectedName = await page.locator('#ifc-card strong').first().innerText();
  await page.getByRole('button', { name: 'Retrieve all data' }).click();
  await expect(page.getByRole('region', { name: 'Change review' })).toBeHidden();
  await expect(page.locator('#change-review-count')).toHaveText('(2)');
  await expect(page.locator('#ifc-card strong').first()).toHaveText(selectedName);
});

for (const scenario of ['unchanged', 'changed', 'deleted', 'failure', 'pending']) {
  test(`refresh preserves selected workspace: ${scenario}`, async ({ page }) => {
    await installMocks(page, true, { refresh: true, unmapped: true, noPending: scenario !== 'pending', changed: scenario === 'changed', deleted: scenario === 'deleted', refreshFail: scenario === 'failure' });
    await page.goto(base + 'asset-mapping.html');
    await page.locator('#ifc-list .list-row').first().click(); await page.locator('#asset-list .list-row').first().click();
    const ifc = await page.locator('#ifc-card strong').first().innerText();
    await page.locator('#asset-query').fill('Asset');
    await page.getByRole('button', { name: 'Retrieve all data' }).click();
    await expect(page.locator('#message')).toContainText(scenario === 'failure' ? 'failed' : 'Data refreshed successfully');
    if (scenario === 'pending') { await expect(page.getByRole('region', { name: 'Change review' })).toBeVisible(); await page.locator('#mapping-review-view').click(); }
    await expect(page.locator('#ifc-card strong').first()).toHaveText(ifc); await expect(page.locator('#asset-card')).toContainText('Asset');
    await expect(page.locator('#asset-query')).toHaveValue('Asset');
    await expect(page.getByRole('region', { name: 'Change review' })).toBeHidden();
    if (scenario === 'changed') await expect(page.locator('#asset-card')).toContainText('new-serial');
    if (scenario === 'deleted') { await expect(page.locator('#asset-card')).toContainText('no longer available'); await expect(page.locator('#confirm')).toBeDisabled(); }
    if (scenario === 'pending') { await page.getByRole('button', { name: 'Retrieve all data' }).click(); await expect(page.getByText('1 change to review', { exact: true })).toBeVisible(); }
  });
}

test('batch selection and normal review survive refresh and review later', async ({ page }) => {
  await installMocks(page, true, { refresh: true, unmapped: true }); await page.goto(base + 'asset-mapping.html');
  await page.locator('#batch-mode').click(); const first = page.locator('#ifc-list .list-row').first();
  await first.locator('input[type=checkbox]').check(); await first.click(); await page.locator('#asset-list .list-row').first().click(); await page.locator('#assign').click();
  await expect(page.locator('#confirm')).toBeEnabled(); await page.getByRole('button', { name: 'Retrieve all data' }).click();
  await page.locator('#mapping-review-view').click();
  await expect(page.locator('#confirm')).toBeEnabled(); await expect(page.locator('#batch-mode')).toHaveClass(/active/);
  await page.getByRole('button', { name: 'Retrieve all data' }).click(); await page.locator('.change-review-row').first().click(); await page.getByRole('button', { name: 'Review later' }).click();
  await page.locator('#mapping-review-view').click();
  await expect(page.locator('#batch-queue')).toBeVisible(); await expect(page.locator('#confirm')).toBeEnabled();
});

test('Back to Mapping Review preserves the selected pair and pending record', async ({ page }) => {
  await installMocks(page, true, { unmapped: true }); await page.goto(base + 'asset-mapping.html');
  await page.locator('#ifc-list .list-row').first().click(); await page.locator('#asset-list .list-row').first().click();
  const name = await page.locator('#ifc-card strong').first().innerText();
  await page.getByRole('button', { name: 'Retrieve all data' }).click(); await page.locator('.change-review-row').first().click();
  await expect(page.locator('.change-review-table .review-property-source').first()).toHaveText('IFC');
  const mappingDetails = page.locator('details.mapping-details');
  await expect(mappingDetails).not.toHaveAttribute('open');
  await mappingDetails.locator('summary').click();
  await expect(mappingDetails).toHaveAttribute('open');
  await expect(mappingDetails).toContainText('IFC GlobalId');
  await page.locator('#mapping-review-view').click();
  await expect(page.locator('#ifc-card strong').first()).toHaveText(name); await expect(page.locator('#asset-card')).toContainText('Asset');
  await page.getByRole('button', { name: 'Retrieve all data' }).click(); await expect(page.getByText('1 change to review', { exact: true })).toBeVisible();
});

test('internal single mapping can be confirmed with mocked data', async ({ page }) => {
  const fixture = await installMocks(page, true, { unmapped: true });
  await page.goto(base + 'asset-mapping.html');
  await expect(page.locator('#ifc-list .list-row').first()).toBeVisible();
  await page.locator('#ifc-list .list-row').first().click();
  await page.locator('#asset-list .list-row').first().click();
  await expect(page.locator('#confirm')).toBeEnabled(); await page.locator('#confirm').click();
  await expect(page.locator('#message')).toContainText('1 mapping confirmed'); expect(fixture.created()).toHaveLength(1);
  expect(fixture.created()[0].itemit_item_id).toBe('fixture-asset');
});

test('mapping cards keep identifiers in accessible expandable details', async ({ page }) => {
  await installMocks(page, true, { unmapped: true });
  await page.goto(base + 'asset-mapping.html');
  await page.locator('#ifc-list .list-row').first().click();
  await page.locator('#asset-list .list-row').first().click();
  const ifc = page.locator('#ifc-card'), asset = page.locator('#asset-card');
  await expect(ifc).toContainText('Selected IFC element');
  await expect(asset).toContainText('Selected ItemIT asset');
  await expect(ifc.locator('.record-identifier')).toHaveCount(0);
  await expect(asset.locator('.record-identifier')).toHaveCount(0);
  await expect(ifc.locator('.record-details')).toBeVisible(); await expect(asset.locator('.record-details')).toBeVisible();
  await expect(ifc.getByRole('button', { name: 'Copy IFC GlobalId' })).toBeVisible();
  await expect(asset.getByRole('button', { name: 'Copy ItemIT UUID' })).toBeVisible();
  await page.evaluate(() => Object.defineProperty(navigator, 'clipboard', { configurable: true, value: { writeText: async value => { window.__copiedId = value; } } }));
  const ifcValue = await ifc.locator('.copy-field code').innerText();
  await expect(ifc.getByRole('button', { name: 'Copy IFC GlobalId' })).toHaveAttribute('title', 'Copy IFC GlobalId');
  await ifc.getByRole('button', { name: 'Copy IFC GlobalId' }).click();
  expect(await page.evaluate(() => window.__copiedId)).toBe(ifcValue);
  await expect(ifc.getByRole('button', { name: 'IFC GlobalId copied' })).toBeVisible();
  await expect(ifc.getByRole('button', { name: 'Copy IFC GlobalId' })).toBeVisible({ timeout: 4000 });
  await asset.getByRole('button', { name: 'Copy ItemIT UUID' }).click();
  expect(await page.evaluate(() => window.__copiedId)).toBe('fixture-asset');
  await expect(ifc).toContainText('Description');
  await expect(asset).toContainText('Asset type');
  await expect(ifc.getByText('Additional IFC information', { exact: true })).toBeVisible();
  await expect(asset.getByText('Additional asset information', { exact: true })).toBeVisible();
  await expect(ifc.locator('.ifc-property-groups details')).toHaveCount(0);
  await expect(asset.locator('.additional-properties details')).toHaveCount(0);
});

test('change review copies full identifiers with inline feedback', async ({ page }) => {
  await installMocks(page, true);
  await page.goto(base + 'asset-mapping.html');
  await page.locator('#change-review-view').click();
  await page.getByRole('button', { name: /Fixture: Display/ }).click();
  await page.getByText('Mapping details', { exact: true }).click();
  await page.evaluate(() => Object.defineProperty(navigator, 'clipboard', { configurable: true, value: { writeText: async value => { window.__copiedId = value; } } }));
  const button = page.getByRole('button', { name: 'Copy IFC GlobalId' });
  await expect(button.locator('..')).toHaveClass(/copy-field/);
  await button.click();
  expect(await page.evaluate(() => window.__copiedId)).toBe('fixture-guid');
  await expect(page.getByRole('button', { name: 'IFC GlobalId copied' })).toBeVisible();
});

test('internal batch assignment remains available after review mode', async ({ page }) => {
  const fixture = await installMocks(page, true, { unmapped: true });
  await page.goto(base + 'asset-mapping.html');
  await page.getByRole('button', { name: 'Retrieve all data' }).click(); await page.locator('#mapping-review-view').click();
  await page.locator('#batch-mode').click();
  const first = page.locator('#ifc-list .list-row').first(); await expect(first).toBeVisible();
  await first.locator('input[type=checkbox]').check();
  await expect(page.locator('.queue-row-actions')).toHaveCount(0);
  await first.locator('input[type=checkbox]').uncheck(); await expect(page.locator('.queue-row')).toHaveCount(0);
  await first.locator('input[type=checkbox]').check();
  await first.click(); await page.locator('#asset-list .list-row').first().click();
  await page.locator('#assign').click(); await expect(page.locator('#confirm')).toBeEnabled();
  await page.locator('#confirm').click(); await expect(page.locator('#message')).toContainText('1 mapping confirmed');
  expect(fixture.created()[0].itemit_item_id).toBe('fixture-asset');
});

test('batch selection is independent of assignment and advances to the next item', async ({ page }) => {
  const fixture = await installMocks(page, true, { unmapped: true, resolution: true });
  await page.goto(base + 'asset-mapping.html'); await page.locator('#batch-mode').click();
  const sources = page.locator('#ifc-list .list-row'); await expect(sources.nth(1)).toBeVisible();
  await sources.nth(0).locator('input[type=checkbox]').check(); await sources.nth(1).locator('input[type=checkbox]').check();
  let cards = page.locator('.queue-row'); await expect(cards).toHaveCount(2);
  await cards.nth(0).locator('.queue-select').click();
  await expect(page.locator('.queue-pairing')).toContainText('Currently pairing: 1 of 2');
  await expect(cards.filter({ has: page.locator('.queue-select[aria-pressed="true"]') })).toHaveCount(1);
  await page.locator('#asset-list .list-row').filter({ hasText: 'Asset' }).first().click(); await page.locator('#assign').click();
  await expect(page.locator('.queue-pairing')).toContainText('Currently pairing: 2 of 2');
  await expect(cards.nth(0)).toContainText('Assigned'); await expect(cards.nth(0)).not.toHaveClass(/active/);
  await expect(cards.nth(1)).toHaveClass(/active/); await expect(cards.nth(1)).toContainText('Currently selected');
  await expect(page.locator('#assign')).toBeDisabled();
  await cards.nth(0).locator('.queue-select').click(); await expect(cards.nth(0)).toHaveClass(/active/);
  await page.locator('#asset-list .list-row').filter({ hasText: 'Replacement' }).click(); await page.locator('#assign').click();
  await expect(cards.nth(0)).toContainText('Replacement'); await expect(cards.nth(1)).toHaveClass(/active/);
  await page.locator('#asset-list .list-row').filter({ hasText: 'Asset' }).first().click(); await page.locator('#assign').click();
  await expect(page.locator('.queue-pairing')).toContainText('All items assigned'); await expect(page.locator('#assign')).toBeDisabled();
  await expect(cards.filter({ has: page.locator('.queue-select[aria-pressed="true"]') })).toHaveCount(1);
  await expect(page.locator('#confirm')).toBeEnabled(); await page.locator('#confirm').click();
  await expect(page.locator('#message')).toContainText('2 mappings confirmed'); expect(fixture.created()).toHaveLength(2);
  await sources.nth(0).locator('input[type=checkbox]').check(); await page.locator('#clear-batch').click();
  await expect(page.locator('.queue-row')).toHaveCount(0);
});

test('batch automatically activates selections and clears proposals when the active IFC changes', async ({ page }) => {
  const fixture = await installMocks(page, true, { unmapped: true, resolution: true });
  await page.goto(base + 'asset-mapping.html'); await page.locator('#batch-mode').click();
  const sources = page.locator('#ifc-list .list-row');
  await sources.nth(0).locator('input').check();
  const cards = page.locator('.queue-row');
  await expect(cards.nth(0)).toHaveClass(/active/);
  await expect(page.locator('.queue-pairing')).toContainText('Currently pairing: 1 of 1');
  await expect(page.locator('#assign')).toBeDisabled();
  await page.locator('#asset-list .list-row').filter({ hasText: 'Asset' }).first().click();
  await expect(cards.nth(0)).toContainText('Ready to assign');
  await sources.nth(1).locator('input').check();
  await expect(cards.nth(0)).toHaveClass(/active/);
  await expect(cards.nth(0)).toContainText('Ready to assign');
  await cards.nth(1).locator('.queue-select').click();
  await expect(cards.nth(1)).toHaveClass(/active/);
  await expect(cards.nth(1)).not.toContainText('Ready to assign');
  await expect(page.locator('#assign')).toBeDisabled();
  await page.locator('#asset-list .list-row').filter({ hasText: 'Replacement' }).click();
  await sources.nth(1).locator('input').uncheck();
  await expect(cards).toHaveCount(1);
  await expect(cards.first()).toHaveClass(/active/);
  await expect(page.locator('#assign')).toBeDisabled();
  expect(fixture.created()).toHaveLength(0);
});

test('select all activates the first eligible IFC element without selecting an asset', async ({ page }) => {
  const fixture = await installMocks(page, true, { unmapped: true });
  await page.goto(base + 'asset-mapping.html'); await page.locator('#batch-mode').click();
  await page.locator('#select-visible').check();
  await expect(page.locator('.queue-row').first()).toHaveClass(/active/);
  await expect(page.locator('.queue-row.active')).toHaveCount(1);
  await expect(page.locator('.queue-pairing')).toContainText('Currently pairing: 1 of');
  await expect(page.locator('#assign')).toBeDisabled();
  await expect(page.locator('#confirm')).toBeDisabled();
  expect(fixture.created()).toHaveLength(0);
});

test('batch previews proposals and replacements without assigning until requested', async ({ page }) => {
  const fixture = await installMocks(page, true, { unmapped: true, resolution: true });
  await page.goto(base + 'asset-mapping.html'); await page.locator('#batch-mode').click();
  const sources = page.locator('#ifc-list .list-row');
  await sources.nth(0).locator('input[type=checkbox]').check();
  await sources.nth(1).locator('input[type=checkbox]').check();
  const cards = page.locator('.queue-row');
  await cards.nth(0).locator('.queue-select').click();
  await page.locator('#asset-list .list-row').filter({ hasText: 'Asset' }).first().click();
  await expect(cards.nth(0)).toContainText('Ready to assign');
  await expect(cards.nth(0)).toContainText('serial');
  await expect(cards.nth(0)).toContainText('Location');
  await expect(cards.nth(0).locator('.status-badge')).toHaveText('Unassigned');
  await expect(page.locator('#batch-progress')).toHaveText('0 of 2 assigned');
  await expect(page.locator('#confirm')).toBeDisabled();
  await expect(page.locator('#assign')).toBeEnabled();
  await expect(page.locator('#assign')).not.toHaveClass(/secondary/);
  await expect(page.locator('#assign')).toHaveCSS('background-color', 'rgb(110, 231, 255)');
  await expect(page.locator('#assign')).toHaveCSS('color', 'rgb(10, 15, 29)');
  await expect(page.locator('#confirm')).toHaveCSS('background-color', 'rgb(34, 49, 83)');
  expect(fixture.created()).toHaveLength(0);
  await page.locator('#asset-list .list-row').filter({ hasText: 'Replacement' }).click();
  await expect(cards.nth(0)).toContainText('Replacement');
  await expect(cards.nth(0)).not.toContainText('Serial · serial');
  await cards.nth(0).locator('summary').click();
  await expect(cards.nth(0).locator('details')).toContainText('replacement-asset');
  await expect(cards.nth(0).getByRole('button', { name: 'Copy ItemIT UUID' }).locator('..')).toHaveClass(/copy-field/);
  await page.locator('#assign').click();
  await expect(page.locator('#batch-progress')).toHaveText('1 of 2 assigned');
  await expect(cards.nth(0).locator('.status-badge')).toHaveText('Assigned');
  await expect(cards.nth(1)).toHaveClass(/active/);
  await expect(page.locator('#assign')).toBeDisabled();
  await expect(page.locator('#assign')).toHaveClass(/secondary/);
  await expect(page.locator('#confirm')).toBeEnabled();
  await expect(page.locator('#confirm')).toHaveClass(/secondary/);
  await expect(page.locator('#asset-list .list-row').filter({ hasText: 'Replacement' })).toBeDisabled();
  await cards.nth(0).locator('.queue-select').click();
  await page.locator('#asset-list .list-row').filter({ hasText: 'Asset' }).first().click();
  await expect(cards.nth(0)).toContainText('Proposed replacement');
  await expect(cards.nth(0)).toContainText('Replacement');
  await expect(cards.nth(0).locator('.status-badge')).toHaveText('Assigned');
  expect(fixture.created()).toHaveLength(0);
  await page.locator('#assign').click();
  await expect(cards.nth(0)).not.toContainText('Replacement');
  await expect(cards.nth(1)).toHaveClass(/active/);
  await page.locator('#asset-list .list-row').filter({ hasText: 'Replacement' }).click();
  await page.locator('#assign').click();
  await expect(page.locator('#batch-progress')).toHaveText('2 of 2 assigned');
  await expect(page.locator('#confirm')).not.toHaveClass(/secondary/);
  await expect(page.locator('#confirm')).toHaveCSS('background-color', 'rgb(110, 231, 255)');
  await expect(page.locator('#confirm')).toHaveCSS('color', 'rgb(10, 15, 29)');
  await expect(page.locator('#assign')).toBeDisabled();
  expect(fixture.created()).toHaveLength(0);
  await page.locator('#confirm').click();
  await expect.poll(() => fixture.created().length).toBe(2);
});

test('batch permits confirmation of an assigned subset', async ({ page }) => {
  const fixture = await installMocks(page, true, { unmapped: true });
  await page.goto(base + 'asset-mapping.html'); await page.locator('#batch-mode').click();
  const sources = page.locator('#ifc-list .list-row');
  await sources.nth(0).locator('input[type=checkbox]').check();
  await sources.nth(1).locator('input[type=checkbox]').check();
  await page.locator('.queue-row').first().locator('.queue-select').click();
  await page.locator('#asset-list .list-row').first().click();
  await page.locator('#assign').click();
  await expect(page.locator('#confirm')).toBeEnabled();
  await page.locator('#confirm').click();
  await expect.poll(() => fixture.created().length).toBe(1);
  await expect(page.locator('#batch-progress')).toHaveText('0 of 1 assigned');
});

test('stale revision requests renewed review without automatic retry', async ({ page }) => {
  const fixture = await installMocks(page, true, { stale: true });
  await page.goto(base + 'asset-mapping.html'); await page.getByRole('button', { name: 'Retrieve all data' }).click();
  await page.getByRole('button', { name: /Fixture: Display/ }).click();
  page.once('dialog', dialog => dialog.accept()); await page.getByRole('button', { name: 'Verify changes' }).click();
  await expect(page.getByText(/source changed after this review opened/i)).toBeVisible();
  expect(fixture.count()).toBe(1); await expect(page.getByRole('button', { name: 'Verify changes' })).toBeEnabled();
});

for (const status of ['IFC_DELETED', 'ITEMIT_DELETED', 'UNABLE_TO_VERIFY']) {
  test(`${status} cannot be verified and review later preserves the record`, async ({ page }) => {
    const fixture = await installMocks(page, true, { record: { verification_status: status, unavailable_sources: status === 'UNABLE_TO_VERIFY' ? ['ifc'] : [] } });
    await page.goto(base + 'asset-mapping.html'); await page.getByRole('button', { name: 'Retrieve all data' }).click();
    if (status === 'UNABLE_TO_VERIFY') {
      await expect(page.getByRole('button', { name: 'Retrieve all data' })).toBeEnabled();
      await page.locator('#change-review-view').click();
      await expect(page.getByRole('button', { name: /Fixture: Display/ })).toContainText('Source unavailable');
      await expect(page.locator('#change-review-count')).toHaveText('(1)');
      await page.getByRole('button', { name: /Fixture: Display/ }).click();
      await expect(page.getByText('Source data is unavailable. This does not mean it was deleted.')).toBeVisible();
      await expect(page.getByRole('button', { name: 'Verify changes' })).toBeDisabled();
      expect(fixture.rows()).toHaveLength(1);
      return;
    }
    await page.getByRole('button', { name: /Fixture: Display/ }).click();
    await expect(page.getByRole('button', { name: 'Verify changes' })).toHaveCount(0);
    await expect(page.getByRole('button', { name: 'Resolve mapping' })).toBeVisible();
    await page.getByRole('button', { name: 'Review later' }).click();
    await expect(page.getByText('Review saved for later.')).toBeVisible(); expect(fixture.rows()).toHaveLength(1);
  });
}

test('legacy baseline is established explicitly from Mapping Review', async ({ page }) => {
  await installMocks(page, true, { unmapped: true, dynamicMapped: true, baseline: true, record: { verification_status: 'BASELINE_REQUIRED', verified_snapshots: null, detected_changes: [] } });
  await page.goto(base + 'asset-mapping.html'); await expect(page.locator('#asset-list .list-row').first()).toBeVisible(); await page.locator('#ifc-list .list-row').first().click();
  await expect(page.locator('#mapping-management')).toContainText('Initial review required');
  await expect(page.locator('#mapping-management')).toContainText('Current asset');
  await expect(page.locator('#change-review-count')).toHaveText('(1)');
  page.once('dialog', dialog => dialog.accept()); await page.getByRole('button', { name: 'Establish baseline' }).click();
  await expect(page.getByText('Initial baseline established.')).toBeVisible();
});

test('Mapping Review unmaps a confirmed relationship with reason and confirmation', async ({ page }) => {
  const fixture = await installMocks(page, true, { unmapped: true, dynamicMapped: true, resolution: true });
  await page.goto(base + 'asset-mapping.html'); await expect(page.locator('#asset-list .list-row').first()).toBeVisible(); await page.locator('#ifc-list .list-row').first().click();
  await expect(page.locator('#unmap')).toBeEnabled();
  page.on('dialog', dialog => dialog.type() === 'prompt' ? dialog.accept('Incorrect pairing') : dialog.accept());
  await page.locator('#unmap').click();
  await expect(page.getByText(/Mapping removed/)).toBeVisible();
  expect(fixture.resolutions()).toHaveLength(1);
  expect(fixture.resolutions()[0].payload.reason).toBe('Incorrect pairing');
  expect(fixture.resolutions()[0].payload.expected_lifecycle).toBe('fixture-life');
});

test('internal review compares values, cancellation and confirmation persist', async ({ page }) => {
  const fixture = await installMocks(page, true);
  await page.goto(base + 'asset-mapping.html');
  await page.getByRole('button', { name: 'Retrieve all data' }).click();
  await page.locator('[data-filter]').selectOption('modified');
  await page.locator('[data-search]').fill('fixture-guid');
  await page.getByRole('button', { name: /Fixture: Display/ }).click();
  await expect(page.locator('.change-review-table')).toContainText('Old');
  await expect(page.locator('.change-review-table')).toContainText('New');
  page.once('dialog', dialog => dialog.dismiss()); await page.getByRole('button', { name: 'Verify changes' }).click();
  expect(fixture.count()).toBe(0);
  page.once('dialog', dialog => dialog.accept()); await page.getByRole('button', { name: 'Verify changes' }).click();
  await expect(page.getByText('Verification saved. The mapping relationship is unchanged.')).toBeVisible();
  expect(fixture.count()).toBe(1); await expect(page.getByRole('region', { name: 'Change review' })).toBeHidden();
  await page.reload(); await expect(page.getByRole('heading', { name: 'Mapping review' })).toBeVisible();
});

test('mode switches discard temporary selections only after assignment confirmation', async ({ page }) => {
  await installMocks(page, true, { unmapped: true, resolution: true });
  await page.goto(base + 'asset-mapping.html');
  const sources = page.locator('#ifc-list .list-row');
  await expect(sources.nth(1)).toBeVisible();
  await sources.nth(0).click(); await page.locator('#asset-list .list-row').filter({ hasText: 'Asset' }).first().click();
  await page.locator('#batch-mode').click();
  await expect(page.locator('#batch-progress')).toHaveText('0 of 0 assigned');
  await sources.nth(0).locator('input').check(); await sources.nth(1).locator('input').check();
  await page.locator('.queue-row').nth(0).locator('.queue-select').click();
  await page.locator('#asset-list .list-row').filter({ hasText: 'Asset' }).first().click(); await page.locator('#assign').click();
  await expect(page.locator('#batch-progress')).toHaveText('1 of 2 assigned');
  await page.locator('#single-mode').click();
  const dialog = page.getByRole('dialog', { name: 'Discard unconfirmed assignments?' });
  await expect(dialog).toContainText('1 unconfirmed assignment');
  await dialog.getByRole('button', { name: 'Stay in current mode' }).click();
  await expect(page.locator('#batch-progress')).toHaveText('1 of 2 assigned');
  await expect(page.locator('.queue-row.active')).toHaveCount(1);
  await page.locator('#single-mode').click(); await dialog.getByRole('button', { name: 'Discard & switch' }).click();
  await expect(page.locator('#single-mode')).toHaveClass(/active/);
  await expect(page.locator('#ifc-card')).toBeHidden(); await expect(page.locator('#asset-card')).toBeHidden();
  await expect(page.locator('#asset-list .list-row').filter({ hasText: 'Asset' }).first()).toBeEnabled();
  await page.locator('#batch-mode').click();
  await expect(page.locator('#batch-progress')).toHaveText('0 of 0 assigned'); await expect(page.locator('.queue-row')).toHaveCount(0);
  await expect(sources.nth(0).locator('input')).not.toBeChecked();
});

test('confirmed IFC elements are reference only in batch and manageable in single', async ({ page }) => {
  await installMocks(page, true, { unmapped: true, resolution: true });
  let selected;
  await page.route('**/api/mappings', async route => {
    if (route.request().method() === 'GET') return route.fulfill({ json: selected ? [selected] : [] });
    return route.fallback();
  });
  await page.goto(base + 'asset-mapping.html');
  const source = page.locator('#ifc-list .list-row').first(); await expect(source).toBeVisible();
  const globalId = await source.locator('code').innerText(); const model = (await page.locator('#model').inputValue()) || 'foyer';
  selected = { model_key: model, ifc_global_id: globalId, itemit_item_id: 'fixture-asset', mapping_status: 'CONFIRMED', is_mapped: true, display_name: 'Saved name', ifc_verified_available: true, itemit_verified_available: true, ifc_name: 'Verified IFC', ifc_type: 'IFCFURNISHINGELEMENT', itemit_name: 'Asset', itemit_serial: 'serial' };
  await page.locator('#refresh-data').click(); await expect(page.locator('#refresh-data')).toBeEnabled();
  await page.locator('#mapping-review-view').click();
  await page.locator('#batch-mode').click();
  await expect(page.locator('#ifc-list .list-row').first()).toBeDisabled();
  await expect(page.locator('#ifc-list .list-row').first().locator('input')).toBeDisabled();
  await page.locator('#select-visible').check();
  await expect(page.locator('#ifc-list .list-row').first().locator('input')).not.toBeChecked();
  await expect(page.locator('#display-name-view')).toBeHidden(); await expect(page.locator('#unmap')).toBeHidden();
  await page.locator('#single-mode').click(); await page.locator('#ifc-list .list-row').first().click();
  await expect(page.locator('#display-name-view')).toContainText('Saved name'); await expect(page.locator('#unmap')).toBeVisible();
  await expect(page.locator('#asset-list .list-row').filter({ hasText: 'Asset' }).first()).toBeDisabled();
});

test('confirmation blocks mode switching and clearing; failure preserves the batch for retry', async ({ page }) => {
  await installMocks(page, true, { unmapped: true, resolution: true });
  let release; const waiting = new Promise(resolve => { release = resolve; });
  await page.route('**/api/mappings', async route => {
    if (route.request().method() !== 'POST') return route.fallback();
    await waiting; return route.fulfill({ status: 503, json: { detail: 'Fixture failure' } });
  });
  await page.goto(base + 'asset-mapping.html'); await page.locator('#batch-mode').click();
  const source = page.locator('#ifc-list .list-row').first(); await expect(source).toBeVisible();
  await source.locator('input').check(); await page.locator('.queue-select').click();
  await page.locator('#asset-list .list-row').filter({ hasText: 'Asset' }).first().click(); await page.locator('#assign').click();
  await page.locator('#confirm').click();
  await expect(page.locator('#single-mode')).toBeDisabled(); await expect(page.locator('#clear-batch')).toBeDisabled();
  await expect(page.locator('#batch-progress')).toHaveText('1 of 1 assigned');
  release(); await expect(page.locator('#message')).toContainText('failed');
  await expect(page.locator('#single-mode')).toBeEnabled(); await expect(page.locator('#confirm')).toBeEnabled();
  await expect(page.locator('.queue-row')).toContainText('Asset');
  await page.reload(); await page.locator('#batch-mode').click();
  await expect(page.locator('#batch-progress')).toHaveText('0 of 0 assigned');
});

test('confirmed Mapping Review displays a pending review indicator', async ({ page }) => {
  await installMocks(page, true, { unmapped: true, dynamicMapped: true });
  let review = null;
  await page.route('**/api/mappings/pending-verification', route => route.fulfill({ json: review ? [review] : [] }));
  await page.goto(base + 'asset-mapping.html');
  const source = page.locator('#ifc-list .list-row').first(); await expect(source).toBeVisible();
  review = { model_key: (await page.locator('#model').inputValue()) || 'foyer', ifc_global_id: await source.locator('code').innerText(), itemit_item_id: 'fixture-asset', verification_status: 'PENDING_VERIFICATION', detected_changes: [] };
  await source.click(); await expect(page.locator('#display-name-view')).toBeVisible();
  await page.locator('#change-review-view').click(); await page.locator('#mapping-review-view').click();
  await expect(page.locator('#mapping-pending-review')).toHaveText('Awaiting review'); await expect(page.locator('#mapping-pending-review')).toBeVisible();
});

test('confirmed Mapping Review keeps verified values until verification', async ({ page }) => {
  await installMocks(page, true, { unmapped: true, noPending: true });
  let mapping = null, pending = [];
  await page.route('**/api/mappings/pending-verification', route => route.fulfill({ json: pending }));
  await page.route('**/api/mappings/status?*', route => route.fulfill({ json: mapping }));
  await page.route('**/api/mappings/verify', route => {
    mapping = { ...mapping, ifc_name: 'Latest IFC', ifc_description: 'Latest description', itemit_name: 'Latest item', itemit_serial: 'NEW' };
    pending = []; return route.fulfill({ json: { verification_status: 'VERIFIED' } });
  });
  await page.route('**/api/mappings', route => route.request().method() === 'GET' ? route.fulfill({ json: mapping ? [mapping] : [] }) : route.fallback());
  await page.goto(base + 'asset-mapping.html');
  const source = page.locator('#ifc-list .list-row').first(); await expect(source).toBeVisible();
  const guid = await source.locator('code').innerText(); const model = (await page.locator('#model').inputValue()) || 'foyer';
  mapping = { model_key: model, ifc_global_id: guid, itemit_item_id: 'fixture-asset', mapping_status: 'CONFIRMED', is_mapped: true, display_name: 'Custom mapping', ifc_verified_available: true, itemit_verified_available: true, ifc_name: 'Verified IFC', ifc_type: 'IFCFURNISHINGELEMENT', ifc_description: 'Verified description', itemit_name: 'Verified item', itemit_serial: 'OLD' };
  pending = [{ ...mapping, verification_status: 'PENDING_VERIFICATION', source_revision: 'revision', detected_sources: { ifc: { ifc_name: 'Latest IFC' }, itemit: { name: 'Latest item', current_location: 'D108, Foyer' } }, detected_changes: [{ source: 'ifc', field: 'ifc_description', type: 'MODIFIED', previous: 'Verified description', latest: 'Latest description' }] }];
  await page.locator('#refresh-data').click(); await expect(page.locator('#refresh-data')).toBeEnabled();
  await page.locator('#mapping-review-view').click(); await page.locator('#ifc-list .list-row').first().click();
  await expect(page.locator('#ifc-card')).toContainText('Verified IFC'); await expect(page.locator('#asset-card')).toContainText('Verified item');
  await page.locator('#ifc-card').getByText('Additional IFC information', { exact: true }).click(); await expect(page.locator('#ifc-card')).toContainText('Verified description');
  await expect(page.locator('#ifc-card .ifc-property-groups')).toHaveCount(1);
  await expect(page.locator('#ifc-card')).toContainText('Last-verified IFC information');
  await expect(page.locator('#ifc-card')).toContainText('Current IFC information (not verified)');
  await page.locator('#change-review-view').click(); await page.getByRole('button', { name: /Custom mapping/ }).click();
  await expect(page.locator('.change-review-table')).toContainText('Latest description');
  page.once('dialog', dialog => dialog.accept()); await page.getByRole('button', { name: 'Verify changes' }).click();
  await page.locator('#mapping-review-view').click();
  await expect(page.locator('#ifc-card')).toContainText('Latest IFC'); await expect(page.locator('#asset-card')).toContainText('Latest item');
});
