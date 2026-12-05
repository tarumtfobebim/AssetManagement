export function isConfirmedMapping(mapping) {
  return mapping?.is_mapped === true || mapping?.mapping_status === 'CONFIRMED';
}

export function matchesMappingState(mapping, filter) {
  if (!filter) return true;
  if (filter === 'CONFIRMED') return isConfirmedMapping(mapping);
  if (filter === 'UNMAPPED') return !isConfirmedMapping(mapping);
  return false;
}

export function mappingCategory(mapping, pendingRows, reviewKnown = true) {
  if (!isConfirmedMapping(mapping)) return 'UNMAPPED';
  if (!reviewKnown) return 'UNKNOWN';
  return (pendingRows || []).some(row => row.model_key === mapping.model_key && row.ifc_global_id === mapping.ifc_global_id) ? 'REVIEW' : 'CONFIRMED';
}

export function mappingForIfc(mappings, modelKey, ifcGlobalId) {
  return (mappings || []).find(mapping => (
    isConfirmedMapping(mapping)
    && mapping.model_key === modelKey
    && mapping.ifc_global_id === ifcGlobalId
  )) || null;
}

export function mappingsForSelection(mappings, modelKey, ifcGlobalId) {
  return (mappings || []).filter(mapping => isConfirmedMapping(mapping)
    && mapping.ifc_global_id === ifcGlobalId
    && (modelKey === 'building' || mapping.model_key === modelKey));
}

export function healthSelectionIdentity(modelKey, globalId, indexes) {
  if (modelKey !== 'building') return { modelKey, globalId };
  const matches = [...indexes.entries()].filter(([key, elements]) => key !== 'building' && elements.has(globalId));
  return matches.length === 1 ? { modelKey: matches[0][0], globalId } : null;
}

export function mappedIfcDisplayName(mapping, indexedElement) {
  const ifcName = indexedElement?.name;
  const stored = typeof mapping?.display_name === 'string' ? mapping.display_name : '';
  // Automatic display-name selection compares normalized values. If it selected
  // the IFC source, display the original indexed name without rewriting it.
  if (ifcName && mapping?.display_name_source === 'AUTO' && stored.trim() === ifcName.trim()) return ifcName;
  return stored.trim() ? stored : ifcName || indexedElement?.globalId || mapping?.ifc_global_id || 'Unnamed IFC element';
}
