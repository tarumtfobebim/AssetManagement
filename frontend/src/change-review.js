export function matchesReview(row, filter, query = '') {
  const status = row.verification_status || 'BASELINE_REQUIRED';
  const changes = row.detected_changes || [];
  const restored = (row.restored_sources || []).length > 0 || changes.some(change => change.type === 'RESTORED');
  const unavailable = Boolean(row.room_issue) || status === 'UNABLE_TO_VERIFY' || (row.unavailable_sources || []).length > 0;
  if (filter === 'deleted' && !['ITEMIT_DELETED', 'IFC_DELETED', 'BOTH_DELETED'].includes(status)) return false;
  if (filter === 'unavailable' && !unavailable && !restored) return false;
  if (filter === 'modified' && !changes.some(change => change.type === 'MODIFIED') && !(status === 'PENDING_VERIFICATION' && !changes.length && !restored && !unavailable)) return false;
  const value = [row.display_name, row.model_key, row.ifc_global_id, row.itemit_item_id, row.ifc_name, row.itemit_name, row.verified_snapshots?.ifc?.ifc_name, row.verified_snapshots?.itemit?.name, row.detected_sources?.ifc?.ifc_name, row.detected_sources?.itemit?.name].join(' ').toLowerCase();
  return value.includes(query.trim().toLowerCase());
}

export function canVerify(row, capability) {
  return Boolean(capability?.can_verify && row?.source_revision && ['PENDING_VERIFICATION', 'BASELINE_REQUIRED'].includes(row.verification_status || 'BASELINE_REQUIRED') && row.detected_sources?.ifc && row.detected_sources?.itemit && !(row.unavailable_sources || []).length);
}

export function displayValue(value) {
  if (value === null || value === undefined) return 'Not available';
  if (Array.isArray(value)) return value.length ? value.map(displayValue).join('; ') : 'None';
  if (typeof value === 'object') return Object.entries(value).map(([key, entry]) => `${key.replaceAll('_', ' ')}: ${displayValue(entry)}`).join('; ') || 'None';
  return String(value);
}

export function propertyLabel(field) {
  return ({ ifc_name: 'Element name', ifc_type: 'IFC type', ifc_description: 'Description', ifc_object_type: 'Object type', ifc_tag: 'Tag', ifc_classification: 'Classification', name: 'Asset name', serial: 'Serial number', description: 'Description', type: 'Asset type', current_location: 'Location', location: 'Location', collections: 'Collections', archived: 'Archived status' })[field] || String(field || '').replaceAll('_', ' ');
}

export function propertyValue(field, value) {
  if (field === 'archived' && typeof value === 'boolean') return value ? 'Archived' : 'Active';
  return displayValue(value);
}

export function createVerificationAction({ verify, confirm, reload }) {
  let submitting = false;
  return async row => {
    if (submitting) return { status: 'busy' };
    if (!confirm('Accept the latest source values as the new verified baseline? The existing IFC–itemit relationship will remain unchanged.')) return { status: 'cancelled' };
    submitting = true;
    try {
      await verify({ model_key: row.model_key, ifc_global_id: row.ifc_global_id, source_revision: row.source_revision });
      await reload();
      return { status: 'verified' };
    } catch (error) {
      if (error.status === 409) { await reload(); return { status: 'stale' }; }
      throw error;
    } finally { submitting = false; }
  };
}

// Describe simultaneous conditions without changing backend status or verification rules.
export function reviewPresentation(row, roomState) {
  const state = row.verification_status || 'BASELINE_REQUIRED';
  const changes = row.detected_changes || [];
  const restored = [...new Set([...(row.restored_sources || []), ...changes.filter(c => c.type === 'RESTORED').map(c => c.source)].filter(s => s === 'ifc' || s === 'itemit'))];
  const modified = changes.filter(c => c.type === 'MODIFIED');
  const deleted = ['IFC_DELETED', 'ITEMIT_DELETED', 'BOTH_DELETED'].includes(state);
  const titles = [];
  if (state === 'IFC_DELETED' || state === 'BOTH_DELETED') titles.push('IFC element deleted');
  if (state === 'ITEMIT_DELETED' || state === 'BOTH_DELETED') titles.push('ItemIT asset deleted');
  for (const source of restored) titles.push(source === 'ifc' ? 'IFC element restored' : 'ItemIT asset restored');
  if (modified.length) titles.push('Properties modified');
  if (state === 'UNABLE_TO_VERIFY' || row.unavailable_sources?.length) titles.push('Source unavailable');
  if (roomState === 'mismatch') titles.push('Location mismatch');
  if (!titles.length) titles.push(state === 'BASELINE_REQUIRED' ? 'Initial review required' : 'Review required');
  return { titles, restored, modified, deleted, action: deleted || roomState === 'mismatch' ? 'Resolve mapping' : restored.length && !modified.length ? 'Confirm restoration' : state === 'BASELINE_REQUIRED' ? 'Verify baseline' : 'Verify changes' };
}
