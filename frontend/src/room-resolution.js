let registry = [];
export function configureRoomsUnavailable() { registry = []; }
export function configureRooms(value) {
  if (!Array.isArray(value) || !value.length || value.some(room => !room?.modelKey || !Array.isArray(room.locations))) throw new Error('Room information is unavailable.');
  registry = value;
}
const norm = value => value.trim().toLowerCase().replace(/\s+/g, ' ');
export function locationFilterKey(location) {
  return typeof location === 'string' && location.trim() ? `location:${location.trim()}` : 'other';
}
export function resolveRoom(location) {
  if (typeof location !== 'string' || !location.trim()) return null;
  const matches = registry.filter(room => room.locations.some(value => norm(value) === norm(location)));
  return matches.length === 1 ? matches[0].modelKey : null;
}
export function roomCompatibility(modelKey, location) {
  const room = resolveRoom(location);
  return !room || !registry.some(entry => entry.modelKey === modelKey) ? 'unknown' : room === modelKey ? 'same' : 'mismatch';
}
export function roomLabel(modelKey) {
  const room = registry.find(entry => entry.modelKey === modelKey);
  return room ? room.displayName : '';
}
export function roomRecommended(modelKey, location) {
  if (typeof location !== 'string') return false;
  return Boolean(registry.find(room => room.modelKey === modelKey)?.recommendedLocations?.some(value => norm(value) === norm(location)));
}
export function effectiveRoom(activeModelKey, modelFilterKey) {
  const modelKey = activeModelKey || modelFilterKey;
  return modelKey && roomLabel(modelKey) ? modelKey : null;
}
export function roomFilterWarning(activeModelKey, modelFilterKey, configurationStatus) {
  if (configurationStatus === 'unavailable') return 'Room information is unavailable. Mapping is restricted.';
  if (configurationStatus !== 'ready') return '';
  const modelKey = activeModelKey || modelFilterKey;
  return modelKey && modelKey !== 'building' && !effectiveRoom(activeModelKey, modelFilterKey)
    ? 'The room cannot be confirmed. Mapping is restricted.' : '';
}
