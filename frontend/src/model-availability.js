// Independent status vocabulary for the IFC inventory, fragment handoff, and
// local viewer. A fragment's bytes prove integrity, not IFC provenance.
export function inventoryAvailability(syncStatus, hasInventory = false) {
  if (!hasInventory) return 'Unavailable';
  if (syncStatus?.inventoryStatus === 'UNAVAILABLE') return 'Unavailable';
  if (syncStatus?.inventoryStatus === 'SYNCHRONIZATION_REQUIRED' || syncStatus?.lastAttempt?.status === 'FAILED') return 'Synchronization required';
  return 'Available';
}

export function fragmentAvailability(metadata) {
  if (!metadata?.available) return 'Unavailable';
  return metadata.attemptStatus && metadata.attemptStatus !== 'SUCCESS' ? 'Validation required' : 'Available';
}

export function associationAvailability(metadata) {
  if (!metadata?.ifcSourceSha256 || !metadata?.fragmentSha256) return 'Missing provenance';
  return metadata.associationStatus === 'VERIFIED' ? 'Verified' : 'Unverified';
}

export function viewerAvailability(state) {
  return state === 'LOADED' ? 'Loaded' : state === 'LOADING' ? 'Loading' : 'Failed';
}

export function statusTone(value) {
  if (['Available', 'Loaded'].includes(value)) return 'healthy';
  if (['Loading', 'Synchronization required', 'Validation required'].includes(value)) return 'attention';
  return 'unavailable';
}
