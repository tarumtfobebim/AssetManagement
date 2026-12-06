import { renderIfcProperties } from './ifc-properties.js';
import { attachCopyField } from './copy-field.js';
import { renderAdditionalProperties } from './additional-properties.js';
import { matchesMappingState } from './mapping-selection.js';
import './style.css';
import './shared-components.css';
import { createMapping, getRooms, getAsset, getAssets, getCollections, getMappingStatus, getMappings, updateDisplayName, refreshCapability, startRefresh, getRefreshStatus, verificationCapability, getPendingVerification, verifyMapping, resolutionCapability, unlinkMapping, getMappingManagement, establishBaseline, IFC_REFRESH_KEY, displayError } from './api.js';
import { configureRooms, configureRoomsUnavailable, effectiveRoom, roomLabel, roomCompatibility, roomFilterWarning, roomRecommended, locationFilterKey } from './room-resolution.js';
import { runRefresh } from './refresh-workflow.js';
import { setupChangeReview } from './change-review-ui.js';
import { isExcludedIfcEntity, loadIfcIndexes, resolveMappingIdentity, shouldDisplayIfcInMappingList } from './ifc-index.js';
import { createSubmissionGuard, submitMappingEntries } from './confirmation-workflow.js';
import { makeSearchableSelect } from './searchable-select.js';
import { mappingDisplayName as presentMappingName, verifiedIfcElement, verifiedItemitAsset, formatOptional } from './mapping-presentation.js';

const $ = id => document.getElementById(id);
const refreshMetadata = document.createElement('p');
refreshMetadata.className = 'index-state';
refreshMetadata.textContent = 'Loading inventory data...';
document.querySelector('.header-metadata').append(refreshMetadata);
const fragmentRegistration = document.createElement('p'); fragmentRegistration.className = 'fragment-registration'; fragmentRegistration.setAttribute('role', 'status'); fragmentRegistration.hidden = true;
document.querySelector('.header-metadata').append(fragmentRegistration);
const roomConfigurationNotice = document.createElement('p'); roomConfigurationNotice.className = 'message error'; roomConfigurationNotice.setAttribute('role', 'alert'); roomConfigurationNotice.hidden = true;
document.querySelector('.asset-panel .panel-heading').after(roomConfigurationNotice);
let refreshWorkflowRunning = false;
let roomConfigurationStatus = 'loading';
let startupPromise;
let changeReview;
let pendingReviews = [];
let reviewKnown = false;
let maintenanceAuthorized = false;
let management = null, managementVersion = 0, resolutionAllowed = false, pendingUnmap = null;
const els = Object.fromEntries(['model', 'ifc-query', 'ifc-scope', 'ifc-status', 'ifc-filter-toggle', 'ifc-filter-panel', 'ifc-list', 'ifc-count', 'ifc-previous', 'ifc-next', 'ifc-page', 'clear-ifc-filters', 'single-mode', 'batch-mode', 'mode-label', 'select-visible', 'select-visible-label', 'review-empty', 'single-review', 'review-guidance', 'ifc-card', 'asset-card', 'batch-queue', 'batch-progress', 'assign', 'confirm', 'unmap', 'clear-batch', 'asset-query', 'location', 'collection', 'asset-status', 'asset-filter-toggle', 'asset-filter-panel', 'clear-asset-filters', 'active-filters', 'asset-list', 'asset-count', 'previous', 'next', 'page', 'message', 'index-state', 'refresh-data', 'refresh-indicator'].map(id => [id, $(id)]));
const selectControls = Object.fromEntries(['model', 'ifc-scope', 'ifc-status', 'location', 'collection', 'asset-status'].map(id => [id, makeSearchableSelect(els[id], { placeholder: 'Choose an option', searchable: false })]));
const state = { indexes: new Map(), assets: [], collections: [], mappings: [], mode: 'single', selectedIfc: null, selectedAsset: null, batch: [], apiAvailable: false, mappingsAvailable: false, page: 0, ifcPage: 0, editingDisplayName: false, isSubmitting: false, isUnmapping: false, isRefreshing: false, ifcLoading: false, ifcRefreshing: false, assetsLoading: true, mappingsLoading: true, ifcLoaded: false, assetsLoaded: false, mappingsLoaded: false, ifcError: null, assetsError: null, collectionsError: null, mappingsError: null, lastInventoryRefresh: null };
// Temporary selections belong only to the current mode and are never persisted.
const expandedDetails = { single: new Set(), batch: new Set() };
let selectionVersion = 0;
function rememberDetails(details, key) {
  details.open = expandedDetails[state.mode].has(key);
  const mode = state.mode;
  details.addEventListener('toggle', () => details.open ? expandedDetails[mode].add(key) : expandedDetails[mode].delete(key));
}
const discardDialog = document.createElement('dialog');
discardDialog.className = 'discard-dialog';
discardDialog.setAttribute('aria-labelledby', 'discard-title');
discardDialog.setAttribute('aria-describedby', 'discard-message');
discardDialog.innerHTML = `<form method="dialog"><h2 id="discard-title">Discard unconfirmed assignments?</h2><p id="discard-message"></p><div class="discard-actions"><button class="secondary" value="stay" autofocus>Stay in current mode</button><button value="discard">Discard &amp; switch</button></div></form>`;
document.body.append(discardDialog);
function applyMode(mode) {
  if (state.isSubmitting || state.isUnmapping) return;
  selectionVersion++; managementVersion++; management = null;
  state.selectedIfc = null; state.selectedAsset = null; state.batch = [];
  expandedDetails.single.clear(); expandedDetails.batch.clear(); state.editingDisplayName = false;
  state.mode = mode;
  els['single-mode'].classList.toggle('active', mode === 'single'); els['batch-mode'].classList.toggle('active', mode === 'batch'); els['mode-label'].textContent = mode === 'single' ? 'Single' : 'Batch';
  message(); render();
}
function switchMode(mode, afterSwitch = () => {}) {
  if (state.isSubmitting || state.isUnmapping || discardDialog.open) return;
  if (mode === state.mode) { afterSwitch(); return; }
  const count = state.mode === 'batch' ? state.batch.filter(entry => entry.asset).length : 0;
  if (!count) { applyMode(mode); afterSwitch(); return; }
  discardDialog.querySelector('#discard-message').textContent = `You have ${count} unconfirmed assignment${count === 1 ? '' : 's'}. Switching modes will clear these assignments and make the assets available again.`;
  discardDialog.returnValue = 'stay';
  discardDialog.addEventListener('close', () => { if (discardDialog.returnValue === 'discard') { applyMode(mode); afterSwitch(); } }, { once: true });
  discardDialog.showModal();
}
const runMappingSubmission = createSubmissionGuard();
const runUnmapping = createSubmissionGuard();
const PAGE_SIZE = 25;
const locationKey = locationFilterKey;
const text = value => typeof value === 'string' && value.trim() ? value.trim() : 'Not available';
const identity = element => element?.identity?.globalId ? element.identity : null;
const keyOf = element => { const id = identity(element); return id && `${id.modelKey}:${id.globalId}`; };
const isActiveMapping = mapping => mapping?.is_mapped === true || (mapping && !Object.hasOwn(mapping, 'is_mapped') && mapping.mapping_status === 'CONFIRMED');
const mappingFor = element => { const id = identity(element); return id && state.mappings.find(row => row.model_key === id.modelKey && row.ifc_global_id === id.globalId && isActiveMapping(row)); };
const isConfirmed = element => Boolean(mappingFor(element));
const isAvailableForNewMapping = element => !isExcludedIfcEntity(element?.ifcType);

function message(value = '', tone = '') { els.message.textContent = value; els.message.className = `message ${tone}`; }
function setFragmentRegistration(outcome) {
  if (!outcome || outcome.status === 'SUCCESS') { fragmentRegistration.hidden = true; fragmentRegistration.textContent = ''; return; }
  const reason = outcome.reason ? `: ${outcome.reason}` : '';
  fragmentRegistration.textContent = `Fragment registration: ${String(outcome.status || 'unknown').replaceAll('_', ' ').toLowerCase()}${reason}.`;
  fragmentRegistration.hidden = false;
}
function setSyncStatuses(job) {
  setFragmentRegistration(job?.fragment_outcome);
  if (job && !['COMPLETED', 'PARTIALLY_COMPLETED', 'FAILED'].includes(job.status)) {
    setInventoryStatus('Synchronizing data...', { loading: true });
  }
}
function setInventoryStatus(text, { loading = false, retry = false } = {}) {
  refreshMetadata.replaceChildren();
  if (loading) { const spinner = document.createElement('span'); spinner.className = 'inventory-status-spinner'; spinner.setAttribute('aria-hidden', 'true'); refreshMetadata.append(spinner); }
  refreshMetadata.append(document.createTextNode(text));
  if (retry) { const button = retryButton('inventory data', () => void refreshWorkspace()); button.classList.add('inventory-status-retry'); refreshMetadata.append(button); }
}
function updateInventoryStatus() {
  const loading = state.ifcLoading || state.assetsLoading || state.mappingsLoading || state.isRefreshing;
  if (loading) { setInventoryStatus('Loading inventory data...', { loading: true }); return; }
  if (state.ifcError || state.assetsError || state.collectionsError || state.mappingsError) { setInventoryStatus('Unable to refresh inventory', { retry: true }); return; }
  if (state.lastInventoryRefresh) setInventoryStatus(`Inventory loaded ${formatRefreshedAt(state.lastInventoryRefresh)}`);
}
function retryButton(label, action) { const button = document.createElement('button'); button.type = 'button'; button.className = 'loading-retry'; button.textContent = 'Retry'; button.setAttribute('aria-label', `Retry ${label}`); button.addEventListener('click', action); return button; }
function renderLoadingList(node) { node.replaceChildren(); }
function escape(value) { const node = document.createElement('span'); node.textContent = String(value); return node.innerHTML; }
// IFC labels are source data: preserve them exactly, including colons,
// parenthetical text, and whitespace used by the originating model.
function elementName(element) { return element?.name || 'Unnamed IFC element'; }
function mappingDisplayName(mapping, element) {
  return presentMappingName(mapping, state.selectedAsset, element);
}
function shortId(value) { const source = String(value || ''); return source.length > 14 ? `${source.slice(0, 8)}…${source.slice(-5)}` : source || 'Not available'; }
function formatIfcType(value) {
  const names = { BUILDINGELEMENTPROXY: 'Building Element Proxy', FURNISHINGELEMENT: 'Furnishing Element', FURNITURETYPE: 'Furniture Type', WALLSTANDARDCASE: 'Wall Standard Case', BUILDINGELEMENTPROXYTYPE: 'Building Element Proxy Type', FLOWTERMINAL: 'Flow Terminal', LIGHTFIXTURE: 'Light Fixture', CURTAINWALL: 'Curtain Wall', BUILDINGSTOREY: 'Building Storey' };
  const key = String(value || '').replace(/^IFC/, ''); return names[key] || (key ? `${key[0]}${key.slice(1).toLowerCase()}` : 'Unknown IFC type');
}
function setRecord(node, { title, primary, facts = [], identifier, details = [] }) {
  details = details.map(detail => ({ ...detail, value: formatOptional(detail.value) || 'Not provided' }));
  const identityRow = identifier ? `<div class="record-identifier"><span>${escape(identifier.label)}</span><code title="${escape(identifier.value)}">${escape(shortId(identifier.value))}</code><button type="button" class="copy-id" data-copy="${escape(identifier.value)}" aria-label="Copy ${escape(identifier.label)}">Copy</button></div>` : '';
  node.innerHTML = `<span class="record-label">${escape(title)}</span><strong>${escape(primary)}</strong><div class="record-facts">${facts.filter(Boolean).map(fact => `<span>${escape(fact)}</span>`).join('')}</div>${identityRow}${details.length ? `<section class="record-details"><h4>Details</h4>${details.map(detail => `<div class="property-field${/GlobalId|UUID|Description|Location|Collections/i.test(detail.label) ? ' property-wide' : ''}"><span>${escape(detail.label)}</span><code>${escape(detail.value)}</code>${detail.copy ? `<button type="button" class="copy-id" data-copy="${escape(detail.value)}" aria-label="Copy ${escape(detail.label)}">⧉</button>` : ''}</div>`).join('')}</section>` : ''}`;
  const detail = node.querySelector('details'); if (detail) rememberDetails(detail, node.id);
  node.querySelectorAll('[data-copy]').forEach(button => attachCopyField(button, button.dataset.copy, button.getAttribute('aria-label').replace(/^Copy /, '')));
}
function provided(value) { return value === null || value === undefined || (typeof value === 'string' && !value.trim()) ? 'Not provided' : String(value); }
function creationDate(value) { if (!value) return ''; const date = new Date(value); return Number.isNaN(date.getTime()) ? '' : date.toLocaleString(); }
const ifcDisplayFields = new Set(['Manufacturer', 'Brand', 'Model number', 'Serial number', 'Reference', 'Fire rating', 'Load bearing', 'Is external', 'Material', 'Width', 'Height', 'Length', 'Depth']);
function ifcDisplayProperties(element) { return Object.entries(element.properties || {}).filter(([label, value]) => ifcDisplayFields.has(label) && formatOptional(value) !== '' && ['string', 'number', 'boolean'].includes(typeof value)); }
function formatIndexedAt(value) { const date = new Date(value); return Number.isNaN(date.getTime()) ? 'timestamp unavailable' : new Intl.DateTimeFormat(undefined, { month: 'short', day: 'numeric', year: 'numeric', hour: 'numeric', minute: '2-digit', hour12: false, timeZone: 'UTC', timeZoneName: 'short' }).format(date); }
function formatRefreshedAt(value) { return new Intl.DateTimeFormat(undefined, { hour: 'numeric', minute: '2-digit', second: '2-digit' }).format(value); }
function refreshConfirm() {
  const valid = entry => entry.element && entry.asset && roomCompatibility(identity(entry.element)?.modelKey, entry.asset.current_location) === 'same' && !entry.element._sourceMissing && !entry.asset._sourceMissing && !isConfirmed(entry.element) && !state.mappings.some(mapping => isActiveMapping(mapping) && mapping.itemit_item_id === entry.asset.id) && isAvailableForNewMapping(entry.element);
  const active = state.mode === 'batch' ? state.batch.filter(valid) : valid({ element: state.selectedIfc, asset: state.selectedAsset }) ? [{ element: state.selectedIfc, asset: state.selectedAsset }] : [];
  // Inventory can be read without Firestore, but mapping writes require a
  // successful mapping read so existing confirmed mappings remain protected.
  els.confirm.disabled = !maintenanceAuthorized || state.isRefreshing || state.isSubmitting || state.isUnmapping || !state.apiAvailable || !state.mappingsAvailable || Boolean(state.ifcError) || active.length === 0;
  els.confirm.textContent = state.isSubmitting ? 'Confirming...' : state.mode === 'batch' ? `Confirm batch (${active.length})` : 'Confirm mapping';
  els.confirm.setAttribute('aria-busy', String(state.isSubmitting));
  els.assign.hidden = state.mode !== 'batch';
  const currentEntry = state.mode === 'batch' && state.batch.find(entry => keyOf(entry.element) === keyOf(state.selectedIfc));
  const duplicate = currentEntry && state.batch.some(entry => entry !== currentEntry && entry.asset?.id === state.selectedAsset?.id);
  const ready = currentEntry && valid({ element: currentEntry.element, asset: state.selectedAsset }) && !duplicate && currentEntry.asset?.id !== state.selectedAsset?.id;
  els.assign.disabled = !ready || state.isSubmitting || state.isRefreshing;
  const allAssigned = state.mode === 'batch' && state.batch.length > 0 && state.batch.every(entry => valid(entry));
  let warning = document.getElementById('pending-selection-warning');
  if (!warning) { warning = document.createElement('p'); warning.id = 'pending-selection-warning'; warning.className = 'message error'; warning.setAttribute('role', 'status'); els.confirm.before(warning); }
  const pending = state.mode === 'batch' ? state.batch.filter(entry => entry.asset) : isConfirmed(state.selectedIfc) ? [] : [{ element: state.selectedIfc, asset: state.selectedAsset }];
  const invalid = pending.some(entry => entry.element && entry.asset && (entry.element._sourceMissing || entry.asset._sourceMissing || isConfirmed(entry.element) || state.mappings.some(mapping => isActiveMapping(mapping) && mapping.itemit_item_id === entry.asset.id)));
  warning.textContent = invalid ? 'A pending selection is unavailable, or already mapped. Review it before confirming.' : ''; warning.hidden = !invalid;
  if (invalid) els.confirm.disabled = true;
  const assigning = state.mode === 'batch' && !els.assign.disabled;
  els.assign.classList.toggle('secondary', !assigning);
  els.confirm.classList.toggle('batch-confirm', state.mode === 'batch');
  els.confirm.classList.toggle('secondary', state.mode === 'batch' && (!allAssigned || assigning || els.confirm.disabled));
  els['single-mode'].disabled = state.isSubmitting || state.isUnmapping; els['batch-mode'].disabled = state.isSubmitting || state.isUnmapping;
  els['clear-batch'].disabled = state.isSubmitting || state.isUnmapping;
  els.model.disabled = state.isSubmitting; const modelTrigger = els.model.closest('.searchable-select')?.querySelector('.searchable-select-trigger'); if (modelTrigger) modelTrigger.disabled = state.isSubmitting;
  if (state.isSubmitting) els.assign.disabled = true;
  const mapped = state.selectedIfc && mappingFor(state.selectedIfc);
  els.confirm.hidden = state.mode === 'single' && Boolean(mapped);
  els.unmap.hidden = state.mode !== 'single' || !mapped || !resolutionAllowed;
  els.unmap.disabled = !mapped || !management || state.isRefreshing || state.isUnmapping || state.isSubmitting || !state.apiAvailable || !state.mappingsAvailable;
  els.unmap.textContent = state.isUnmapping ? 'Unmapping...' : 'Unmap';
  els.unmap.setAttribute('aria-busy', String(state.isUnmapping));
}
function renderIfcCard() {
  els['ifc-card'].hidden = !state.selectedIfc;
  if (!state.selectedIfc) return;
  const mapped = mappingFor(state.selectedIfc); const element = mapped ? verifiedIfcElement(mapped, state.selectedIfc) : state.selectedIfc; const id = identity(element);
  setRecord(els['ifc-card'], { title: mapped ? 'Confirmed IFC element · Last verified' : 'Selected IFC element', primary: elementName(element), facts: [`Model - ${id.modelKey}`], details: [{ label: 'IFC GlobalId', value: id.globalId, copy: Boolean(id.globalId) }, { label: 'IFC type', value: element.ifcType }, { label: 'Description', value: element.description }, { label: 'Object type', value: element.objectType }, { label: 'Tag', value: element.tag }] });
  const verifiedDetails = renderIfcProperties(element, mapped ? 'Last-verified IFC information' : 'IFC information', mapped && !state.selectedIfc._sourceMissing ? state.selectedIfc : null);
  if (verifiedDetails) els['ifc-card'].append(verifiedDetails);
  if (element._sourceMissing) { const warning = document.createElement('p'); warning.setAttribute('role', 'status'); warning.textContent = 'Selected IFC element is no longer available. Mapping confirmation is disabled.'; els['ifc-card'].append(warning); }
}
function renderAssetCard() {
  els['asset-card'].hidden = !state.selectedAsset;
  if (!state.selectedAsset) return;
  const mapped = mappingFor(state.selectedIfc); const asset = mapped ? (verifiedItemitAsset(mapped) || { id: mapped.itemit_item_id, name: 'Verified asset details unavailable' }) : state.selectedAsset;
  setRecord(els['asset-card'], { title: mapped ? 'Confirmed ItemIT asset · Last verified' : 'Selected ItemIT asset', primary: provided(asset.name), details: [{ label: 'ItemIT UUID', value: asset.id, copy: Boolean(asset.id) }, { label: 'Serial number', value: asset.serial }, { label: 'Description', value: asset.description }, { label: 'Asset type', value: asset.type }, { label: 'Location', value: asset.current_location }, { label: 'Collections', value: asset.collections }, { label: 'Archived status', value: typeof asset.archived === 'boolean' ? (asset.archived ? 'Archived' : 'Active') : null }] });
  els['asset-card'].append(renderAdditionalProperties(state.selectedAsset, asset));
  if (asset._sourceMissing) { const warning = document.createElement('p'); warning.setAttribute('role', 'status'); warning.textContent = 'Selected itemit asset is no longer available. Mapping confirmation is disabled.'; els['asset-card'].append(warning); }
}
function renderDisplayName() {
  const mapped = state.selectedIfc && mappingFor(state.selectedIfc); const visible = state.mode === 'single' && Boolean(mapped || (state.selectedIfc && state.selectedAsset));
  const view = document.getElementById('display-name-view'); const editor = document.getElementById('display-name-editor');
  if (!view || !editor) return;
  document.getElementById('edit-display-name').hidden = !mapped || !maintenanceAuthorized;
  view.hidden = !visible || state.editingDisplayName; editor.hidden = !visible || !state.editingDisplayName;
  let reviewBadge = document.getElementById('mapping-pending-review');
  if (!reviewBadge) { reviewBadge = document.createElement('span'); reviewBadge.id = 'mapping-pending-review'; reviewBadge.className = 'status-badge status-unmapped'; view.before(reviewBadge); }
  const pending = Boolean(mapped) && visible && pendingReviews.some(row => row.model_key === mapped.model_key && row.ifc_global_id === mapped.ifc_global_id && (row.room_issue || (row.verification_status !== 'VERIFIED' && row.verification_status !== 'BASELINE_REQUIRED')));
  reviewBadge.textContent = 'Awaiting review'; reviewBadge.hidden = !pending;
  if (!visible) return;
  document.getElementById('display-name-value').textContent = mappingDisplayName(mapped, state.selectedIfc);
  if (state.editingDisplayName && mapped) document.getElementById('display-name-input').value = mapped.display_name || '';
}
function elementsForCurrentModel() {
  if (els.model.value) return state.indexes.get(els.model.value)?.elements || [];
  return [...state.indexes.entries()].filter(([key]) => key !== 'building').flatMap(([, index]) => index.elements);
}
function eligibleIfc(element) {
  const scope = els['ifc-scope'].value; const mapped = isConfirmed(element);
  // Confirmed legacy mappings remain inspectable. All other excluded IFC
  // entities are removed from the selectable source list.
  if (!shouldDisplayIfcInMappingList(element, { hasConfirmedMapping: mapped })) return false;
  if (scope === 'likely' && !mapped && element.candidate?.classification !== 'LIKELY_ASSET') return false;
  if (scope === 'review' && !mapped && element.candidate?.classification === 'BUILDING_COMPONENT') return false;
  const filter = els['ifc-status'].value; if (!matchesMappingState(mappingFor(element), filter)) return false;
  const query = els['ifc-query'].value.trim().toLowerCase();
  return !query || [element.name, element.ifcType, element.tag, identity(element)?.globalId].some(value => String(value || '').toLowerCase().includes(query));
}
function renderIfcList() {
  if (state.ifcLoading && !state.ifcLoaded) { renderLoadingList(els['ifc-list']); els['ifc-count'].textContent = ''; els['ifc-page'].textContent = ''; els['ifc-previous'].disabled = true; els['ifc-next'].disabled = true; return; }
  if (state.ifcError && !state.ifcLoaded) { els['ifc-list'].replaceChildren(); const error = document.createElement('div'); error.className = 'load-error'; error.append(document.createTextNode('Unable to load IFC elements.'), retryButton('IFC elements', () => void loadIfcData())); els['ifc-list'].append(error); els['ifc-count'].textContent = 'Unavailable'; els['ifc-page'].textContent = ''; els['ifc-previous'].disabled = true; els['ifc-next'].disabled = true; return; }
  const elements = elementsForCurrentModel().filter(eligibleIfc); const totalPages = Math.max(1, Math.ceil(elements.length / PAGE_SIZE)); state.ifcPage = Math.min(state.ifcPage, totalPages - 1); const pageElements = elements.slice(state.ifcPage * PAGE_SIZE, (state.ifcPage + 1) * PAGE_SIZE);
  els['ifc-list'].replaceChildren(); els['ifc-count'].textContent = `${elements.length} shown`; els['ifc-page'].textContent = `Page ${state.ifcPage + 1} of ${totalPages}`; els['ifc-previous'].disabled = state.ifcPage === 0; els['ifc-next'].disabled = state.ifcPage >= totalPages - 1;
  const eligible = pageElements.filter(element => !isConfirmed(element) && isAvailableForNewMapping(element));
  els['select-visible-label'].hidden = state.mode !== 'batch'; els['select-visible'].disabled = state.mode !== 'batch' || !eligible.length || state.isSubmitting;
  els['select-visible'].checked = eligible.length > 0 && eligible.every(element => state.batch.some(entry => keyOf(entry.element) === keyOf(element)));
  els['select-visible'].indeterminate = eligible.some(element => state.batch.some(entry => keyOf(entry.element) === keyOf(element))) && !els['select-visible'].checked;
  for (const element of pageElements) {
    const mapped = mappingFor(element); const button = document.createElement('button'); button.type = 'button'; button.className = 'list-row'; button.classList.toggle('selected', keyOf(element) === keyOf(state.selectedIfc)); button.classList.toggle('batch-selected', state.mode === 'batch' && state.batch.some(entry => keyOf(entry.element) === keyOf(element))); button.classList.toggle('locked', Boolean(mapped)); button.disabled = state.isSubmitting || (state.mode === 'batch' && Boolean(mapped));
    const review = mapped && pendingReviews.find(row => row.model_key === mapped.model_key && row.ifc_global_id === mapped.ifc_global_id);
    const status = review ? (review.verification_status === 'BASELINE_REQUIRED' ? 'Initial review required' : 'Awaiting review') : mapped ? `Confirmed · ${mapped.itemit_item_id}` : 'Not mapped';
    const shownElement = mapped ? verifiedIfcElement(mapped, element) : element;
    button.innerHTML = `<strong>${escape(elementName(shownElement))}</strong><span>${escape(text(shownElement.ifcType))} · <code>${escape(identity(element).globalId)}</code></span><em class="status-badge ${mapped ? 'status-confirmed' : 'status-unmapped'}">${escape(status)}</em>`;
    button.addEventListener('click', () => selectIfc(element));
    if (state.mode === 'batch') { const check = document.createElement('input'); check.type = 'checkbox'; check.checked = state.batch.some(entry => keyOf(entry.element) === keyOf(element)); check.disabled = Boolean(mapped) || !isAvailableForNewMapping(element) || state.isSubmitting; check.setAttribute('aria-label', `Add ${elementName(element)} to batch`); check.addEventListener('click', event => event.stopPropagation()); check.addEventListener('change', () => check.checked ? addBatch(element) : removeBatch(keyOf(element))); button.prepend(check); }
    els['ifc-list'].append(button);
  }
  if (!elements.length) els['ifc-list'].textContent = 'No IFC elements match the current filters.';
}
function collectionNames(asset) { return asset.collection_memberships || asset.collections || []; }
function currentInventoryRoom() { return effectiveRoom(identity(state.selectedIfc)?.modelKey, els.model.value); }
function assetMatches(asset) {
  const query = els['asset-query'].value.trim().toLowerCase();
  const room = currentInventoryRoom();
  if (room && roomCompatibility(room, asset.current_location) !== 'same' && !roomRecommended(room, asset.current_location)) return false;
  if (query && ![asset.name, asset.serial].some(value => String(value || '').toLowerCase().includes(query))) return false;
  if (!room && els.location.value && locationKey(asset.current_location) !== els.location.value) return false;
  const collection = els.collection.value; const memberships = collectionNames(asset); if (collection === 'NO_COLLECTION_RECORDED' && memberships.length) return false;
  if (collection && collection !== 'NO_COLLECTION_RECORDED' && !memberships.some(item => (typeof item === 'string' ? item : item.id) === collection)) return false;
  const linked = state.mappings.find(mapping => isActiveMapping(mapping) && mapping.itemit_item_id === asset.id); const status = els['asset-status'].value;
  return matchesMappingState(linked, status);
}
function renderAssets() {
  if (state.assetsLoading && !state.assetsLoaded) { renderLoadingList(els['asset-list']); els['asset-count'].textContent = ''; els.page.textContent = ''; els.previous.disabled = true; els.next.disabled = true; return; }
  if (state.assetsError && !state.assetsLoaded) { els['asset-list'].replaceChildren(); const error = document.createElement('div'); error.className = 'load-error'; error.append(document.createTextNode('Unable to load ItemIT assets.'), retryButton('ItemIT assets', () => void refreshData({ announce: false }))); els['asset-list'].append(error); els['asset-count'].textContent = 'Unavailable'; els.page.textContent = ''; els.previous.disabled = true; els.next.disabled = true; return; }
  const assets = state.assets.filter(assetMatches); const totalPages = Math.max(1, Math.ceil(assets.length / PAGE_SIZE)); state.page = Math.min(state.page, totalPages - 1); const pageAssets = assets.slice(state.page * PAGE_SIZE, (state.page + 1) * PAGE_SIZE);
  els['asset-list'].replaceChildren(); els['asset-count'].textContent = `${assets.length} available`; els.page.textContent = `Page ${state.page + 1} of ${totalPages}`; els.previous.disabled = state.page === 0; els.next.disabled = state.page >= totalPages - 1;
  const showLocationFilter = !currentInventoryRoom();
  const assetFilterActive = Boolean(els['asset-query'].value || (showLocationFilter && els.location.value) || els.collection.value || els['asset-status'].value); els['clear-asset-filters'].hidden = !assetFilterActive; els['active-filters'].textContent = assetFilterActive ? [showLocationFilter && els.location.value && `Location: ${els.location.options[els.location.selectedIndex].text}`, els.collection.value && `Collection: ${els.collection.options[els.collection.selectedIndex].text}`, els['asset-status'].value && `State: ${els['asset-status'].value}`].filter(Boolean).join(' · ') : '';
  for (const asset of pageAssets) {
    const linked = state.mappings.find(mapping => mapping.itemit_item_id === asset.id); const review = pendingReviews.find(row => row.itemit_item_id === asset.id); const reserved = state.batch.find(entry => entry.asset?.id === asset.id && keyOf(entry.element) !== keyOf(state.selectedIfc)); const button = document.createElement('button'); button.type = 'button'; button.className = 'list-row'; button.classList.toggle('selected', asset.id === state.selectedAsset?.id); button.disabled = Boolean(linked || reserved || state.isSubmitting); const label = review ? 'Awaiting review' : linked ? `Confirmed · ${linked.model_key}:${linked.ifc_global_id}` : reserved ? 'Assigned in this batch' : 'Not mapped'; const badgeClass = linked ? 'status-confirmed' : reserved ? 'status-assigned' : 'status-unmapped'; const shownAsset = linked ? (verifiedItemitAsset(linked) || { id: asset.id }) : asset; button.innerHTML = `<strong>${escape(text(shownAsset.name))}</strong><span>Serial: <code>${escape(text(shownAsset.serial))}</code> · ${escape(text(shownAsset.current_location))}</span><em class="status-badge ${badgeClass}">${escape(label)}</em>`; button.addEventListener('click', () => selectAsset(asset)); els['asset-list'].append(button);
  }
  if (!pageAssets.length) {
    const room = currentInventoryRoom();
    const availableInRoom = room && state.assets.some(asset => roomCompatibility(room, asset.current_location) === 'same' && asset.is_active !== false && !state.mappings.some(mapping => isActiveMapping(mapping) && mapping.itemit_item_id === asset.id) && !state.batch.some(entry => entry.asset?.id === asset.id && keyOf(entry.element) !== keyOf(state.selectedIfc)));
    els['asset-list'].textContent = room && !availableInRoom ? 'No available assets in this room.' : 'No assets match your search or filters.';
  }
}
function renderBatch() {
  els['batch-queue'].hidden = state.mode !== 'batch'; els['clear-batch'].hidden = state.mode === 'single' && !state.selectedIfc && !state.selectedAsset;
  els['batch-progress'].hidden = state.mode !== 'batch';
  if (state.mode !== 'batch') return;
  const previousScroll = els['batch-queue'].querySelector('.queue-list')?.scrollTop || 0;
  els['batch-queue'].replaceChildren();
  const assigned = state.batch.filter(entry => entry.asset).length;
  els['batch-progress'].textContent = `${assigned} of ${state.batch.length} assigned`;
  const heading = document.createElement('div'); heading.className = 'queue-header'; heading.innerHTML = `<div><p class="queue-heading">Batch queue</p><span>${assigned} of ${state.batch.length} assigned</span></div><p class="queue-instruction">Choose a row, select an itemit asset, then use Assign & Next. Nothing is confirmed yet.</p>`; els['batch-queue'].append(heading);
  const activeIndex = state.batch.findIndex(entry => keyOf(entry.element) === keyOf(state.selectedIfc));
  const pairing = document.createElement('div'); pairing.className = 'queue-pairing'; pairing.setAttribute('aria-live', 'polite');
  if (state.batch.length && assigned === state.batch.length) pairing.append(Object.assign(document.createElement('span'), { textContent: 'All items assigned · Ready to confirm' }));
  if (activeIndex >= 0) { const label = document.createElement('span'); label.textContent = `Currently pairing: ${activeIndex + 1} of ${state.batch.length}`; const name = document.createElement('strong'); name.textContent = elementName(state.batch[activeIndex].element); pairing.append(label, name); }
  else if (state.batch.length) pairing.append(Object.assign(document.createElement('span'), { textContent: 'Select an IFC element to begin pairing.' }));
  if (pairing.childElementCount) els['batch-queue'].append(pairing);
  const list = document.createElement('div'); list.className = 'queue-list';
  if (!state.batch.length) { const empty = document.createElement('p'); empty.className = 'queue-empty'; empty.textContent = 'Select IFC elements from the source list to begin a batch.'; list.append(empty); }
  for (const entry of state.batch) {
    const active = keyOf(entry.element) === keyOf(state.selectedIfc); const globalId = identity(entry.element)?.globalId; const row = document.createElement('article'); row.className = 'queue-row'; row.classList.toggle('active', active);
    const proposed = active && state.selectedAsset && state.selectedAsset.id !== entry.asset?.id ? state.selectedAsset : null;
    const select = document.createElement('button'); select.type = 'button'; select.disabled = state.isSubmitting; select.className = 'queue-select'; select.setAttribute('aria-pressed', String(active)); select.innerHTML = `<span class="queue-element"><span class="queue-choice"><span class="queue-radio" aria-hidden="true"></span>${active ? '<span class="queue-current">Currently selected</span>' : ''}</span><strong>${escape(elementName(entry.element))}</strong><span><em>${escape(formatIfcType(entry.element.ifcType))}</em></span></span><span class="queue-assignment">${entry.asset ? `<strong>${escape(text(entry.asset.name))}</strong><span>Serial · ${escape(text(entry.asset.serial))}</span><span>Location · ${escape(text(entry.asset.current_location))}</span>` : proposed ? '' : '<strong>Not assigned</strong><span>Choose an itemit asset</span>'}${proposed ? `<span class="queue-proposed-label">${entry.asset ? 'Proposed replacement' : 'Ready to assign'}</span><strong>${escape(text(proposed.name))}</strong><span>Serial · ${escape(text(proposed.serial))}</span><span>Location · ${escape(text(proposed.current_location))}</span>` : ''}</span><em class="status-badge ${entry.asset ? 'status-assigned' : 'status-unmapped'}">${entry.asset ? 'Assigned' : 'Unassigned'}</em>`;
    select.addEventListener('click', () => { if (keyOf(state.selectedIfc) !== keyOf(entry.element)) { selectionVersion++; state.selectedAsset = null; } state.selectedIfc = entry.element; render(); }); row.append(select);
    const detailAsset = proposed || entry.asset;
    const details = document.createElement('details'); details.className = 'queue-details'; details.innerHTML = `<summary>Details</summary><dl><div><dt>IFC GlobalId</dt><dd><code>${escape(provided(globalId))}</code><button type="button" class="copy-id" data-copy="${escape(globalId)}" aria-label="Copy IFC GlobalId">⧉</button></dd></div><div><dt>IFC type</dt><dd>${escape(formatIfcType(entry.element.ifcType))}</dd></div><div><dt>Model</dt><dd>${escape(provided(identity(entry.element)?.modelKey))}</dd></div><div><dt>Description</dt><dd>${escape(provided(entry.element.description))}</dd></div><div><dt>Object type</dt><dd>${escape(provided(entry.element.objectType))}</dd></div><div><dt>Type name</dt><dd>${escape(provided(entry.element.typeName))}</dd></div><div><dt>Tag</dt><dd>${escape(provided(entry.element.tag))}</dd></div><div><dt>Building storey</dt><dd>${escape(provided(entry.element.storey))}</dd></div>${detailAsset ? `<div><dt>${proposed ? 'Proposed asset' : 'Asset'}</dt><dd>${escape(provided(detailAsset.name))}</dd></div><div><dt>Serial</dt><dd>${escape(provided(detailAsset.serial))}</dd></div><div><dt>ItemIT UUID</dt><dd><code>${escape(provided(detailAsset.id))}</code><button type="button" class="copy-id" data-copy="${escape(detailAsset.id)}" aria-label="Copy ItemIT UUID">⧉</button></dd></div><div><dt>Location</dt><dd>${escape(provided(detailAsset.current_location))}</dd></div><div><dt>Description</dt><dd>${escape(provided(detailAsset.description))}</dd></div><div><dt>Collections</dt><dd>${escape(provided(detailAsset.collections?.join(', ') || null))}</dd></div><div><dt>Archived</dt><dd>${typeof detailAsset.archived === 'boolean' ? (detailAsset.archived ? 'Archived' : 'Active') : 'Not provided'}</dd></div><div><dt>Created</dt><dd>${escape(creationDate(detailAsset.createdAt || detailAsset.created?.at?.timestamp))}</dd></div><div><dt>Created by</dt><dd>${escape(provided(detailAsset.created?.by?.name))}</dd></div><div><dt>Record type</dt><dd>${escape(provided(detailAsset.type))}</dd></div>` : ''}</dl>`; details.querySelectorAll('[data-copy]').forEach(button => attachCopyField(button, button.dataset.copy, button.getAttribute('aria-label').replace(/^Copy /, ''))); rememberDetails(details, `queue:${keyOf(entry.element)}`); row.append(details);
    const detailsList = details.querySelector('dl');
    // Optional fields are omitted; identity, type, model and selection
    // warnings remain visible even when source data is incomplete.
    for (const line of detailsList.children) {
      const label = line.querySelector('dt')?.textContent;
      if (['Description', 'Object type', 'Type name', 'Tag', 'Building storey', 'Collections', 'Archived', 'Created', 'Created by', 'Record type'].includes(label) && ['Not provided', ''].includes(line.querySelector('dd')?.textContent.trim())) line.remove();
    }
    for (const [label, value] of [['IFC classification', entry.element.ifcClassification], ['App classification', entry.element.candidate?.classification], ...ifcDisplayProperties(entry.element)]) {
      if (!formatOptional(value)) continue;
      const line = document.createElement('div'); const term = document.createElement('dt'); const description = document.createElement('dd');
      term.textContent = label; description.textContent = typeof value === 'boolean' ? (value ? 'Yes' : 'No') : String(value); line.append(term, description); detailsList.append(line);
    }
    list.append(row);
  }
  els['batch-queue'].append(list); list.scrollTop = previousScroll;
}
function render() {
  const single = state.mode === 'single'; const hasIfc = Boolean(state.selectedIfc); const hasAsset = Boolean(state.selectedAsset); const showPairPreview = single && (hasIfc || hasAsset);
  const room = currentInventoryRoom();
  roomConfigurationNotice.textContent = roomFilterWarning(identity(state.selectedIfc)?.modelKey, els.model.value, roomConfigurationStatus);
  roomConfigurationNotice.hidden = !roomConfigurationNotice.textContent;
  document.getElementById('asset-room').textContent = room ? roomLabel(room) : '';
  els.location.closest('label').hidden = Boolean(room);
  if (room && els.location.value && els.location.value !== room) { els.location.value = ''; selectControls.location.refresh(); }
  const lockNotice = document.querySelector('.mapping-lock-notice');
  const existing = mappingFor(state.selectedIfc);
  const currentAsset = existing && state.assets.find(asset => asset.id === existing.itemit_item_id);
  const existingRoom = existing ? roomCompatibility(existing.model_key, currentAsset?.current_location) : null;
  if (lockNotice) lockNotice.textContent = existing ? (existingRoom === 'mismatch' ? 'The linked asset is in a different room. Manage or unmap this relationship.' : existingRoom === 'unknown' ? 'The linked asset location cannot be confirmed. Manage or unmap this relationship.' : 'Unmap this confirmed relationship before choosing a replacement asset.') : '';
  document.querySelector('.pair-connector').classList.toggle('is-linked', Boolean(mappingFor(state.selectedIfc)));
  const workspaceLoading = state.ifcLoading || state.assetsLoading || state.mappingsLoading;
  const mappingUnavailable = state.mappingsError && !state.mappingsLoaded;
  els['single-review'].classList.toggle('batch-pair-preview', !single); els['single-review'].classList.toggle('single-sided-review', hasIfc !== hasAsset); els['single-review'].hidden = workspaceLoading || mappingUnavailable || !showPairPreview; els['review-empty'].hidden = workspaceLoading || mappingUnavailable || !single || hasIfc || hasAsset; els['review-guidance'].hidden = workspaceLoading || mappingUnavailable || !single || !(hasIfc !== hasAsset); els['review-guidance'].textContent = hasIfc ? 'Now select an itemit asset to complete this pair.' : 'Now select an IFC element to complete this pair.';
  if (showPairPreview) { renderIfcCard(); renderAssetCard(); }
  renderIfcList(); renderAssets(); renderBatch(); renderDisplayName(); renderManagement(); refreshConfirm();
}
function renderManagement() {
  const root = document.getElementById('mapping-management');
  const id = identity(state.selectedIfc);
  const info = management && id && management.model_key === id.modelKey && management.ifc_global_id === id.globalId ? management : null;
  root.replaceChildren(); root.hidden = state.mode !== 'single' || !info?.baseline_required;
  if (root.hidden) return;
  const notice = document.createElement('p'); notice.textContent = 'Initial review required. Review the current properties before establishing a baseline.'; root.append(notice);
  for (const source of ['ifc', 'itemit']) {
    const title = document.createElement('strong'); title.textContent = source === 'ifc' ? 'Current IFC properties' : 'Current itemit properties'; root.append(title);
    const values = document.createElement('dl');
    for (const [field, value] of Object.entries(info.current_sources?.[source] || {})) { const term = document.createElement('dt'); term.textContent = field.replaceAll('_', ' '); const detail = document.createElement('dd'); detail.textContent = value == null ? 'Not available' : typeof value === 'object' ? JSON.stringify(value) : String(value); values.append(term, detail); }
    if (!values.childElementCount) values.textContent = 'Source unavailable.';
    root.append(values);
  }
  const button = document.createElement('button'); button.type = 'button'; button.textContent = 'Establish baseline';
  button.disabled = !maintenanceAuthorized || !['ifc', 'itemit'].every(source => info.available?.[source] && info.current_sources?.[source]);
  button.addEventListener('click', async () => {
    if (!window.confirm('Establish a verified baseline using these current source properties?')) return;
    button.disabled = true;
    try { await establishBaseline({ model_key: info.model_key, ifc_global_id: info.ifc_global_id, source_revision: info.current_revision, expected_version: info.verification_version, expected_lifecycle: info.mapping_lifecycle_id }); await changeReview?.reload(); await loadManagement(info); message('Initial baseline established.', 'success'); }
    catch (error) { console.warn('Could not establish mapping baseline.', error); message(displayError(error, 'Couldn’t save this review. Refresh and try again.'), 'error'); await loadManagement(info); }
  }); root.append(button);
}
async function loadManagement(id) {
  const version = ++managementVersion; management = null; render();
  if (!id || !maintenanceAuthorized) return;
  try { const value = await getMappingManagement({ modelKey: id.model_key ?? id.modelKey, globalId: id.ifc_global_id ?? id.globalId }); if (version === managementVersion && identity(state.selectedIfc)?.modelKey === value.model_key && identity(state.selectedIfc)?.globalId === value.ifc_global_id) management = value; }
  catch (error) { if (version === managementVersion) { console.warn('Mapping management is unavailable.', error); message(displayError(error, 'Mapping details are unavailable. Refresh and try again.'), 'error'); } }
  if (version === managementVersion) render();
}
async function selectIfc(rawElement) {
  if (state.isSubmitting || (state.mode === 'batch' && isConfirmed(rawElement))) return;
  const element = resolveMappingIdentity(rawElement, state.indexes);
  if (state.mode === 'batch' && isConfirmed(element)) return;
  if (!element) { message('Building Overview is read-only unless this GlobalId resolves to exactly one room-model element. No mapping was selected.', 'error'); return; }
  if (state.mode === 'batch' && !state.batch.some(entry => keyOf(entry.element) === keyOf(element))) { message('Select the IFC checkbox to add it to the batch.', 'error'); return; }
  const requestVersion = ++selectionVersion; managementVersion++; management = null;
  if (!isConfirmed(element) && !isAvailableForNewMapping(element)) {
    state.selectedIfc = null; state.selectedAsset = null; state.editingDisplayName = false;
    message(`${text(element.ifcType)} cannot be selected for a new asset mapping because it is a definition, spatial, metadata, or reference IFC entity.`, 'error');
    render();
    return;
  }
  const changedIfc = keyOf(state.selectedIfc) !== keyOf(element);
  state.selectedIfc = element; if (state.mode !== 'batch' || changedIfc) state.selectedAsset = null; state.editingDisplayName = false;
  try {
    const persisted = await getMappingStatus({ modelKey: identity(element).modelKey, globalId: identity(element).globalId });
    if (requestVersion !== selectionVersion) return;
    if (!mappingFor(element)) state.mappings.push(persisted);
    if (state.mode === 'batch' && isConfirmed(element)) { state.selectedIfc = null; state.selectedAsset = null; message('This IFC element is already confirmed and cannot be paired in a batch.', 'error'); render(); return; }
    // A confirmed record remains inspectable. Fetch its real inventory record
    // so the page displays the linked itemit asset rather than only its UUID.
    const asset = state.assets.find(asset => asset.id === persisted.itemit_item_id) || await getAsset(persisted.itemit_item_id);
    if (requestVersion !== selectionVersion) return; state.selectedAsset = asset;
  }
  catch (error) { if (requestVersion !== selectionVersion) return; if (error.status !== 404) { state.mappingsAvailable = false; console.warn('Could not load mapping status.', error); message(displayError(error, 'Mapping status is unavailable. Refresh and try again.'), 'error'); } }
  render();
  if (mappingFor(element)) void loadManagement(identity(element));
}
async function selectAsset(summary) {
  const requestVersion = ++selectionVersion;
  state.selectedAsset = summary; render();
  try {
    const asset = await getAsset(summary.id); if (requestVersion !== selectionVersion) return; state.selectedAsset = asset;
    render();
  } catch (error) { if (requestVersion === selectionVersion) { state.selectedAsset = null; render(); console.warn('Could not load asset.', error); message(displayError(error, 'This asset is unavailable. Refresh the asset list and choose another asset.'), 'error'); } }
}
function activateBatchFallback(startIndex = 0) {
  const entries = [...state.batch.slice(startIndex), ...state.batch.slice(0, startIndex)];
  const eligible = entries.filter(entry => !entry.element._sourceMissing && !isConfirmed(entry.element) && isAvailableForNewMapping(entry.element));
  const next = eligible.find(entry => !entry.asset) || eligible[0];
  selectionVersion++; state.selectedIfc = next?.element || null; state.selectedAsset = null;
}
function addBatch(element) {
  if (!isAvailableForNewMapping(element)) { message(`${text(element?.ifcType)} cannot be added to a mapping batch.`, 'error'); return; }
  if (!isConfirmed(element) && !state.batch.some(entry => keyOf(entry.element) === keyOf(element))) state.batch.push({ element, asset: null });
  if (!state.batch.some(entry => keyOf(entry.element) === keyOf(state.selectedIfc))) activateBatchFallback();
  render();
}
function removeBatch(key) { const index = state.batch.findIndex(entry => keyOf(entry.element) === key); state.batch = state.batch.filter(entry => keyOf(entry.element) !== key); if (keyOf(state.selectedIfc) === key) activateBatchFallback(Math.max(0, index)); render(); }
function assignBatchAsset() {
  const entry = state.batch.find(candidate => keyOf(candidate.element) === keyOf(state.selectedIfc));
  if (!entry || !state.selectedAsset) return;
  if (roomCompatibility(identity(entry.element)?.modelKey, state.selectedAsset.current_location) !== 'same') { message('Select an asset in the same room as the IFC element.', 'error'); return; }
  const duplicate = state.batch.find(candidate => candidate !== entry && candidate.asset?.id === state.selectedAsset.id);
  if (duplicate) { message(`This itemit asset is already assigned to ${elementName(duplicate.element)} in this batch.`, 'error'); return; }
  selectionVersion++;
  entry.asset = state.selectedAsset;
  const index = state.batch.indexOf(entry);
  const next = [...state.batch.slice(index + 1), ...state.batch.slice(0, index)].find(candidate => !candidate.asset);
  if (next) state.selectedIfc = next.element;
  state.selectedAsset = null;
  render();
  if (next) { const list = els['batch-queue'].querySelector('.queue-list'); const active = list?.querySelector('.queue-row.active'); if (active && list) { const rowBounds = active.getBoundingClientRect(), listBounds = list.getBoundingClientRect(); if (rowBounds.top < listBounds.top) list.scrollTop += rowBounds.top - listBounds.top; else if (rowBounds.bottom > listBounds.bottom) list.scrollTop += rowBounds.bottom - listBounds.bottom; } }
}
async function confirmMappings() {
  await runMappingSubmission(async () => {
    if (state.isSubmitting) return;
    if (state.ifcError) { message('IFC inventory is out of date. Refresh it before confirming a mapping.', 'error'); return; }
    const entries = state.mode === 'batch' ? state.batch.filter(entry => entry.asset && !entry.asset._sourceMissing && !entry.element._sourceMissing && !isConfirmed(entry.element)) : [{ element: state.selectedIfc, asset: state.selectedAsset }];
    if (entries.some(entry => roomCompatibility(identity(entry.element)?.modelKey, entry.asset?.current_location) !== 'same')) { message('Each IFC element and itemit asset must be in the same known room.', 'error'); return; }
    const conflict = entries.find(entry => state.mappings.some(mapping => isActiveMapping(mapping) && mapping.itemit_item_id === entry.asset?.id));
    if (conflict) { message('A selected IFC element or itemit asset is already mapped. Review the pending selection before confirming.', 'error'); refreshConfirm(); return; }
    const excluded = entries.find(entry => !isAvailableForNewMapping(entry.element));
    if (excluded) { message(`${text(excluded.element?.ifcType)} cannot be confirmed as a new asset mapping.`, 'error'); refreshConfirm(); return; }
    if (!entries.length || entries.some(entry => !identity(entry.element) || !entry.asset || entry.asset._sourceMissing || entry.element._sourceMissing || isConfirmed(entry.element))) { refreshConfirm(); return; }
    selectionVersion++; state.isSubmitting = true; render(); const failures = []; let submitted = 0;
    try {
      const result = await submitMappingEntries(entries, async entry => {
        const id = identity(entry.element);
        await createMapping({ model_key: id.modelKey, ifc_global_id: id.globalId, itemit_item_id: entry.asset.id, mapping_status: 'CONFIRMED', mapping_method: 'MANUAL' });
      });
      submitted = result.submitted;
      if (result.error) {
        const failed = entries[submitted];
        const label = text(failed?.asset?.name) || text(failed?.element?.name) || 'Selected mapping';
        const reason = displayError(result.error, 'The mapping could not be saved. Refresh and check the mapping status before trying again.');
        failures.push(state.mode === 'single' ? reason : `${label}: ${reason}`);
      }
      if (submitted) {
        try { state.mappings = await getMappings(); state.mappingsAvailable = true; }
        catch (error) { state.mappingsAvailable = false; failures.push('Mappings were saved, but the list could not be refreshed. Refresh the page to check their status.'); console.warn('Could not reload mappings after confirmation.', error); }
      }
      const completed = new Set(entries.slice(0, submitted).map(entry => keyOf(entry.element)));
      if (state.mode === 'batch') { state.batch = state.batch.filter(entry => !completed.has(keyOf(entry.element))); if (completed.has(keyOf(state.selectedIfc))) activateBatchFallback(); }
      else if (submitted) { state.selectedIfc = null; state.selectedAsset = null; }
      if (state.mode === 'single') message(failures.length ? failures[0] : 'Mapping created successfully.', failures.length ? 'error' : 'success');
      else {
        const failedCount = result.error ? entries.length - submitted : 0;
        const summary = `${submitted} mapping${submitted === 1 ? '' : 's'} saved${failedCount ? `; ${failedCount} could not be saved.` : '.'}`;
        message(failures.length ? `${summary} ${failures.join(' ')}` : summary, failures.length ? 'error' : 'success');
      }
    } catch (error) {
      console.warn('Mapping confirmation failed.', error); message(displayError(error, 'The mapping could not be saved. Refresh and check the mapping status before trying again.'), 'error');
    } finally {
      state.isSubmitting = false;
      render();
    }
  });
}
async function unmapSelectedMapping() {
  await runUnmapping(async () => {
    const mapped = state.selectedIfc && mappingFor(state.selectedIfc);
    if (!mapped || state.isUnmapping) return;
    const info = management;
    if (!info || info.model_key !== mapped.model_key || info.ifc_global_id !== mapped.ifc_global_id) { message('Reload mapping details before unmapping.', 'error'); return; }
    const reason = window.prompt('Enter a reason for unmapping this relationship:');
    if (reason === null) return;
    if (!reason.trim()) { message('An unmapping reason is required.', 'error'); return; }
    if (!window.confirm('Unmap this confirmed relationship? Its history will be preserved.')) return;
    const signature = JSON.stringify([mapped.model_key, mapped.ifc_global_id, info.verification_version, info.mapping_lifecycle_id, info.source_revision, reason]);
    if (!pendingUnmap || pendingUnmap.signature !== signature) pendingUnmap = { signature, id: crypto.randomUUID().replaceAll('-', '') };
    state.isUnmapping = true; render();
    try {
      await unlinkMapping({ model_key: mapped.model_key, ifc_global_id: mapped.ifc_global_id, source_revision: info.source_revision, expected_version: info.verification_version, expected_lifecycle: info.mapping_lifecycle_id, reason, operation_id: pendingUnmap.id });
      pendingUnmap = null; management = null; managementVersion++;
      state.mappings = state.mappings.filter(row => row.model_key !== mapped.model_key || row.ifc_global_id !== mapped.ifc_global_id);
      state.selectedAsset = null;
      state.editingDisplayName = false;
      await refreshData({ announce: false });
      await changeReview?.reload();
      message('Mapping removed. Choose an itemit asset to create a new mapping.', 'success');
    } catch (error) {
      if (error.status === 409) { pendingUnmap = null; await loadManagement(identity(state.selectedIfc)); }
      console.warn('Unmapping failed.', error); message(displayError(error, 'The mapping could not be updated. Refresh and review it again.'), 'error');
    } finally {
      state.isUnmapping = false;
      render();
    }
  });
}
function populateFilters() {
  const currentLocation = els.location.value; const currentCollection = els.collection.value;
  els.location.replaceChildren(new Option('All locations', ''));
  els.collection.replaceChildren(new Option('All collections', ''), new Option('No collection recorded', 'NO_COLLECTION_RECORDED'));
  const locations = [...new Map(state.assets.map(asset => [locationKey(asset.current_location), asset.current_location]).filter(([key]) => key !== 'other')).entries()].sort(([left], [right]) => left.localeCompare(right)); for (const [key, location] of locations) els.location.add(new Option(location, key));
  for (const collection of state.collections) els.collection.add(new Option(collection.name, collection.id));
  if ([...els.location.options].some(option => option.value === currentLocation)) els.location.value = currentLocation;
  if ([...els.collection.options].some(option => option.value === currentCollection)) els.collection.value = currentCollection;
}
function indexedElement(element, indexes = state.indexes) {
  const id = identity(element);
  return id && indexes.get(id.modelKey)?.elements.find(candidate => identity(candidate)?.globalId === id.globalId);
}
function restoreIfcSelections(indexes) {
  const selected = indexedElement(state.selectedIfc, indexes);
  if (state.selectedIfc) state.selectedIfc = selected || { ...state.selectedIfc, _sourceMissing: true };
  state.batch = state.batch.map(entry => ({ ...entry, element: indexedElement(entry.element, indexes) || { ...entry.element, _sourceMissing: true } }));
}
async function loadIfcData({ refresh = false, revision } = {}) {
  if (state.ifcLoading || state.ifcRefreshing) return;
  const initial = !state.ifcLoaded;
  state.ifcLoading = initial; state.ifcRefreshing = refresh && !initial; state.ifcError = null; render();
  try {
    const { manifest, indexes } = await loadIfcIndexes(undefined, { forceRefresh: refresh, revision });
    const currentModel = els.model.value;
    state.indexes = indexes; state.ifcLoaded = true; restoreIfcSelections(indexes);
    const mappingModels = manifest.models.filter(model => model.key !== 'building');
    els.model.replaceChildren(new Option('All models', ''));
    for (const model of mappingModels) els.model.add(new Option(model.name || model.key, model.key));
    if ([...els.model.options].some(option => option.value === currentModel)) els.model.value = currentModel;
    els['index-state'].textContent = `${mappingModels.length} mapping models · Indexed ${formatIndexedAt(manifest.generatedAt)}`;
  } catch (error) {
    state.ifcError = error; els['index-state'].textContent = state.ifcLoaded ? 'IFC inventory is stale' : 'IFC index unavailable'; console.warn('Could not load IFC inventory.', error); message('Model data is unavailable. Refresh the page and try again.', 'error');
  } finally { state.ifcLoading = false; state.ifcRefreshing = false; updateInventoryStatus(); render(); }
}
async function refreshData({ announce = true } = {}) {
  if (state.isRefreshing) return;
  state.isRefreshing = true;
  els['refresh-data'].disabled = refreshWorkflowRunning; els['refresh-data'].setAttribute('aria-busy', String(refreshWorkflowRunning)); els['refresh-data'].textContent = refreshWorkflowRunning ? 'Synchronizing...' : 'Retrieve all data'; els['refresh-indicator'].hidden = true;
  state.assetsLoading = !state.assetsLoaded; state.mappingsLoading = !state.mappingsLoaded; state.assetsError = null; state.collectionsError = null; state.mappingsError = null; updateInventoryStatus(); render();
  if (announce) message();
  try {
  const [assetResult, collectionResult, mappingResult] = await Promise.allSettled([getAssets(), getCollections(), getMappings()]);
  if (assetResult.status === 'rejected') {
    state.assetsError = assetResult.reason; state.apiAvailable = state.assetsLoaded;
    message(assetResult.reason.message || 'Unable to retrieve ItemIT assets.', 'error');
  } else {
    const assets = assetResult.value;
    state.assets = assets; state.assetsLoaded = true;
    state.apiAvailable = true;
    const selectedAssets = [state.selectedAsset, ...state.batch.map(entry => entry.asset)].filter(Boolean);
    const missingIds = [...new Set(selectedAssets.map(asset => asset.id).filter(id => !assets.some(asset => asset.id === id)))];
    const fetched = await Promise.all(missingIds.map(async id => {
      try { return [id, await getAsset(id)]; }
      catch (error) { if (error.status === 404) return [id, null]; throw error; }
    }));
    const byId = new Map([...assets.map(asset => [asset.id, asset]), ...fetched]);
    const reconcileAsset = asset => {
      const latest = byId.get(asset.id);
      return latest && latest.is_active !== false ? latest : { ...asset, _sourceMissing: true };
    };
    if (state.selectedAsset) state.selectedAsset = reconcileAsset(state.selectedAsset);
    state.batch.forEach(entry => { if (entry.asset) entry.asset = reconcileAsset(entry.asset); });
    const unavailable = [];
    if (collectionResult.status === 'fulfilled') state.collections = collectionResult.value;
    else { state.collectionsError = collectionResult.reason; unavailable.push(`collections: ${collectionResult.reason.message}`); }
    if (mappingResult.status === 'fulfilled') { state.mappings = mappingResult.value; state.mappingsAvailable = true; state.mappingsLoaded = true; }
    else { state.mappingsError = mappingResult.reason; state.mappingsAvailable = state.mappingsLoaded; unavailable.push(`mappings: ${mappingResult.reason.message}`); }
    populateFilters();
    if (unavailable.length) message(`Loaded ${assets.length} ItemIT assets. Some mapping data is unavailable (${unavailable.join('; ')}).`, 'error');
    else { state.lastInventoryRefresh = new Date(); els['refresh-data'].title = `Inventory loaded ${formatRefreshedAt(state.lastInventoryRefresh)}`; if (announce) { message('Data refreshed successfully', 'success'); setTimeout(() => { if (els.message.textContent === 'Data refreshed successfully') message(); }, 3000); } }
  }
  } finally {
    state.isRefreshing = false; state.assetsLoading = false; state.mappingsLoading = false;
    els['refresh-data'].disabled = refreshWorkflowRunning; els['refresh-data'].setAttribute('aria-busy', String(refreshWorkflowRunning)); els['refresh-data'].textContent = refreshWorkflowRunning ? 'Synchronizing...' : 'Retrieve all data'; els['refresh-indicator'].hidden = true; updateInventoryStatus();
    render();
  }
}
async function refreshWorkspace() {
  if (refreshWorkflowRunning) return;
  refreshWorkflowRunning = true;
  const reviewNavigationVersion = changeReview?.navigationVersion();
  let showPending = false;
  let completedJob = null;
  els['refresh-data'].disabled = true; els['refresh-data'].setAttribute('aria-busy', 'true'); els['refresh-data'].textContent = 'Synchronizing...';
  setInventoryStatus('Synchronizing data...', { loading: true });
  try {
    await startupPromise;
    let result;
    try {
      result = await runRefresh({ capability: async () => { try { return await refreshCapability(); } catch (error) { if (error.status === 404 || error.status === 403) return { available: false }; throw error; } }, start: startRefresh, status: getRefreshStatus,
        onStatus: job => { setSyncStatuses(job); } });
    } catch (error) { if (error.status === 404) throw new Error('Refresh job status was lost, possibly after an API restart. Pending reviews will be reloaded; no new synchronization was started.'); throw error; }
    completedJob = result.mode === 'job' ? result.job : null;
    const ifcOutcome = result.mode === 'job' ? result.job.ifc_outcome : null;
    if (ifcOutcome) { try { localStorage.setItem(IFC_REFRESH_KEY, JSON.stringify({ nonce: `${Date.now()}-${Math.random()}`, ifc: ifcOutcome.status, fragment: result.job.fragment_outcome?.status || 'FAILED' })); } catch { /* Storage may be unavailable. */ } }
    if (result.mode === 'job' && result.job.status === 'FAILED') throw new Error(result.job.warnings?.join(' ') || 'Source refresh failed. The previous workspace has been retained.');
    if (ifcOutcome?.status === 'FAILED') {
      state.ifcError = new Error('IFC synchronization failed; the displayed inventory may be out of date.');
      els['index-state'].textContent = 'IFC inventory is stale';
      await refreshData({ announce: false });
    } else {
      await Promise.all([loadIfcData({ refresh: true, revision: ifcOutcome?.revision }), refreshData({ announce: false })]);
    }
    try {
      const rooms = await getRooms(); configureRooms(rooms.rooms); roomConfigurationStatus = 'ready';
      populateFilters(); render();
    } catch {
      configureRoomsUnavailable(); roomConfigurationStatus = 'unavailable'; render();
      throw new Error('Room information could not be refreshed. Mapping is restricted.');
    }
    if ((state.ifcError && ifcOutcome?.status !== 'FAILED') || state.assetsError || state.collectionsError || state.mappingsError) throw new Error('Some source data could not be reloaded. Previous selections have been retained; check the connection and retry.');
    showPending = true;
    if (result.mode === 'read-only') {
      changeReview?.setSourceWarning('Source synchronization was not run; current changes may be incomplete.');
      setFragmentRegistration(null);
      message('Reloaded available data only; manual source synchronization is unavailable.', '');
    } else {
      const job = result.job; const summary = job.summary || {}; setSyncStatuses(job);
      changeReview?.setSourceWarning(job.status === 'COMPLETED' ? '' : 'Some source information could not be refreshed; detected changes may be incomplete.');
      message(job.status === 'COMPLETED' ? (summary.requiring_review ? `Data refreshed successfully. ${summary.requiring_review} mapping(s) require review.` : 'Data refreshed successfully. No new changes detected.') : 'Source refresh did not fully complete; see the summary.', job.status === 'COMPLETED' ? 'success' : 'error');
      if (job.status === 'COMPLETED' && summary.requiring_review === 0) setTimeout(() => { if (els.message.textContent === 'Data refreshed successfully. No new changes detected.') message(); }, 5000);
    }
  } catch (error) {
    changeReview?.setSourceWarning('Source refresh failed; detected changes may be incomplete.');
    if (completedJob) setSyncStatuses(completedJob);
    console.warn('Workspace refresh failed.', error); message(displayError(error, 'Unable to refresh data. Try again.'), 'error');
  } finally {
    try {
      if (showPending) await changeReview?.refreshCompleted(reviewNavigationVersion);
      else await changeReview?.reload();
    } finally {
      refreshWorkflowRunning = false; els['refresh-data'].disabled = false; els['refresh-data'].setAttribute('aria-busy', 'false'); els['refresh-data'].textContent = 'Retrieve all data';
    }
  }
}
async function preselectRequestedAsset() {
  const assetId = new URLSearchParams(window.location.search).get('asset_id');
  if (!assetId) return;
  const asset = state.assets.find(candidate => candidate.id === assetId);
  if (!asset) { message('The requested itemit asset is unavailable in the current inventory.', 'error'); return; }
  await selectAsset(asset);
  const url = new URL(window.location.href);
  url.searchParams.delete('asset_id');
  window.history.replaceState({}, '', url);
}
async function preselectRequestedIfc() {
  const params = new URLSearchParams(window.location.search);
  const modelKey = params.get('model_key'); const globalId = params.get('ifc_global_id');
  if (!modelKey && !globalId) return;
  if (!modelKey || !globalId) { message('The requested IFC selection is incomplete.', 'error'); return; }
  const source = state.indexes.get(modelKey)?.elements.find(element => identity(element)?.globalId === globalId);
  if (!source) { message('The requested IFC element is unavailable in the current model index.', 'error'); return; }
  const element = resolveMappingIdentity(source, state.indexes);
  if (!element) { message('The requested Building Overview element does not resolve to one mapping model.', 'error'); return; }
  if ([...els.model.options].some(option => option.value === element.identity.modelKey)) {
    els.model.value = element.identity.modelKey;
    els.model.dispatchEvent(new Event('change', { bubbles: true }));
  }
  await selectIfc(element);
  const url = new URL(window.location.href);
  url.searchParams.delete('model_key'); url.searchParams.delete('ifc_global_id');
  window.history.replaceState({}, '', url);
}
function openRequestedChangeReview() {
  const url = new URL(window.location.href);
  if (url.searchParams.get('view') !== 'change-review') return;
  document.getElementById('change-review-view').click();
  url.searchParams.delete('view');
  window.history.replaceState({}, '', url);
}
async function start() {
  try { const result = await getRooms(); configureRooms(result.rooms); roomConfigurationStatus = 'ready'; } catch { roomConfigurationStatus = 'unavailable'; }
  render();
  try { maintenanceAuthorized = Boolean((await verificationCapability()).can_verify); } catch { maintenanceAuthorized = false; }
  try { resolutionAllowed = Boolean((await resolutionCapability()).can_unlink); } catch { resolutionAllowed = false; }
  if (!maintenanceAuthorized) message('Read-only mode: mapping writes are disabled or the API is unavailable.', '');
  changeReview = setupChangeReview({ capability: verificationCapability, load: getPendingVerification, verify: verifyMapping, reloadSources: () => Promise.all([loadIfcData({ refresh: true }), refreshData({ announce: false })]), onReviewAvailability: known => { reviewKnown = known; renderIfcList(); renderAssets(); }, onRecords: rows => { reviewKnown = true; pendingReviews = rows; renderIfcList(); renderAssets(); renderDisplayName(); },
    onManage: row => switchMode('single', () => { const indexed = state.indexes.get(row.model_key)?.elements.find(element => element.identity?.globalId === row.ifc_global_id); state.selectedIfc = indexed || { identity: { modelKey: row.model_key, globalId: row.ifc_global_id }, name: row.ifc_name || row.display_name || 'Unavailable IFC element', ifcType: row.detected_sources?.ifc?.ifc_type || row.verified_snapshots?.ifc?.ifc_type, _sourceMissing: true }; state.selectedAsset = state.assets.find(asset => asset.id === row.itemit_item_id) || { id: row.itemit_item_id, name: row.itemit_name || 'Unavailable itemit asset', _sourceMissing: true }; if ([...els.model.options].some(option => option.value === row.model_key)) els.model.value = row.model_key; render(); void loadManagement(identity(state.selectedIfc)); }),
  });
  const ifcRequest = loadIfcData();
  const inventoryRequest = refreshData({ announce: false });
  await Promise.all([ifcRequest, inventoryRequest]);
  await preselectRequestedAsset();
  await preselectRequestedIfc();
  openRequestedChangeReview();
  render();
  return;
  try { const { manifest, indexes } = await loadIfcIndexes(); state.indexes = indexes; const mappingModels = manifest.models.filter(model => model.key !== 'building'); for (const model of mappingModels) els.model.add(new Option(model.name || model.key, model.key)); els['index-state'].textContent = `${mappingModels.length} mapping models · Indexed ${formatIndexedAt(manifest.generatedAt)}`; }
  catch (error) { els['index-state'].textContent = 'IFC index required'; console.warn('IFC index is unavailable.', error); message('Model data is unavailable. Refresh the page and try again.', 'error'); return; }
  await Promise.all([ifcRequest, inventoryRequest]);
  await preselectRequestedAsset();
  await preselectRequestedIfc();
  render();
}
for (const control of [els['ifc-query'], els['ifc-scope'], els['ifc-status']]) control.addEventListener(control.tagName === 'INPUT' ? 'input' : 'change', () => { state.ifcPage = 0; els['clear-ifc-filters'].hidden = !(els['ifc-query'].value || els['ifc-scope'].value !== 'likely' || els['ifc-status'].value); render(); });
for (const control of [els['asset-query'], els.location, els.collection, els['asset-status']]) control.addEventListener(control.tagName === 'INPUT' ? 'input' : 'change', () => { state.page = 0; render(); });
els.model.addEventListener('change', () => { selectionVersion++; state.selectedIfc = null; state.selectedAsset = null; state.ifcPage = 0; render(); });
els['single-mode'].addEventListener('click', () => switchMode('single'));
els['batch-mode'].addEventListener('click', () => switchMode('batch'));
els['clear-batch'].addEventListener('click', () => { if (state.isSubmitting || state.isUnmapping) return; selectionVersion++; if (state.mode === 'batch') state.batch = []; state.selectedIfc = null; state.selectedAsset = null; expandedDetails[state.mode].clear(); managementVersion++; management = null; render(); });
els['select-visible'].addEventListener('change', () => { const eligible = elementsForCurrentModel().filter(eligibleIfc).slice(state.ifcPage * PAGE_SIZE, (state.ifcPage + 1) * PAGE_SIZE).filter(element => !isConfirmed(element) && isAvailableForNewMapping(element)); if (els['select-visible'].checked) eligible.forEach(addBatch); else { const visible = new Set(eligible.map(keyOf)); const index = state.batch.findIndex(entry => keyOf(entry.element) === keyOf(state.selectedIfc)); state.batch = state.batch.filter(entry => !visible.has(keyOf(entry.element))); if (visible.has(keyOf(state.selectedIfc))) activateBatchFallback(Math.max(0, index)); render(); } });
els['assign'].addEventListener('click', assignBatchAsset);
for (const [toggle, panel] of [[els['ifc-filter-toggle'], els['ifc-filter-panel']], [els['asset-filter-toggle'], els['asset-filter-panel']]]) toggle.addEventListener('click', () => { panel.hidden = !panel.hidden; toggle.setAttribute('aria-expanded', String(!panel.hidden)); });
els['ifc-previous'].addEventListener('click', () => { state.ifcPage -= 1; renderIfcList(); }); els['ifc-next'].addEventListener('click', () => { state.ifcPage += 1; renderIfcList(); });
els['previous'].addEventListener('click', () => { state.page -= 1; renderAssets(); }); els.next.addEventListener('click', () => { state.page += 1; renderAssets(); });
els['clear-ifc-filters'].addEventListener('click', () => { els['ifc-query'].value = ''; els['ifc-scope'].value = 'likely'; els['ifc-status'].value = ''; state.ifcPage = 0; els['clear-ifc-filters'].hidden = true; render(); });
els['clear-asset-filters'].addEventListener('click', () => { els['asset-query'].value = ''; els.location.value = ''; els.collection.value = ''; els['asset-status'].value = ''; for (const id of ['location', 'collection', 'asset-status']) selectControls[id].refresh(); state.page = 0; render(); });
els['refresh-data'].addEventListener('click', () => { void refreshWorkspace(); });
els.confirm.addEventListener('click', confirmMappings);
els.unmap.addEventListener('click', unmapSelectedMapping);
document.getElementById('edit-display-name').addEventListener('click', () => { state.editingDisplayName = true; render(); document.getElementById('display-name-input').focus(); });
document.getElementById('cancel-display-name').addEventListener('click', () => { state.editingDisplayName = false; render(); });
document.getElementById('display-name-editor').addEventListener('submit', async event => { event.preventDefault(); const mapped = state.selectedIfc && mappingFor(state.selectedIfc); const input = document.getElementById('display-name-input'); const value = input.value; if (!mapped || !value.trim()) { message('Display name cannot be empty.', 'error'); return; } const save = document.getElementById('save-display-name'); if (save.disabled) return; save.disabled = true; save.textContent = 'Saving…'; try { const updated = await updateDisplayName({ model_key: mapped.model_key, ifc_global_id: mapped.ifc_global_id, display_name: value }); const index = state.mappings.findIndex(row => row.model_key === updated.model_key && row.ifc_global_id === updated.ifc_global_id); if (index >= 0) state.mappings[index] = updated; state.editingDisplayName = false; if (identity(state.selectedIfc)?.globalId === mapped.ifc_global_id && identity(state.selectedIfc)?.modelKey === mapped.model_key) await loadManagement(identity(state.selectedIfc)); message('Display name saved.', 'success'); } catch (error) { console.warn('Display name update failed.', error); message(displayError(error, 'The display name could not be saved. Try again.'), 'error'); } finally { save.disabled = false; save.textContent = 'Save'; render(); } });
startupPromise = start();
