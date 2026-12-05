import { attachCopyField } from './copy-field.js';
import { renderIfcProperties } from './ifc-properties.js';
import './model-view.css';
import './shared-components.css';
import * as THREE from 'three';
import { createIfcViewer } from './viewer.js';
import { setupModelPicker } from './model-picker.js';
import { downloadMappedAssetsCsv, getAssets, getCollections, getMappings, getPendingVerification, MAPPING_INVALIDATION_KEY, IFC_REFRESH_KEY } from './api.js';
import { isNonGeometricIfcDefinition, loadIfcIndexes } from './ifc-index.js';
import { mappingsForSelection } from './mapping-selection.js';
import { assetHasKnownCollection, assetMatchesCollectionNode, createCollectionHierarchy } from './collection-hierarchy.js';
import { fullIfcDisplayName, mappingDisplayName, verifiedIfcElement, verifiedItemitAsset } from './mapping-presentation.js';
import { makeSearchableSelect } from './searchable-select.js';
import { catalogFromIndexes } from './model-catalog.js';
import { fragmentAssociation, fragmentBytes, currentFragmentRequest } from './fragment-provider.js';
import { createViewerRefresh } from './viewer-refresh.js';

const $ = id => document.getElementById(id);
let catalog = [];
const PAGE_SIZE = 20;
let modelSwitchVersion = 0;
let mappingTask = null, mappingDirty = false, reviewTask = null, inventoryTask = null, collectionsTask = null;
const modelPicker = makeSearchableSelect($('model-select'), { placeholder: 'Choose a model', searchable: false });
const state = { viewer: null, activeKey: null, ifcRevision: null, models: new Map(), modelVersions: new Map(), loads: new Map(), ids: new Map(), ifcElements: new Map(), assets: [], collections: [], hierarchy: null, mappings: [], pendingReviews: [], mappingsAvailable: false, reviewStatusKnown: false, reviewStatusLoading: true, assetsLoaded: false, collectionsLoaded: false, assetsLoading: true, assetsError: null, collectionsLoading: true, mappingLoading: true, collectionError: null, mappingError: null, mappingNodeId: null, expandedCollectionIds: new Set(), assetNodeId: null, expandedAssetCollectionIds: new Set(), mappingPage: 0, assetPage: 0, picker: null, selectedIfc: null, selectionVersion: 0, suppressViewerSelection: false };
const itemName = asset => asset?.name || 'Unnamed itemit asset';
const elementName = element => element?.name || element?.globalId || 'Unnamed IFC element';
const modelName = key => catalog.find(entry => entry.key === key)?.name || key || 'Unknown model';
const assetIdentifier = asset => asset?.serial || asset?.id || 'Not recorded';
const assetIdentifierLabel = asset => asset?.serial ? 'Serial' : 'itemit ID';
const status = value => { const message = $('model-status'); message.textContent = value || ''; message.hidden = !value; };
function initializeAssetInventoryPanel() {
  const pane = $('assets-pane'); pane.querySelector('h2').textContent = 'IFC elements'; pane.querySelector('.pane-help').textContent = 'Select an element in the model to view its IFC properties.';
  $('tab-assets').textContent = 'IFC elements';
  pane.querySelector('.panel-kicker').hidden = true;
  for (const element of [ $('asset-count'), $('asset-search'), pane.querySelector('.asset-collection-filter'), $('unmapped-assets'), $('asset-previous').parentElement ]) element.hidden = true;
  if (!$('asset-mapping-warning')) { const warning = document.createElement('p'); warning.id = 'asset-mapping-warning'; warning.className = 'asset-mapping-warning'; warning.setAttribute('role', 'status'); warning.hidden = true; $('asset-selection').after(warning); }
}
async function buildLookup(model, key) {
  const localIds = Array.from(await model.getItemsIdsWithGeometry());
  const guids = await model.getGuidsByLocalIds(localIds);
  const lookup = new Map();
  guids.forEach((globalId, index) => { if (globalId && !lookup.has(globalId)) lookup.set(globalId, localIds[index]); });
  state.ids.set(key, lookup);
}
async function ensureModel(entry, ticket) {
  while (state.loads.has(entry.key)) { try { await state.loads.get(entry.key); } catch { /* A newer request may retry. */ } if (ticket !== modelSwitchVersion) return null; }
  const task = (async () => {
    let data, association;
    {
      const revision = state.ifcRevision;
      association = await fragmentAssociation(revision, entry);
      if (!currentFragmentRequest(ticket, modelSwitchVersion, revision, state.ifcRevision)) return null;
      if (state.models.has(entry.key) && state.modelVersions.get(entry.key) === association.version) return state.models.get(entry.key);
      data = await fragmentBytes(revision, entry, association);
      const confirmedAssociation = await fragmentAssociation(revision, entry);
      if (confirmedAssociation.version !== association.version) throw new Error('Fragment changed while loading. Refresh to retry.');
      if (!currentFragmentRequest(ticket, modelSwitchVersion, revision, state.ifcRevision)) return null;
    }
    if (ticket !== modelSwitchVersion) return null;
    const old = state.models.get(entry.key);
    const selection = state.selectedIfc?.modelKey === entry.key ? state.selectedIfc.ifcGlobalId : null;
    if (old) { state.picker?.forget(); old.object.removeFromParent(); await state.viewer.fragments.core.disposeModel(entry.key); state.models.delete(entry.key); state.ids.delete(entry.key); state.modelVersions.delete(entry.key); }
    if (ticket !== modelSwitchVersion) return null;
    const model = await state.viewer.fragments.core.load(data, { modelId: entry.key });
    if (ticket !== modelSwitchVersion) { model.object.removeFromParent(); await state.viewer.fragments.core.disposeModel(entry.key); return null; }
    model.object.visible = false;
    state.models.set(entry.key, model); if (association) state.modelVersions.set(entry.key, association.version);
    try { await buildLookup(model, entry.key); }
    catch (error) { model.object.removeFromParent(); await state.viewer.fragments.core.disposeModel(entry.key); state.models.delete(entry.key); state.modelVersions.delete(entry.key); state.ids.delete(entry.key); throw error; }
    if (ticket !== modelSwitchVersion) return null;
    if (selection && state.ids.get(entry.key)?.has(selection)) await state.picker?.select(model, state.ids.get(entry.key).get(selection));
    else if (selection) clearIfcContext();
    return model;
  })();
  state.loads.set(entry.key, task); try { return await task; } finally { state.loads.delete(entry.key); }
}
async function frameModel(model) {
  if (!model?.box || model.box.isEmpty()) return;
  const sphere = model.box.getBoundingSphere(new THREE.Sphere()); sphere.radius *= 1.25;
  await state.viewer.world.camera.controls.fitToSphere(sphere, true);
  await state.viewer.fragments.core.update(true);
}
async function switchModel(key) {
  const version = ++modelSwitchVersion;
  const entry = catalog.find(model => model.key === key); if (!entry) return;
  $('viewer-overlay').hidden = false; $('viewer-overlay').textContent = `Loading ${entry.name}…`; status(null);
  try {
    const wasActive = state.activeKey === key;
    const model = await ensureModel(entry, version); if (!model || version !== modelSwitchVersion) return null; state.activeKey = key;
    for (const [modelKey, candidate] of state.models) candidate.object.visible = modelKey === key;
    await state.viewer.fragments.core.update(true);
    if (version !== modelSwitchVersion) return null;
    if (!wasActive) await frameModel(model); if (version !== modelSwitchVersion) return null; $('active-model').textContent = entry.name; $('viewer-overlay').hidden = true; status(null); return model;
  } catch (error) { if (version === modelSwitchVersion) { { for (const model of state.models.values()) model.object.visible = false; state.activeKey = null; clearIfcContext(); } $('viewer-overlay').textContent = `Unable to load ${entry.name}: ${error.message}`; status(`3D Viewer failed: ${error.message}`); } return null; }
}
function mappingForAsset(asset) { return state.mappings.find(mapping => mapping.itemit_item_id === asset.id); }
function selectedIndexedElement() {
  const selection = state.selectedIfc;
  return selection && state.ifcElements.get(selection.modelKey)?.get(selection.ifcGlobalId);
}
function renderAssetSelection() {
  const container = $('asset-selection'); const selection = state.selectedIfc;
  const instruction = $('assets-pane').querySelector('.pane-help');
  if (!selection) { instruction.hidden = false; container.hidden = true; container.replaceChildren(); container.removeAttribute('role'); container.removeAttribute('tabindex'); container.removeAttribute('title'); container.onclick = null; container.onkeydown = null; return; }
  instruction.hidden = true;
  const element = selectedIndexedElement();
  const ifcName = elementName(element || { globalId: selection.ifcGlobalId });
  const ifcType = element?.ifcType || 'IFC type unavailable';
  const ifcDetails = `<span class="selection-ifc"><span class="card-label">Selected element</span><strong>${escapeHtml(ifcName)}</strong><span class="ifc-type">${escapeHtml(ifcType)}</span><span class="ifc-metadata"><span><b>Active model</b>${escapeHtml(modelName(selection.modelKey))}</span><span><b>GlobalId</b><code>${escapeHtml(selection.ifcGlobalId)}</code></span></span></span>`;
  container.hidden = false;
  container.className = 'asset-selection';
  container.innerHTML = ifcDetails;
  appendIfcMonitoredDetails(container, element);
  const additional = renderIfcProperties(element, 'IFC information', null, 'Additional IFC properties');
  if (additional) container.append(additional);
  appendMappingStatus(container, selection);
  addGlobalIdCopy(container, selection.ifcGlobalId);
  container.removeAttribute('role'); container.removeAttribute('tabindex'); container.removeAttribute('title'); container.onclick = null; container.onkeydown = null;
  return;
}
function appendIfcMonitoredDetails(container, element) {
  const grid = document.createElement('div'); grid.className = 'inspector-property-grid';
  for (const [label, value] of [['Description', element?.description], ['Object type', element?.objectType], ['Tag', element?.tag]]) { const row = document.createElement('p'); row.className = `inspector-field${label === 'Description' ? ' property-wide' : ''}`; const term = document.createElement('b'); term.textContent = label; const text = document.createElement('span'); text.textContent = value === null || value === undefined || value === '' ? '—' : value; row.append(term, text); grid.append(row); } container.append(grid);
}
function mappingTarget(selection) {
  if (selection.modelKey !== 'building') return selection;
  const matches = [...state.ifcElements.entries()].filter(([key, elements]) => key !== 'building' && elements.has(selection.ifcGlobalId));
  return matches.length === 1 ? { modelKey: matches[0][0], ifcGlobalId: selection.ifcGlobalId } : null;
}
function navigateToReview(mapping) {
  const url = new URL('./asset-mapping.html', window.location.href);
  url.searchParams.set('model_key', mapping.model_key); url.searchParams.set('ifc_global_id', mapping.ifc_global_id); url.searchParams.set('view', 'change-review');
  window.location.assign(url);
}
function appendMappingStatus(container, selection) {
  const mapping = mappingsForSelection(state.mappings, selection.modelKey, selection.ifcGlobalId)[0];
  const statusHeader = document.createElement('div'); statusHeader.className = 'mapping-status-heading';
  const heading = document.createElement('h4'); heading.className = 'inspector-details-heading'; heading.textContent = 'Mapping status';
  const badge = document.createElement('span'); statusHeader.append(heading, badge); container.append(statusHeader);
  const button = document.createElement('button'); button.type = 'button'; button.className = 'mapping-inspector-action';
  if (state.mappingLoading || state.reviewStatusLoading) {
    badge.className = 'mapping-neutral-badge'; badge.textContent = 'Checking mapping status'; return;
  }
  if (!state.mappingsAvailable || state.mappingError || !state.reviewStatusKnown) {
    badge.className = 'mapping-neutral-badge'; badge.textContent = 'Mapping status unavailable'; return;
  }
  if (!mapping) {
    const target = mappingTarget(selection);
    badge.className = 'mapping-neutral-badge'; badge.textContent = 'Unmapped';
    if (target) {
      button.textContent = 'Map this element'; button.addEventListener('click', () => navigateToIfcMapping(target)); container.append(button);
    }
    return;
  }
  const review = state.pendingReviews.find(row => row.model_key === mapping.model_key && row.ifc_global_id === mapping.ifc_global_id);
  if (review || mapping.verification_health === 'REVIEW_REQUIRED' || (mapping.verification_status && mapping.verification_status !== 'VERIFIED')) {
    badge.className = 'mapping-neutral-badge'; badge.textContent = 'Review Required'; button.textContent = 'Review mapping'; button.addEventListener('click', () => navigateToReview(mapping)); container.append(button); return;
  }
  badge.className = 'mapping-confirmed-badge'; badge.textContent = 'Mapped';
  button.textContent = 'View mapping'; button.addEventListener('click', () => navigateToIfcMapping({ modelKey: mapping.model_key, ifcGlobalId: mapping.ifc_global_id })); container.append(button);
}
function addGlobalIdCopy(container, globalId) {
  const button = document.createElement('button'); button.type = 'button'; button.className = 'mapping-copy-id'; button.textContent = '⧉'; button.setAttribute('aria-label', 'Copy IFC GlobalId'); button.title = 'Copy IFC GlobalId';
  const target = container.querySelector('.ifc-metadata span:last-child');
  if (target) { target.append(button); attachCopyField(button, globalId, 'IFC GlobalId'); }
}
function selectIfcContext(modelKey, ifcGlobalId) {
  state.selectionVersion += 1;
  state.showSelectedMapping = false;
  state.selectedIfc = modelKey && ifcGlobalId ? { modelKey, ifcGlobalId, version: state.selectionVersion } : null;
  if (!state.selectedIfc) $('selected-element').textContent = 'Select an element or mapped item to focus it';
  setSideTab('assets-pane'); renderAssets();
}
function clearIfcContext() { selectIfcContext(null, null); }
function availableAssetsForCollectionNode(nodeId) {
  return state.assets.filter(asset => !nodeId || assetMatchesCollectionNode(asset, state.hierarchy, nodeId));
}
function assetSelectionPath() { return state.assetNodeId && state.hierarchy?.nodes.has(state.assetNodeId) ? state.hierarchy.path(state.assetNodeId).join(' › ') : 'All collections'; }
function renderAssetCollectionTree() {
  const trigger = $('asset-tree-trigger'); const tree = $('asset-tree'); const note = $('asset-hierarchy-note'); const hierarchy = state.hierarchy; const hasHierarchy = Boolean(hierarchy?.roots.length);
  trigger.disabled = state.collectionsLoading || !hasHierarchy; trigger.classList.toggle('is-loading', state.collectionsLoading); trigger.textContent = state.collectionsLoading ? '' : hasHierarchy ? assetSelectionPath() : 'Collections unavailable'; trigger.title = state.collectionsLoading ? 'Loading collections' : assetSelectionPath(); tree.replaceChildren();
  if (state.collectionsLoading) { note.hidden = true; note.replaceChildren(); return; }
  if (!hasHierarchy) { note.hidden = false; note.replaceChildren('Collection hierarchy is unavailable. '); const retry = document.createElement('button'); retry.type = 'button'; retry.className = 'tree-retry'; retry.textContent = 'Retry'; retry.addEventListener('click', () => void loadMappingData()); note.append(retry); return; }
  const appendNode = (id, depth = 0, ancestors = new Set()) => {
    const node = hierarchy.nodes.get(id); if (!node) return; const children = (hierarchy.children.get(id) || []).filter(child => !ancestors.has(child)); const branch = children.length > 0;
    const row = document.createElement('div'); row.className = 'asset-tree-node'; row.classList.toggle('is-selected', state.assetNodeId === id); row.style.setProperty('--tree-depth', depth);
    const toggle = branch ? document.createElement('button') : document.createElement('span'); toggle.className = branch ? 'asset-tree-toggle' : 'asset-tree-chevron-spacer';
    if (branch) { const expanded = state.expandedAssetCollectionIds.has(id); toggle.type = 'button'; toggle.setAttribute('aria-label', `${expanded ? 'Collapse' : 'Expand'} ${node.name}`); toggle.setAttribute('aria-expanded', String(expanded)); toggle.innerHTML = '<svg class="asset-tree-chevron" viewBox="0 0 24 24" aria-hidden="true"><path d="m9 18 6-6-6-6"></path></svg>'; if (expanded) toggle.classList.add('is-expanded'); toggle.addEventListener('click', event => { event.stopPropagation(); state.expandedAssetCollectionIds.has(id) ? state.expandedAssetCollectionIds.delete(id) : state.expandedAssetCollectionIds.add(id); renderAssetCollectionTree(); }); } else toggle.setAttribute('aria-hidden', 'true');
    const select = document.createElement('button'); select.type = 'button'; select.className = 'asset-tree-node-label'; select.setAttribute('role', 'treeitem'); select.setAttribute('aria-level', String(depth + 1)); select.setAttribute('aria-selected', String(state.assetNodeId === id)); if (branch) select.setAttribute('aria-expanded', String(state.expandedAssetCollectionIds.has(id))); select.title = hierarchy.path(id).join(' › ');
    const label = document.createElement('span'); label.className = 'asset-tree-node-text'; label.textContent = node.name; const count = document.createElement('span'); count.className = 'asset-tree-node-count'; count.textContent = `(${availableAssetsForCollectionNode(id).length})`; count.setAttribute('aria-label', `${availableAssetsForCollectionNode(id).length} available itemit assets`);
    select.append(label, count); select.addEventListener('click', () => { state.assetNodeId = id; state.assetPage = 0; $('asset-tree-popover').hidden = true; trigger.setAttribute('aria-expanded', 'false'); renderAssetCollectionTree(); renderAssets(); trigger.focus(); }); row.append(toggle, select); tree.append(row);
    if (branch && state.expandedAssetCollectionIds.has(id)) children.forEach(child => appendNode(child, depth + 1, new Set([...ancestors, id])));
  };
  hierarchy.roots.forEach(id => appendNode(id));
  if (state.collectionError) { note.hidden = false; note.replaceChildren('Showing the last available hierarchy. '); const retry = document.createElement('button'); retry.type = 'button'; retry.className = 'tree-retry'; retry.textContent = 'Retry'; retry.addEventListener('click', () => void loadMappingData()); note.append(retry); } else { note.hidden = true; note.replaceChildren(); }
}
const UNCLASSIFIED_NODE_ID = '__unclassified__';
function mappingsForCollectionNode(nodeId) {
  if (nodeId === UNCLASSIFIED_NODE_ID) return state.mappings.filter(mapping => !assetHasKnownCollection(state.assets.find(asset => asset.id === mapping.itemit_item_id), state.hierarchy));
  return state.mappings.filter(mapping => assetMatchesCollectionNode(state.assets.find(asset => asset.id === mapping.itemit_item_id), state.hierarchy, nodeId));
}
function selectedHierarchyNode() { return state.mappingNodeId; }
function selectionPath() {
  if (state.mappingNodeId === UNCLASSIFIED_NODE_ID) return 'Unclassified';
  return state.hierarchy?.nodes.has(state.mappingNodeId) ? state.hierarchy.path(state.mappingNodeId).join(' › ') : 'Select a category';
}
function renderCollectionTree() {
  const trigger = $('mapping-tree-trigger'); const tree = $('mapping-tree'); const note = $('mapping-hierarchy-note'); const hierarchy = state.hierarchy;
  const treeLoading = (state.mappingLoading && !state.mappingsAvailable) || (state.collectionsLoading && !state.collectionsLoaded);
  $('mapping-search').disabled = treeLoading;
  const hasHierarchy = Boolean(hierarchy?.roots.length);
  trigger.disabled = treeLoading || !hasHierarchy; trigger.classList.toggle('is-loading', treeLoading);
  trigger.textContent = treeLoading ? '' : !hasHierarchy ? 'Collection hierarchy unavailable' : state.mappingNodeId ? selectionPath() : 'All categories';
  trigger.title = treeLoading ? 'Loading collection hierarchy' : state.mappingNodeId ? selectionPath() : 'All categories';
  tree.replaceChildren();
  if (treeLoading) { note.hidden = true; note.replaceChildren(); return; }
  if (!hasHierarchy) {
    note.hidden = false;
    note.replaceChildren('Collection hierarchy is unavailable. ');
    const retry = document.createElement('button'); retry.type = 'button'; retry.className = 'tree-retry'; retry.textContent = 'Retry'; retry.addEventListener('click', () => void loadMappingData()); note.append(retry); return;
  }
  const countFor = id => mappingsForCollectionNode(id).length;
  const appendNode = (id, depth = 0, ancestors = new Set()) => {
    const node = hierarchy.nodes.get(id); if (!node) return;
    const children = (hierarchy.children.get(id) || []).filter(child => !ancestors.has(child)); const branch = children.length > 0;
    const row = document.createElement('div'); row.className = 'mapping-tree-node'; row.classList.toggle('is-selected', state.mappingNodeId === id); row.style.setProperty('--tree-depth', depth);
    const toggle = branch ? document.createElement('button') : document.createElement('span'); toggle.className = branch ? 'tree-toggle' : 'tree-chevron-spacer';
    if (branch) {
      const expanded = state.expandedCollectionIds.has(id); toggle.type = 'button'; toggle.setAttribute('aria-label', `${expanded ? 'Collapse' : 'Expand'} ${node.name}`); toggle.setAttribute('aria-expanded', String(expanded)); toggle.innerHTML = '<svg class="tree-chevron" viewBox="0 0 24 24" aria-hidden="true"><path d="m9 18 6-6-6-6"></path></svg>';
      if (expanded) toggle.classList.add('is-expanded');
      toggle.addEventListener('click', event => { event.stopPropagation(); state.expandedCollectionIds.has(id) ? state.expandedCollectionIds.delete(id) : state.expandedCollectionIds.add(id); renderCollectionTree(); });
    } else toggle.setAttribute('aria-hidden', 'true');
    const select = document.createElement('button'); select.type = 'button'; select.className = 'tree-node-label'; select.setAttribute('role', 'treeitem'); select.setAttribute('aria-level', String(depth + 1)); select.setAttribute('aria-selected', String(state.mappingNodeId === id)); if (branch) select.setAttribute('aria-expanded', String(state.expandedCollectionIds.has(id))); select.title = hierarchy.path(id).join(' › ');
    const label = document.createElement('span'); label.className = 'tree-node-text'; label.textContent = node.name;
    const count = document.createElement('span'); count.className = 'tree-node-count'; count.textContent = `(${countFor(id)})`; count.setAttribute('aria-label', `${countFor(id)} active mappings`);
    select.append(label, count); select.addEventListener('click', () => { state.mappingNodeId = id; state.mappingPage = 0; $('mapping-tree-popover').hidden = true; trigger.setAttribute('aria-expanded', 'false'); renderCollectionTree(); renderMappings(); trigger.focus(); });
    row.append(toggle, select); tree.append(row);
    if (branch && state.expandedCollectionIds.has(id)) children.forEach(child => appendNode(child, depth + 1, new Set([...ancestors, id])));
  };
  hierarchy.roots.forEach(id => appendNode(id));
  const unclassified = countFor(UNCLASSIFIED_NODE_ID);
  if (unclassified) { const row = document.createElement('div'); row.className = 'mapping-tree-node unclassified-node'; row.classList.toggle('is-selected', state.mappingNodeId === UNCLASSIFIED_NODE_ID); const spacer = document.createElement('span'); spacer.className = 'tree-chevron-spacer'; spacer.setAttribute('aria-hidden', 'true'); const select = document.createElement('button'); select.type = 'button'; select.className = 'tree-node-label'; select.setAttribute('role', 'treeitem'); select.setAttribute('aria-selected', String(state.mappingNodeId === UNCLASSIFIED_NODE_ID)); const label = document.createElement('span'); label.className = 'tree-node-text'; label.textContent = 'Unclassified'; const count = document.createElement('span'); count.className = 'tree-node-count'; count.textContent = `(${unclassified})`; count.setAttribute('aria-label', `${unclassified} active mappings`); select.append(label, count); select.addEventListener('click', () => { state.mappingNodeId = UNCLASSIFIED_NODE_ID; state.mappingPage = 0; $('mapping-tree-popover').hidden = true; trigger.setAttribute('aria-expanded', 'false'); renderCollectionTree(); renderMappings(); trigger.focus(); }); row.append(spacer, select); tree.append(row); }
  if (state.collectionError) {
    note.hidden = false;
    note.replaceChildren('Showing the last available hierarchy. ');
    const retry = document.createElement('button'); retry.type = 'button'; retry.className = 'tree-retry'; retry.textContent = 'Retry'; retry.addEventListener('click', () => void loadMappingData()); note.append(retry);
  } else { note.hidden = true; note.replaceChildren(); }
}
function setPageControls(prefix, page, totalPages, onPrevious, onNext) {
  $(`${prefix}-page`).textContent = `Page ${page + 1} of ${totalPages}`;
  $(`${prefix}-previous`).disabled = page === 0; $(`${prefix}-next`).disabled = page >= totalPages - 1;
  $(`${prefix}-previous`).onclick = onPrevious; $(`${prefix}-next`).onclick = onNext;
}
function renderMappingEmptyState(title, description) {
  const container = $('mapping-list'); container.replaceChildren(); container.classList.remove('is-loading', 'soft-loading-list');
  const empty = document.createElement('div'); empty.className = 'mapping-empty-state';
  empty.innerHTML = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M3.5 7.5 12 3l8.5 4.5L12 12 3.5 7.5Z"></path><path d="M3.5 12.25 12 16.75l8.5-4.5M3.5 17 12 21.5l8.5-4.5"></path></svg>';
  const heading = document.createElement('strong'); heading.textContent = title;
  const detail = document.createElement('p'); detail.textContent = description;
  empty.append(heading, detail); container.append(empty);
}
function setMappingPagerVisible(visible) { $('mapping-pager').hidden = !visible; }
function renderMappingTotal() { $('mapping-count').textContent = state.mappingLoading && !state.mappingsAvailable ? '' : `${state.mappings.length} active mappings`; }
function renderLoadingCards(container, kind, message, count) {
  container.replaceChildren(); container.classList.remove('is-loading'); container.classList.add('soft-loading-list');
  const label = document.createElement('p'); label.className = 'soft-loading-message'; label.textContent = message; container.append(label);
  for (let index = 0; index < count; index += 1) { const card = document.createElement('div'); card.className = `soft-skeleton-card ${kind}`; card.setAttribute('aria-hidden', 'true'); card.innerHTML = '<span></span><span></span><span></span>'; container.append(card); }
}
function renderAssets() {
  renderAssetSelection();
  return;
  try {
    renderAssetSelection();
  } catch (error) {
    // A selected-element summary is additive. Never let an unavailable IFC
    // metadata record prevent the normal itemit asset browser from rendering.
    console.warn('[FOBE mapping selection] Unable to render selected IFC context', error);
    const selection = $('asset-selection'); selection.hidden = true; selection.replaceChildren();
  }
  const warning = $('asset-mapping-warning'); warning.replaceChildren();
  if (state.mappingError) { warning.hidden = false; warning.append('Mapping status temporarily unavailable. '); const retry = document.createElement('button'); retry.type = 'button'; retry.className = 'tree-retry'; retry.textContent = 'Retry'; retry.addEventListener('click', () => void loadMappingStatus()); warning.append(retry); } else warning.hidden = true;
  const container = $('unmapped-assets');
  if (state.assetsLoading && !state.assets.length) {
    renderLoadingCards(container, 'asset', 'Loading itemit assets...', 4); $('asset-count').textContent = ''; $('asset-previous').parentElement.hidden = true; setPageControls('asset', 0, 1, () => {}, () => {}); return;
  }
  if (state.assetsError && !state.assets.length) {
    container.replaceChildren(); container.classList.remove('is-loading', 'soft-loading-list'); const message = document.createElement('span'); message.textContent = 'Itemit assets could not be loaded.'; const retry = document.createElement('button'); retry.type = 'button'; retry.className = 'tree-retry'; retry.textContent = 'Retry'; retry.addEventListener('click', () => void loadInventoryAssets()); container.append(message, retry); $('asset-count').textContent = 'Unavailable'; $('asset-previous').parentElement.hidden = true; setPageControls('asset', 0, 1, () => {}, () => {}); return;
  }
  const query = $('asset-search').value.trim().toLowerCase();
  const filtered = availableAssetsForCollectionNode(state.assetNodeId).filter(asset => !query || [asset.name, asset.serial, asset.current_location].some(value => String(value || '').toLowerCase().includes(query)));
  const totalPages = Math.max(1, Math.ceil(filtered.length / PAGE_SIZE)); state.assetPage = Math.min(state.assetPage, totalPages - 1);
  const visible = filtered.slice(state.assetPage * PAGE_SIZE, (state.assetPage + 1) * PAGE_SIZE);
  container.classList.remove('is-loading', 'soft-loading-list'); $('asset-count').textContent = `${filtered.length} assets`; $('asset-previous').parentElement.hidden = false; renderAssetGroup(container, visible);
  setPageControls('asset', state.assetPage, totalPages, () => { state.assetPage -= 1; renderAssets(); }, () => { state.assetPage += 1; renderAssets(); });
}
function renderAssetGroup(container, assets) {
  container.replaceChildren(); if (!assets.length) { container.textContent = 'No itemit assets match these filters.'; return; }
  for (const asset of assets) {
    const card = document.createElement('article'); card.className = 'asset-row';
    const open = document.createElement('button'); open.type = 'button'; open.className = 'asset-row-main'; open.title = 'Open Asset Mapping with this itemit asset selected';
    const mapped = state.mappingsAvailable && mappingForAsset(asset); const shownAsset = mapped ? (verifiedItemitAsset(mapped) || { id: asset.id }) : asset; const mappingStatus = state.mappingsAvailable ? (mapped ? ['Mapped', 'status-confirmed'] : ['Not mapped', 'status-unmapped']) : ['Unknown', 'status-unknown'];
    open.innerHTML = `<span class="card-heading"><span class="card-label">itemit asset</span><strong>${escapeHtml(itemName(shownAsset))}</strong><em class="status-badge ${mappingStatus[1]}">${mappingStatus[0]}</em></span><span class="asset-field"><span>${escapeHtml(assetIdentifierLabel(shownAsset))}</span><code>${escapeHtml(assetIdentifier(shownAsset))}</code></span><span class="asset-field"><span>Location</span><b>${escapeHtml(shownAsset?.current_location || 'Not recorded')}</b></span>`;
    open.addEventListener('click', () => navigateToMapping(asset.id));
    card.append(open);
    const details = assetDetails(shownAsset);
    if (details.length) {
      const more = document.createElement('details'); more.className = 'asset-details';
      more.innerHTML = `<summary>More asset information</summary><dl>${details.map(([label, value]) => `<div><dt>${escapeHtml(label)}</dt><dd>${escapeHtml(value)}</dd></div>`).join('')}</dl>`;
      card.append(more);
    }
    container.append(card);
  }
}
function collectionNames(asset) {
  return (asset?.collection_memberships || asset?.collections || [])
    .map(value => typeof value === 'string' ? value : value?.name)
    .filter(Boolean);
}
function assetDetails(asset) {
  const details = [];
  if (asset?.id) details.push(['itemit ID', asset.id]);
  if (asset?.serial) details.push(['Serial', asset.serial]);
  const collections = collectionNames(asset); if (collections.length) details.push(['Collections', collections.join(', ')]);
  if (typeof asset?.is_active === 'boolean') details.push(['Availability', asset.is_active ? 'Active' : 'Inactive']);
  return details;
}
function renderMappings() {
  const container = $('mapping-list');
  renderMappingTotal();
  if ((state.mappingLoading && !state.mappingsAvailable) || (state.collectionsLoading && !state.collectionsLoaded) || (state.assetsLoading && !state.assetsLoaded)) {
    renderLoadingCards(container, 'mapping', 'Loading mapping results...', 3);
    setMappingPagerVisible(false);
    setPageControls('mapping', 0, 1, () => {}, () => {});
    return;
  }
  const hierarchy = state.hierarchy; const nodeId = selectedHierarchyNode(); const note = $('mapping-hierarchy-note');
  const loadNotice = $('mapping-load-notice');
  if ((state.mappingError && state.mappingsAvailable) || state.assetsError) { loadNotice.hidden = false; loadNotice.replaceChildren(state.mappingError && state.mappingsAvailable ? 'Showing previously loaded mappings. Refresh failed. ' : 'Asset information could not be refreshed. '); const retry = document.createElement('button'); retry.type = 'button'; retry.className = 'tree-retry'; retry.textContent = 'Retry'; retry.addEventListener('click', () => void loadMappingData()); loadNotice.append(retry); } else { loadNotice.hidden = true; loadNotice.replaceChildren(); }
  const selectedMappings = state.showSelectedMapping && state.selectedIfc ? mappingsForSelection(state.mappings, state.selectedIfc.modelKey, state.selectedIfc.ifcGlobalId) : [];
  if (state.mappingError && !state.mappingsAvailable) {
    container.replaceChildren(); container.classList.remove('is-loading', 'soft-loading-list');
    const message = document.createElement('span'); message.textContent = 'Confirmed mappings could not be loaded.';
    const retry = document.createElement('button'); retry.type = 'button'; retry.className = 'tree-retry'; retry.textContent = 'Retry'; retry.addEventListener('click', () => void loadMappingData());
    container.append(message, retry); $('mapping-count').textContent = 'Unavailable'; setMappingPagerVisible(false);
    note.replaceChildren('Mapping status is unavailable. ', retry.cloneNode(true));
    note.lastElementChild.addEventListener('click', () => void loadMappingData());
    setPageControls('mapping', 0, 1, () => {}, () => {});
    return;
  }
  const query = $('mapping-search').value.trim().toLowerCase();
  const filtered = (selectedMappings.length ? selectedMappings : nodeId && hierarchy?.roots.length ? mappingsForCollectionNode(nodeId) : state.mappings).filter(mapping => {
    const asset = verifiedItemitAsset(mapping);
    return !query || [itemName(asset), asset?.serial, mapping.model_key, mapping.ifc_global_id].some(value => String(value || '').toLowerCase().includes(query));
  });
  const totalPages = Math.max(1, Math.ceil(filtered.length / PAGE_SIZE)); state.mappingPage = Math.min(state.mappingPage, totalPages - 1); const visible = filtered.slice(state.mappingPage * PAGE_SIZE, (state.mappingPage + 1) * PAGE_SIZE);
  container.replaceChildren(); container.classList.remove('is-loading', 'soft-loading-list');
  if (!state.collectionError && hierarchy?.roots.length) note.hidden = true;
  if (!visible.length) {
    renderMappingEmptyState(query ? 'No matching results' : 'No active mappings', query ? 'Try a different search term.' : nodeId ? 'There are no active mappings under this category.' : 'There are no active mappings yet.');
    setMappingPagerVisible(false);
  }
  for (const mapping of visible) {
    const asset = verifiedItemitAsset(mapping);
    const element = verifiedIfcElement(mapping, state.ifcElements.get(mapping.model_key)?.get(mapping.ifc_global_id));
    const ifcType = element?.ifcType || mapping.ifc_type || 'IFC type unavailable';
    const ifcName = fullIfcDisplayName(mapping, element);
    const displayName = mappingDisplayName(mapping, asset, element);
    const card = document.createElement('article'); card.className = 'mapping-row';
    const open = document.createElement('button'); open.className = 'mapping-row-main'; open.type = 'button'; open.title = 'Locate this confirmed mapping in the 3D model';
    open.innerHTML = `<span class="mapping-section mapping-summary"><span class="card-heading"><span class="card-label">Mapping display name</span><strong>${escapeHtml(displayName)}</strong><em class="status-badge status-confirmed">Mapped</em></span></span><span class="mapping-section mapping-asset"><span class="card-label">Linked itemit asset</span><strong>${escapeHtml(itemName(asset))}</strong><span class="asset-field"><span>${escapeHtml(assetIdentifierLabel(asset || { id: mapping.itemit_item_id }))}</span><code>${escapeHtml(assetIdentifier(asset || { id: mapping.itemit_item_id }))}</code></span>${asset?.current_location ? `<span class="asset-field"><span>Location</span><b>${escapeHtml(asset.current_location)}</b></span>` : ''}</span><span class="mapping-section mapping-ifc"><span class="card-label">Linked IFC element</span><strong>${escapeHtml(ifcName || 'IFC name unavailable')}</strong><span class="ifc-type">${escapeHtml(ifcType)}</span><span class="ifc-metadata"><span><b>Model</b>${escapeHtml(modelName(mapping.model_key))}</span><span><b>GlobalId</b><code>${escapeHtml(mapping.ifc_global_id)}</code></span></span></span>`;
    const locate = document.createElement('button'); locate.className = 'locate-action'; locate.type = 'button'; locate.innerHTML = `<svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="12" r="5"></circle><path d="M12 3v4M12 17v4M3 12h4M17 12h4"></path></svg><span>Locate in 3D</span><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M5 12h13M13 6l6 6-6 6"></path></svg>`;
    const locateMapping = () => void focusMapping(mapping, asset);
    open.addEventListener('click', locateMapping); locate.addEventListener('click', locateMapping);
    card.append(open, locate); container.append(card);
  }
  setMappingPagerVisible(filtered.length > PAGE_SIZE);
  setPageControls('mapping', state.mappingPage, totalPages, () => { state.mappingPage -= 1; renderMappings(); }, () => { state.mappingPage += 1; renderMappings(); });
}
async function focusMapping(mapping, asset) {
  const indexedElement = state.ifcElements.get(mapping.model_key)?.get(mapping.ifc_global_id);
  const ifcType = indexedElement?.ifcType || mapping.ifc_type || 'Unknown IFC type';
  const trace = (event, detail = {}) => console.info('[FOBE mapping focus]', { event, modelKey: mapping.model_key, ifcGlobalId: mapping.ifc_global_id, ifcType, ...detail });
  trace('requested');
  if (!catalog.some(entry => entry.key === mapping.model_key)) {
    status(`Incorrect model: this mapping refers to unknown model \"${mapping.model_key}\".`);
    return;
  }
  const model = await switchModel(mapping.model_key);
  if (!model || model.modelId !== mapping.model_key) {
    status(`Incorrect model or model unavailable: \"${mapping.model_key}\" could not be loaded.`);
    return;
  }
  let resolvedLocalId;
  try {
    [resolvedLocalId] = await model.getLocalIdsByGuids([mapping.ifc_global_id]);
  } catch (error) {
    console.warn('[FOBE mapping focus]', { event: 'guid-lookup-failed', modelKey: mapping.model_key, ifcGlobalId: mapping.ifc_global_id, ifcType, error: error.message });
    status(`IFC GlobalId lookup failed for \"${mapping.ifc_global_id}\" in model \"${mapping.model_key}\".`);
    return;
  }
  const localId = state.ids.get(mapping.model_key)?.get(mapping.ifc_global_id);
  const geometryAvailable = localId != null;
  trace('resolved', { resolvedLocalId: resolvedLocalId ?? null, geometryLocalId: localId ?? null, geometryAvailable });
  if (isNonGeometricIfcDefinition(indexedElement)) {
    status(`Cannot locate \"${mapping.ifc_global_id}\": ${ifcType} is an IFC type definition and has no physical geometry.`);
    trace('non-renderable-definition', { focusSuccess: false, highlightSuccess: false });
    return;
  }
  if (!geometryAvailable) {
    status(`Geometry unavailable: \"${mapping.ifc_global_id}\" has no renderable geometry in model \"${mapping.model_key}\".`);
    trace('geometry-unavailable', { focusSuccess: false, highlightSuccess: false });
    return;
  }
  try {
    state.suppressViewerSelection = true;
    const focus = await state.picker.locate(model, localId);
    trace('focused', { boxSource: focus.boxSource, boundingBoxDimensions: focus.dimensions, focusRadius: focus.radius, focusSuccess: true });
    trace('highlighted', { highlightSuccess: true });
  } catch (error) {
    if (error.code === 'GEOMETRY_UNAVAILABLE') {
      status(`Geometry unavailable: \"${mapping.ifc_global_id}\" has no renderable geometry in model \"${mapping.model_key}\".`);
    } else if (error.code === 'CAMERA_FAILURE') {
      status(`Camera control failure: unable to focus \"${mapping.ifc_global_id}\".`);
    } else {
      status(`Unable to focus the mapped IFC element: ${error.message}`);
    }
    trace('locate-failed', { focusSuccess: false, highlightSuccess: false, error: error.message });
    return;
  } finally {
    state.suppressViewerSelection = false;
  }
  selectIfcContext(mapping.model_key, mapping.ifc_global_id);
  $('selected-element').textContent = `${itemName(asset)} ↔ ${mapping.ifc_global_id}`;
  return true;
}
function navigateToMapping(assetId) {
  const url = new URL('./asset-mapping.html', window.location.href);
  url.searchParams.set('asset_id', assetId);
  window.location.assign(url);
}
function navigateToIfcMapping({ modelKey, ifcGlobalId }) {
  const url = new URL('./asset-mapping.html', window.location.href);
  url.searchParams.set('model_key', modelKey);
  url.searchParams.set('ifc_global_id', ifcGlobalId);
  window.location.assign(url);
}
function escapeHtml(value) { const node = document.createElement('span'); node.textContent = String(value); return node.innerHTML; }
async function setView(type) {
  const model = state.models.get(state.activeKey); if (!model) return; if (type === 'reset') return frameModel(model);
  const sphere = model.box.getBoundingSphere(new THREE.Sphere()); const center = sphere.center; const distance = Math.max(sphere.radius * 2.5, 10);
  const positions = {
    front: [center.x, center.y + distance * .25, center.z + distance],
    back: [center.x, center.y + distance * .25, center.z - distance],
    left: [center.x - distance, center.y + distance * .25, center.z],
    right: [center.x + distance, center.y + distance * .25, center.z],
    top: [center.x, center.y + distance, center.z]
  };
  const position = positions[type] || positions.front;
  await state.viewer.world.camera.controls.setLookAt(...position, center.x, center.y, center.z, true); await state.viewer.fragments.core.update(true);
}
function setSideTab(id) {
  for (const pane of document.querySelectorAll('.browser-pane')) pane.hidden = pane.id !== id;
  for (const tab of document.querySelectorAll('[data-side-tab]')) { const active = tab.dataset.sideTab === id; tab.classList.toggle('active', active); tab.setAttribute('aria-selected', String(active)); }
}
function populateFilters() {
  state.hierarchy = createCollectionHierarchy(state.collections);
  if (state.mappingNodeId && state.mappingNodeId !== UNCLASSIFIED_NODE_ID && !state.hierarchy.nodes.has(state.mappingNodeId)) state.mappingNodeId = null;
  if (state.assetNodeId && !state.hierarchy.nodes.has(state.assetNodeId)) state.assetNodeId = null;
  renderCollectionTree(); renderAssetCollectionTree();
}
async function loadMappingData() {
  await Promise.allSettled([loadInventoryAssets(), loadCollections(), loadMappingStatus(), loadPendingMappingReviews()]);
}
function loadInventoryAssets() {
  if (inventoryTask) return inventoryTask;
  inventoryTask = (async () => {
  state.assetsLoading = true; state.assetsError = null; renderAssets();
  try { state.assets = await getAssets(); state.assetsLoaded = true; }
  catch (error) { state.assetsError = error; console.warn('Itemit inventory is unavailable.', error); }
  finally { state.assetsLoading = false; renderAssetCollectionTree(); renderAssets(); renderMappings(); }
  })().finally(() => { inventoryTask = null; });
  return inventoryTask;
}
function loadCollections() {
  if (collectionsTask) return collectionsTask;
  collectionsTask = (async () => {
  state.collectionsLoading = true; state.collectionError = null; renderCollectionTree(); renderAssetCollectionTree();
  try { state.collections = await getCollections(); state.hierarchy = createCollectionHierarchy(state.collections); state.collectionsLoaded = true; }
  catch (error) { state.collectionError = error; console.warn('Itemit collection hierarchy is unavailable.', error); }
  finally {
    state.collectionsLoading = false;
    if (state.mappingNodeId && state.mappingNodeId !== UNCLASSIFIED_NODE_ID && !state.hierarchy?.nodes.has(state.mappingNodeId)) state.mappingNodeId = null;
    if (state.assetNodeId && !state.hierarchy?.nodes.has(state.assetNodeId)) state.assetNodeId = null;
    renderCollectionTree(); renderAssetCollectionTree(); renderAssets(); renderMappings();
  }
  })().finally(() => { collectionsTask = null; });
  return collectionsTask;
}
function loadMappingStatus({ invalidate = false } = {}) {
  if (mappingTask) { if (invalidate) mappingDirty = true; return mappingTask; }
  mappingTask = (async () => {
    state.mappingLoading = true; state.mappingError = null; renderCollectionTree(); renderAssets(); renderMappings();
    do {
      mappingDirty = false;
      try { const mappings = await getMappings(); if (!Array.isArray(mappings) || mappings.some(row => !row || typeof row.model_key !== 'string' || typeof row.ifc_global_id !== 'string')) throw new Error('Invalid mapping response'); if (!mappingDirty) { state.mappings = mappings; state.mappingsAvailable = true; } }
      catch (error) { if (!mappingDirty) { state.mappingError = error; console.warn('Confirmed mapping status is unavailable.', error); } }
    } while (mappingDirty);
    state.mappingLoading = false; renderCollectionTree(); renderAssetCollectionTree(); renderAssets(); renderMappings();
  })().finally(() => { mappingTask = null; });
  return mappingTask;
}
function loadPendingMappingReviews() {
  if (reviewTask) return reviewTask;
  reviewTask = (async () => {
    state.reviewStatusLoading = true; state.reviewStatusKnown = false; renderAssetSelection();
    try {
      const rows = await getPendingVerification();
      if (!Array.isArray(rows)) throw new Error('Invalid mapping review response');
      state.pendingReviews = rows; state.reviewStatusKnown = true;
    } catch (error) {
      state.pendingReviews = []; console.warn('Mapping review status is unavailable.', error);
    } finally {
      state.reviewStatusLoading = false; renderAssetSelection();
    }
  })().finally(() => { reviewTask = null; });
  return reviewTask;
}
let ifcMetadataVersion = 0;
let ifcMetadataStale = false;
async function loadIfcMetadata({ refresh = false } = {}) {
  const version = ++ifcMetadataVersion;
  try {
    const { manifest, indexes, revision } = await loadIfcIndexes(undefined, { forceRefresh: refresh });
    if (version !== ifcMetadataVersion) return;
    catalog = catalogFromIndexes(manifest, indexes);
    state.ifcRevision = revision;
    const selected = $('model-select').value;
    $('model-select').replaceChildren(...catalog.map(model => new Option(model.name, model.key)));
    if (catalog.some(model => model.key === selected)) $('model-select').value = selected;
    modelPicker.refresh();
    state.ifcElements = new Map([...indexes].map(([key, index]) => [
      key,
      new Map(index.elements.map(element => [element.identity.globalId, element]))
    ]));
    if (ifcMetadataStale) { ifcMetadataStale = false; status('IFC inventory reloaded; fragment geometry is not verified.'); }
    if (refresh) { renderMappings(); renderAssetSelection(); if (state.viewer && $('model-select').value) await switchModel($('model-select').value); }
  } catch (error) {
    if (version !== ifcMetadataVersion) return;
    if (!catalog.length) throw error;
    { ifcMetadataStale = true; status('IFC inventory is out of date. Previously loaded 3D geometry remains available.'); }
    // Geometry resolution still works when the static index is unavailable;
    // only the IFC-type-specific error message is unavailable.
    console.warn('[FOBE mapping focus] IFC metadata unavailable', { error: error.message });
  }
}
async function handleViewerSelection(model, localId) {
  if (state.suppressViewerSelection) return;
  const requestVersion = ++state.selectionVersion;
  let ifcGlobalId;
  try { [ifcGlobalId] = await model.getGuidsByLocalIds([localId]); }
  catch (error) { console.warn('[FOBE mapping selection] GlobalId lookup failed', { modelKey: model?.modelId, localId, error: error.message }); return; }
  if (requestVersion !== state.selectionVersion) return;
  $('selected-element').textContent = ifcGlobalId ? `Selected IFC GlobalId: ${ifcGlobalId}` : 'Selected model element';
  if (!ifcGlobalId || !model?.modelId) { clearIfcContext(); return; }
  state.selectedIfc = { modelKey: model.modelId, ifcGlobalId, version: requestVersion };
  state.showSelectedMapping = true;
  state.mappingPage = 0;
  $('mapping-search').value = '';
  renderMappings();
  setSideTab('assets-pane');
  renderAssets();
}
async function start() {
  initializeAssetInventoryPanel();
  const viewerRefresh = createViewerRefresh({ loadInventory: () => loadIfcMetadata({ refresh: true }), loadMappings: () => loadMappingData() });
  const refreshButton = $('refresh-view'); refreshButton.setAttribute('aria-label', 'Refresh view');
  refreshButton.addEventListener('click', async () => { if (refreshButton.disabled) return; refreshButton.disabled = true; try { await viewerRefresh(); $('model-last-refreshed').textContent = `Last refreshed: ${new Intl.DateTimeFormat(undefined, { hour: 'numeric', minute: '2-digit', second: '2-digit' }).format(new Date())}`; } finally { refreshButton.disabled = false; } });
  const mappingNotice = document.createElement('p'); mappingNotice.id = 'mapping-load-notice'; mappingNotice.className = 'pane-help'; mappingNotice.setAttribute('role', 'status'); mappingNotice.hidden = true; $('mapping-list').before(mappingNotice);
  window.addEventListener('storage', event => {
    if (event.key === MAPPING_INVALIDATION_KEY) { void loadMappingStatus({ invalidate: true }); void loadPendingMappingReviews(); }
    if (event.key === IFC_REFRESH_KEY) {
      void loadIfcMetadata({ refresh: true });
    }
  });
  window.addEventListener('pageshow', event => { if (event.persisted) { void loadMappingData(); void loadIfcMetadata({ refresh: true }); } });
  void loadMappingData();
  catalog.forEach(model => $('model-select').add(new Option(model.name, model.key))); modelPicker.refresh();
  $('model-select').addEventListener('change', () => { clearIfcContext(); void switchModel($('model-select').value); });
  $('asset-search').addEventListener('input', () => { state.assetPage = 0; renderAssets(); });
  $('asset-tree-trigger').addEventListener('click', () => {
    if (state.mappingLoading || !$('asset-tree').childElementCount) return;
    const popover = $('asset-tree-popover'); popover.hidden = !popover.hidden; $('asset-tree-trigger').setAttribute('aria-expanded', String(!popover.hidden));
    if (!popover.hidden) requestAnimationFrame(() => ($('asset-tree').querySelector('[aria-selected="true"]') || $('asset-tree').querySelector('.asset-tree-node-label'))?.focus());
  });
  $('asset-tree-expand').addEventListener('click', () => { state.expandedAssetCollectionIds = new Set(state.hierarchy?.nodes.keys() || []); renderAssetCollectionTree(); });
  $('asset-tree-collapse').addEventListener('click', () => { state.expandedAssetCollectionIds.clear(); renderAssetCollectionTree(); });
  $('asset-tree-clear').addEventListener('click', () => { state.assetNodeId = null; state.assetPage = 0; $('asset-tree-popover').hidden = true; $('asset-tree-trigger').setAttribute('aria-expanded', 'false'); renderAssetCollectionTree(); renderAssets(); });
  $('mapping-search').addEventListener('input', () => { state.mappingPage = 0; renderMappings(); });
  $('mapping-tree').addEventListener('click', event => { if (event.target.closest('.tree-node-label')) state.showSelectedMapping = false; }, true);
  $('mapping-tree-clear').addEventListener('click', () => { state.showSelectedMapping = false; }, true);
  $('mapping-tree-trigger').addEventListener('click', () => {
    if (state.mappingLoading || !$('mapping-tree').childElementCount) return;
    const popover = $('mapping-tree-popover'); popover.hidden = !popover.hidden;
    $('mapping-tree-trigger').setAttribute('aria-expanded', String(!popover.hidden));
    if (!popover.hidden) requestAnimationFrame(() => ($('mapping-tree').querySelector('[aria-selected="true"]') || $('mapping-tree').querySelector('.tree-node-label'))?.focus());
  });
  $('mapping-tree-expand').addEventListener('click', () => { state.expandedCollectionIds = new Set(state.hierarchy?.nodes.keys() || []); renderCollectionTree(); });
  $('mapping-tree-collapse').addEventListener('click', () => { state.expandedCollectionIds.clear(); renderCollectionTree(); });
  $('mapping-tree-clear').addEventListener('click', () => { state.mappingNodeId = null; state.mappingPage = 0; $('mapping-tree-popover').hidden = true; $('mapping-tree-trigger').setAttribute('aria-expanded', 'false'); renderCollectionTree(); renderMappings(); });
  document.addEventListener('keydown', event => {
    if (event.key !== 'Escape') return;
    if (!$('mapping-tree-popover').hidden) { $('mapping-tree-popover').hidden = true; $('mapping-tree-trigger').setAttribute('aria-expanded', 'false'); $('mapping-tree-trigger').focus(); }
    if (!$('asset-tree-popover').hidden) { $('asset-tree-popover').hidden = true; $('asset-tree-trigger').setAttribute('aria-expanded', 'false'); $('asset-tree-trigger').focus(); }
  });
  document.addEventListener('pointerdown', event => {
    const mappingFilter = document.querySelector('.collection-tree-filter'); const assetFilter = document.querySelector('.asset-collection-filter');
    if (mappingFilter && !mappingFilter.contains(event.target) && !$('mapping-tree-popover').hidden) { $('mapping-tree-popover').hidden = true; $('mapping-tree-trigger').setAttribute('aria-expanded', 'false'); }
    if (assetFilter && !assetFilter.contains(event.target) && !$('asset-tree-popover').hidden) { $('asset-tree-popover').hidden = true; $('asset-tree-trigger').setAttribute('aria-expanded', 'false'); }
  });
  document.querySelectorAll('[data-view]').forEach(button => button.addEventListener('click', () => void setView(button.dataset.view))); document.querySelectorAll('[data-side-tab]').forEach(button => button.addEventListener('click', () => setSideTab(button.dataset.sideTab)));
  const exportButton = $('export-mappings-csv');
  const exportNotice = document.createElement('p'); exportNotice.className = 'pane-help export-notice'; exportNotice.setAttribute('role', 'status'); exportNotice.setAttribute('aria-live', 'polite'); exportNotice.hidden = true; exportButton.after(exportNotice);
  exportButton.textContent = 'Export Excel Report';
  exportButton.addEventListener('click', async event => {
    const button = event.currentTarget;
    if (button.disabled) return;
    button.disabled = true; button.setAttribute('aria-busy', 'true'); button.innerHTML = '<span class="export-spinner" aria-hidden="true"></span><span>Generating report...</span>'; exportNotice.hidden = true;
    try {
      const { blob, filename } = await downloadMappedAssetsCsv('complete', 'xlsx', true);
      const signature = new Uint8Array(await blob.slice(0, 4).arrayBuffer()); if (signature[0] !== 0x50 || signature[1] !== 0x4b || signature[2] !== 3 || signature[3] !== 4) throw new Error(`The gateway returned an invalid Excel file (${blob.type || 'unknown content type'}). Check binary forwarding and reload the application.`);
      const url = URL.createObjectURL(blob); const link = document.createElement('a');
      const day = new Intl.DateTimeFormat('en-CA', { timeZone: 'Asia/Kuala_Lumpur', year: 'numeric', month: '2-digit', day: '2-digit' }).format(new Date());
      link.href = url; link.download = filename || `Complete_Asset_Register_${day}.xlsx`; document.body.append(link); link.click(); link.remove(); setTimeout(() => URL.revokeObjectURL(url), 0);
      exportNotice.textContent = 'Excel report download started.'; exportNotice.classList.remove('is-error');
    } catch (error) { exportNotice.textContent = error.message || 'Unable to export the Excel report.'; exportNotice.classList.add('is-error'); }
    finally { exportNotice.hidden = false; button.disabled = false; button.removeAttribute('aria-busy'); button.textContent = 'Export Excel Report'; }
  });
  try {
    await loadIfcMetadata();
    state.viewer = await createIfcViewer($('viewer'));
    state.picker = setupModelPicker({ viewer: state.viewer, getActiveModel: () => state.models.get(state.activeKey), onSelected: (model, localId) => { void handleViewerSelection(model, localId); } });
    renderCollectionTree(); renderAssetCollectionTree(); renderAssets(); renderMappings();
    await switchModel('building');
  } catch (error) {
    status(error.message); $('viewer-overlay').textContent = `Viewer failed to start: ${error.message}`;
  }
}
void start();
