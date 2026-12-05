import { getIfcActiveRevision, getIfcRevisionModel, setIfcInventoryRevision } from './api.js';

export const INDEX_SCHEMA_VERSION = '1.0';

// These IFC entities describe definitions, model hierarchy, or reference data.
// They are kept in the index for inspection and legacy mappings, but cannot be
// selected as new itemit mapping targets.
const EXCLUDED_IFC_ENTITY_TYPES = new Set([
  'IFCPROJECT',
  'IFCSITE',
  'IFCBUILDING',
  'IFCBUILDINGSTOREY',
  'IFCSPACE',
  'IFCGROUP',
  'IFCGRID',
  'IFCMATERIAL',
  'IFCSURFACESTYLE',
  'IFCOPENINGELEMENT',
  'IFCDISTRIBUTIONPORT',
]);

export function normaliseIfcType(ifcType) {
  return String(ifcType || '').trim().toUpperCase();
}

export function isExcludedIfcEntity(ifcType) {
  const type = normaliseIfcType(ifcType);
  return Boolean(type) && (type.endsWith('TYPE') || EXCLUDED_IFC_ENTITY_TYPES.has(type));
}

// Legacy confirmed mappings remain visible for inspection and unmapping, even
// when the IFC entity is no longer allowed as a new mapping target.
export function shouldDisplayIfcInMappingList(element, { hasConfirmedMapping = false } = {}) {
  return hasConfirmedMapping || !isExcludedIfcEntity(element?.ifcType);
}

// IFC type definitions (for example IFCFURNITURETYPE) describe a family, not
// a placed instance. They do not have element geometry to select or focus.
export function isNonGeometricIfcDefinition(element) {
  return normaliseIfcType(element?.ifcType).endsWith('TYPE');
}

function validElement(element, modelKey) {
  return element && element.identity?.modelKey === modelKey && typeof element.identity.globalId === 'string' && element.identity.globalId.length > 0;
}

let sqliteInventoryCache = null;
let sqliteLoadSequence = 0;
export async function loadSqliteIfcIndexes({ revision, getActive = getIfcActiveRevision, getModel = getIfcRevisionModel, previous = null, retryExpired = true } = {}) {
  const active = await getActive();
  if (!/^[a-f0-9]{64}$/.test(active?.revision || '') || !Array.isArray(active.models) || !active.models.length) throw new Error('IFC inventory metadata is invalid.');
  if (revision && revision !== active.revision) throw new Error('The IFC revision changed during refresh. Refresh again to load the current inventory.');
  const keys = new Set();
  for (const model of active.models) {
    if (typeof model.modelKey !== 'string' || !model.modelKey || keys.has(model.modelKey) || !Number.isInteger(model.elementCount) || model.elementCount < 0 || !/^[a-f0-9]{64}$/.test(model.sourceSha256 || '') || typeof model.sourceFile !== 'string' || !/^[^/\\]+\.ifc$/i.test(model.sourceFile)) throw new Error('IFC inventory metadata is invalid.');
    keys.add(model.modelKey);
  }
  if (previous?.revision === active.revision && active.models.length === previous.indexes.size && active.models.every(model => {
    const index = previous.indexes.get(model.modelKey);
    return index && index.sourceFile === model.sourceFile && index.sourceSha256 === model.sourceSha256 && index.elements.length === model.elementCount;
  })) return previous;
  let indexes;
  try { indexes = await Promise.all(active.models.map(async model => {
    const index = await getModel(active.revision, model.modelKey);
    if (index.schemaVersion !== INDEX_SCHEMA_VERSION || index.modelKey !== model.modelKey || index.sourceFile !== model.sourceFile || index.sourceSha256 !== model.sourceSha256 || !Array.isArray(index.elements) || index.elements.length !== model.elementCount || !index.elements.every(element => validElement(element, model.modelKey)) || new Set(index.elements.map(element => element.identity.globalId)).size !== index.elements.length) throw new Error(`IFC inventory for ${model.modelKey} is invalid.`);
    return index;
  })); } catch (error) {
    if (!revision && retryExpired && error?.status === 404) return loadSqliteIfcIndexes({ getActive, getModel, previous, retryExpired: false });
    throw error;
  }
  return { revision: active.revision, manifest: { schemaVersion: INDEX_SCHEMA_VERSION, generatedAt: active.lastSuccessfulSync, models: active.models.map(model => ({ key: model.modelKey, name: model.modelKey })) }, indexes: new Map(indexes.map(index => [index.modelKey, index])) };
}

export async function loadIfcIndexes(_url, { revision } = {}) {
  const sequence = ++sqliteLoadSequence;
  const result = await loadSqliteIfcIndexes({ revision, previous: sqliteInventoryCache });
  if (sequence !== sqliteLoadSequence) throw new Error('IFC inventory was superseded by a newer request.');
  sqliteInventoryCache = result; setIfcInventoryRevision(result.revision);
  return result;
}

export function resolveMappingIdentity(element, indexes) {
  if (element.identity.modelKey !== 'building') return element;
  const matches = [...indexes.values()]
    .filter(index => index.modelKey !== 'building')
    .flatMap(index => index.elements.filter(candidate => candidate.identity.globalId === element.identity.globalId));
  return matches.length === 1 ? { ...matches[0], overviewSource: element.identity } : null;
}
