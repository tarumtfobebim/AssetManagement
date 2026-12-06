import { matchesReview, canVerify, displayValue, propertyLabel as friendlyPropertyLabel, propertyValue, createVerificationAction, reviewPresentation } from './change-review.js';
import { attachCopyField } from './copy-field.js';
import { makeSearchableSelect } from './searchable-select.js';
import { mappingDisplayName } from './mapping-presentation.js';
import { roomCompatibility } from './room-resolution.js';
import { displayError } from './api.js';

export function setupChangeReview({ capability, load, verify, reloadSources, onRecords = () => {}, onReviewAvailability = () => {}, onManage = () => {} }) {
  const panel = document.querySelector('.review-panel');
  const normalContent = panel.querySelector('.review-content');
  const normalActions = panel.querySelector('.actions');
  const heading = panel.querySelector('h2');
  const kicker = panel.querySelector('.panel-kicker');
  const modeLabel = document.getElementById('mode-label');
  const mappingView = document.getElementById('mapping-review-view');
  const changeView = document.getElementById('change-review-view');
  const count = document.getElementById('change-review-count');
  const exitNotice = document.createElement('p'); exitNotice.setAttribute('role', 'status'); exitNotice.className = 'message'; exitNotice.hidden = true; panel.insertBefore(exitNotice, normalActions);
  const root = document.createElement('section'); root.className = 'change-review'; root.hidden = true; root.setAttribute('aria-label', 'Change review'); root.tabIndex = 0;
  root.innerHTML = `<div class="change-review-toolbar"><label><span class="sr-only">Filter changes</span><select data-filter aria-label="Filter detected changes"><option value="all">All changes</option><option value="modified">Modified properties</option><option value="deleted">Deleted assets</option><option value="unavailable">Data unavailable</option></select></label><label><span class="sr-only">Search assets</span><input type="search" data-search placeholder="Search assets..." /></label></div><p data-notice role="status" aria-live="polite"></p><div data-list class="change-review-list"></div><div data-detail class="change-review-detail"></div>`;
  panel.insertBefore(root, normalContent);
  const reviewBody = document.createElement('div'); reviewBody.className = 'change-review-body'; root.append(reviewBody);
  for (const child of [root.querySelector('[data-notice]'), root.querySelector('[data-list]'), root.querySelector('[data-detail]')]) reviewBody.append(child);
  const list = root.querySelector('[data-list]'), detail = root.querySelector('[data-detail]'), notice = root.querySelector('[data-notice]');
  const filter = root.querySelector('[data-filter]'), search = root.querySelector('[data-search]');
  const filterDropdown = makeSearchableSelect(filter, { searchable: false, portal: true, ariaLabel: 'Filter detected changes' });
  let rows = [], warnings = [], sourceWarning = '', access = { can_read: false, can_verify: false }, selected = null, active = false, loading = false, busy = false, error = '', feedback = '', loadVersion = 0, navigationVersion = 0, currentLoad = null, countKnown = false;
  const key = row => `${row.model_key}\u0000${row.ifc_global_id}`;
  const node = (tag, value, className) => { const el = document.createElement(tag); if (value != null) el.textContent = value; if (className) el.className = className; return el; };
  const label = status => ({ VERIFIED: 'Verified', CONFIRMED: 'Confirmed', UNABLE_TO_VERIFY: 'Data unavailable', PENDING_VERIFICATION: 'Awaiting review', BASELINE_REQUIRED: 'Initial review required', IFC_DELETED: 'IFC element deleted', ITEMIT_DELETED: 'itemit asset deleted', BOTH_DELETED: 'Both sources deleted' }[status] || 'Review required');
  const propertyLabel = (field, source) => { const cell = node('th'); cell.append(node('span', friendlyPropertyLabel(field)), node('span', source === 'ifc' ? 'IFC' : 'ItemIT', 'review-property-source')); return cell; };
  function toggleRecord(recordKey) {
    const scrollTop = reviewBody.scrollTop;
    selected = selected === recordKey ? null : recordKey;
    feedback = '';
    render();
    reviewBody.scrollTop = scrollTop;
  }
  const room = model => ({ black: 'Black Room', white: 'White Room', foyer: 'Foyer', research: 'Research Room', building: 'Building Overview' }[model] || model || '');
  const date = value => { const parsed = new Date(value); return value && !Number.isNaN(parsed.getTime()) ? parsed.toLocaleString() : ''; };
  function render() {
    root.hidden = !active; normalContent.hidden = active; normalActions.hidden = active;
    if (!active) filterDropdown.close();
    heading.textContent = active ? 'Change Review' : 'Mapping review'; kicker.hidden = active; kicker.textContent = 'Pair'; modeLabel.hidden = active;
    mappingView.classList.toggle('active', !active); changeView.classList.toggle('active', active);
    mappingView.setAttribute('aria-pressed', String(!active)); changeView.setAttribute('aria-pressed', String(active));
    count.textContent = countKnown ? `(${rows.length})` : '(—)';
    detail.remove(); list.replaceChildren(); detail.replaceChildren();
    const visible = rows.filter(row => matchesReview(row, filter.value, search.value));
    const warningOnly = warnings.filter(row => !rows.some(item => key(item) === key(row)));
    const visibleWarnings = warningOnly.filter(row => ['all', 'unavailable'].includes(filter.value) && matchesReview(row, 'unavailable', search.value));
    const total = rows.length;
    const filtered = filter.value !== 'all' || search.value.trim();
    const countText = `${total} ${total === 1 ? 'change' : 'changes'} to review`;
    notice.textContent = loading ? 'Loading pending reviews…' : error || feedback || (!access.can_read ? 'Change review is disabled or not authorized.' : total ? `${filtered ? `${visible.length} ${visible.length === 1 ? 'change' : 'changes'} shown · ` : ''}${countText}` : sourceWarning);
    if (!active || loading || error || !access.can_read) return;
    if (sourceWarning && total) list.append(node('p', sourceWarning, 'change-review-warning'));
    for (const row of visibleWarnings) { const warning = node('p', null, 'change-review-warning'); warning.append(document.createTextNode(`Data unavailable for ${mappingDisplayName(row, null, null)}. This does not mean the asset was deleted. `)); const manage = node('button', 'View mapping', 'secondary'); manage.type = 'button'; manage.addEventListener('click', () => { showMapping(); onManage(row); }); warning.append(manage); list.append(warning); }
    if (!sourceWarning && !warnings.length && !rows.length) { const empty = node('div', null, 'change-review-empty'); empty.append(node('span', '✓', 'change-review-empty-icon'), node('strong', "You're up to date"), node('p', 'No changes require review at the moment.')); list.append(empty); }
    let selectedCard = null;
    if (visible.length) list.append(node('h3', 'Mapped assets'));
    for (const row of visible) {
      const card = node('article', null, 'change-review-card'); const button = node('button', null, 'change-review-row'); button.type = 'button'; button.setAttribute('aria-expanded', String(selected === key(row))); button.setAttribute('aria-pressed', String(selected === key(row)));
      const name = mappingDisplayName(row, { name: row.itemit_name || row.detected_sources?.itemit?.name || row.verified_snapshots?.itemit?.name }, { name: row.ifc_name || row.detected_sources?.ifc?.ifc_name || row.verified_snapshots?.ifc?.ifc_name });
      const roomState = row.room_issue || roomCompatibility(row.model_key, row.detected_sources?.itemit?.current_location);
      const presentation = reviewPresentation(row, roomState);
      const restoration = presentation.restored.length > 0;
      if (restoration) card.classList.add('restoration-review-card');
      button.append(node('strong', name));
      if (restoration) button.append(node('span', label(row.verification_status), 'restoration-review-badge'));
      button.append(node('span', `${room(row.model_key)} - ${date(row.detected_at) || 'Detection time unavailable'}`));
      if (!restoration || selected !== key(row)) button.append(node('span', presentation.titles.join(' / ')));
      if (presentation.modified.length) button.append(node('span', `${presentation.modified.length} modified ${presentation.modified.length === 1 ? 'property' : 'properties'}`));
      button.addEventListener('click', () => toggleRecord(key(row))); card.append(button); list.append(card); if (selected === key(row)) selectedCard = card;
    }
    if (!visible.length && !visibleWarnings.length && (total || warningOnly.length) && filtered) list.append(node('p', 'No matching changes. Try another filter.'));
    if (!selectedCard) return;
    selectedCard.append(detail);
    const row = rows.find(item => key(item) === selected); if (!row) return;
    const state = row.verification_status || 'BASELINE_REQUIRED';
    const roomState = row.room_issue || roomCompatibility(row.model_key, row.detected_sources?.itemit?.current_location);
    const presentation = reviewPresentation(row, roomState);
    if (presentation.restored.length) {
      detail.classList.add('restoration-review-detail');
      const title = node('h3', null, 'restoration-review-title');
      const icon = node('span', '\u27f2'); icon.setAttribute('aria-hidden', 'true');
      title.append(icon, node('span', presentation.titles.join(' / '))); detail.append(title);
    } else detail.classList.remove('restoration-review-detail');
    const comparison = (previous, current, previousLabel = 'Previous status', currentLabel = 'Current status') => {
      const box = node('dl', null, 'change-review-conditions');
      for (const [name, value] of [[previousLabel, previous], [currentLabel, current]]) {
        const column = node('div'); column.append(node('dt', name), node('dd', value)); box.append(column);
      }
      detail.append(box);
    };
    const retained = row.mapping_status === 'CONFIRMED' || row.is_mapped === true;
    if (state === 'BASELINE_REQUIRED') detail.append(node('p', 'Review current values to establish an initial baseline.', 'change-review-warning'));
    if (presentation.deleted) {
      detail.append(node('p', `A source was deleted.${retained ? ' The existing mapping is retained.' : ''} Resolve the mapping to continue.`));
      const source = state === 'IFC_DELETED' ? 'ifc' : state === 'ITEMIT_DELETED' ? 'itemit' : null;
      comparison(source && row.verified_snapshots?.[source] ? 'Available at last verification' : 'Unknown', 'Deleted');
    }
    if (row.unavailable_sources?.length || state === 'UNABLE_TO_VERIFY') {
      detail.append(node('p', 'Source data is unavailable. This does not mean it was deleted.', 'change-review-warning'));
      const sources = row.unavailable_sources || [];
      const previous = sources.length && sources.every(source => row.verified_snapshots?.[source]) ? 'Available at last verification' : 'Unknown';
      comparison(previous, 'Unavailable');
    }
    if (roomState === 'mismatch') {
      detail.append(node('p', 'The ItemIT asset is in a different room. Resolve the mapping before verification.', 'change-review-warning'));
      comparison(displayValue(row.verified_snapshots?.itemit?.current_location), displayValue(row.detected_sources?.itemit?.current_location ?? row.room_current_location), 'Previous location', 'Current location');
    } else if (roomState !== 'same' && !presentation.deleted) {
      detail.append(node('p', 'Room compatibility is unavailable. Resolve the location before verification.', 'change-review-warning'));
    }
    for (const source of presentation.restored) {
      const sourceName = source === 'ifc' ? 'IFC element' : 'ItemIT asset';
      const prior = (row.restored_sources || []).includes(source) ? 'Deleted' : 'Unknown';
      detail.append(node('p', `The ${prior === 'Deleted' ? 'previously deleted ' : ''}${sourceName} is available again.${retained ? ' Its existing mapping has been retained.' : ''}`));
      comparison(prior, 'Restored', 'Previous condition', 'Current condition');
      const indicators = node('ul', null, 'restoration-review-indicators');
      const latest = row.detected_sources?.[source];
      const expected = source === 'ifc' ? row.ifc_global_id : row.itemit_item_id;
      const actual = source === 'ifc' ? latest?.ifc_global_id : latest?.id;
      const add = (value, valid = true) => { const item = node('li', null, valid ? '' : 'is-warning'); const icon = node('span', valid ? '\u2713' : '!'); icon.setAttribute('aria-hidden', 'true'); item.append(icon, node('span', value)); indicators.append(item); };
      if (expected && actual) add(`Original ${source === 'ifc' ? 'GlobalId' : 'UUID'} ${expected === actual ? 'matched' : 'does not match'}`, expected === actual);
      if (latest && row.verified_snapshots?.[source] && !presentation.modified.some(change => change.source === source)) add('No detected property differences');
      if (roomState === 'same') add('Room compatibility valid');
      if (retained) add('Existing mapping retained');
      if (indicators.childElementCount) detail.append(indicators);
    }
    if (presentation.restored.length && !presentation.deleted && roomState === 'same' && !presentation.modified.length && !(row.unavailable_sources || []).length) detail.append(node('p', 'Confirm the restoration to complete this review.'));
    const changes = presentation.modified;
    if (changes.length) {
      const table = node('table', null, 'change-review-table'); const head = node('thead'); const header = node('tr');
      for (const title of ['Source / field', 'Last verified', 'Latest detected']) header.append(node('th', title)); head.append(header); table.append(head);
      const body = node('tbody');
      for (const change of changes) { const tr = node('tr'); tr.append(propertyLabel(change.field || change.type, change.source), node('td', propertyValue(change.field, change.previous)), node('td', propertyValue(change.field, change.latest))); body.append(tr); }
      table.append(body); detail.append(table);
    } else if (state === 'BASELINE_REQUIRED') {
      for (const source of ['ifc', 'itemit']) {
        const section = node('section', null, 'change-review-snapshot'); section.append(node('h4', `${source.toUpperCase()} source`));
        const table = node('table', null, 'change-review-table');
        const previous = row.verified_snapshots?.[source] || {}; const latest = row.detected_sources?.[source] || {};
        const fields = [...new Set([...Object.keys(previous), ...Object.keys(latest)])];
        if (!fields.length) section.append(node('p', 'No source information available.'));
        for (const field of fields) { const tr = node('tr'); tr.append(node('th', field.replaceAll('_', ' ')), node('td', displayValue(previous[field])), node('td', displayValue(latest[field]))); table.append(tr); }
        section.append(table); detail.append(section);
      }
    }
    const technical = node('details', null, 'mapping-details'); technical.append(node('summary', 'Mapping details'));
    const info = node('dl', null, 'change-review-info');
    for (const [name, value, copy] of [['IFC element name', row.detected_sources?.ifc?.ifc_name ?? row.verified_snapshots?.ifc?.ifc_name], ['itemit asset name', row.detected_sources?.itemit?.name ?? row.verified_snapshots?.itemit?.name], ...(presentation.restored.length ? [] : [['Mapping status', label(row.mapping_status || 'CONFIRMED')]]), ['Last verified', date(row.last_verified_at)], ['IFC GlobalId', row.ifc_global_id, true], ['itemit UUID', row.itemit_item_id, true]]) {
      const field = node('dd', displayValue(value));
      if (copy && value) { field.replaceChildren(); const code = node('code', displayValue(value)); const button = node('button', '⧉', 'copy-id'); field.append(code, button); attachCopyField(button, value, name); }
      info.append(node('dt', name), field);
    }
    for (const source of presentation.restored) {
      const expected = source === 'ifc' ? row.ifc_global_id : row.itemit_item_id;
      const actual = source === 'ifc' ? row.detected_sources?.ifc?.ifc_global_id : row.detected_sources?.itemit?.id;
      if (expected && actual) info.append(node('dt', `${source === 'ifc' ? 'GlobalId' : 'UUID'} comparison`), node('dd', expected === actual ? 'Matched' : 'Does not match'));
    }
    info.append(node('dt', 'Room compatibility'), node('dd', roomState === 'same' ? 'Valid' : roomState === 'mismatch' ? 'Mismatch' : 'Unavailable'));
    technical.append(info);
    if (presentation.restored.length) technical.append(node('p', 'Property comparisons use available monitored fields. Missing or unavailable properties may not have been compared.'));
    detail.append(technical);
    const actions = node('div', null, 'change-review-actions');
    const later = node('button', 'Review later', 'secondary'); later.type = 'button'; later.disabled = busy; later.addEventListener('click', () => { const scrollTop = reviewBody.scrollTop; selected = null; feedback = 'Review saved for later.'; render(); reviewBody.scrollTop = scrollTop; }); actions.append(later);
    if (presentation.deleted || roomState === 'mismatch') {
      const manage = node('button', 'Resolve mapping');
      manage.type = 'button'; manage.addEventListener('click', () => { showMapping(); onManage(row); }); actions.append(manage); detail.append(actions);
    } else {
    const submit = node('button', presentation.action); submit.type = 'button'; submit.disabled = busy || !canVerify(row, access) || roomState !== 'same';
    submit.addEventListener('click', async () => {
      if (busy || !canVerify(row, access)) return;
      busy = true; render();
      try {
        const result = await submitAction(row);
        if (result.status === 'verified') {
          selected = null; feedback = 'Verification saved. The mapping relationship is unchanged.';
          try { await reloadSources(); } catch { feedback += ' Source lists could not be reloaded.'; }
          if (!error && access.can_read && rows.length === 0) { active = false; exitNotice.textContent = feedback; exitNotice.hidden = false; feedback = ''; }
        }
        if (result.status === 'stale') feedback = 'The source changed after this review opened. Review the updated values and confirm again.';
      } catch (cause) { console.warn('Mapping verification failed.', cause); feedback = displayError(cause, 'Couldn’t save this review. Refresh and try again.'); }
      finally { busy = false; render(); }
    }); actions.append(submit); detail.append(actions);
    if (!access.can_verify) detail.append(node('p', 'Verification is not authorized for this session.'));
    }

  }
  function reload() {
    const version = ++loadVersion;
    loading = true; error = ''; render();
    const request = (async () => { try {
      const nextAccess = await capability();
      const result = nextAccess.can_read ? await load() : [];
      if (version !== loadVersion) return;
      access = nextAccess;
      if (!access.can_read) { countKnown = false; onReviewAvailability(false); error = 'Change review is disabled or not authorized.'; }
      else { if (!Array.isArray(result)) throw new Error('Invalid review response'); const allRows = [...new Map(result.map(row => [key(row), row])).values()]; warnings = allRows.filter(row => row.unavailable_sources?.length); rows = allRows; countKnown = true; if (selected && !rows.some(row => key(row) === selected)) selected = null; onRecords(allRows); }
    } catch (cause) { if (version === loadVersion) { console.warn('Could not load pending mapping reviews.', cause); countKnown = false; onReviewAvailability(false); error = cause.status === 403 ? 'Change review is not authorized.' : 'Couldn’t load mapping reviews. Try again.'; } }
    finally { if (version === loadVersion) { loading = false; render(); } }
    })();
    currentLoad = request;
    return request;
  }
  const submitAction = createVerificationAction({ verify, confirm: text => window.confirm(text), reload });
  function showMapping() { navigationVersion++; active = false; feedback = ''; render(); }
  mappingView.addEventListener('click', showMapping);
  changeView.addEventListener('click', () => { navigationVersion++; active = true; exitNotice.hidden = true; render(); void reload(); });
  filter.addEventListener('change', render); search.addEventListener('input', render);
  void reload();
  return { reload, setSourceWarning(value) { sourceWarning = value || ''; render(); }, navigationVersion: () => navigationVersion, async refreshCompleted(startVersion = navigationVersion) { let pending = reload(); do { await pending; if (pending === currentLoad) break; pending = currentLoad; } while (pending); if (error || !access.can_read || startVersion !== navigationVersion) return; active = rows.length > 0; if (active) exitNotice.hidden = true; render(); } };
}
