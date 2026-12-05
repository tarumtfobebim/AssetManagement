export class FobeApiError extends Error {
  constructor(message, { status, cause } = {}) { super(message); this.name = 'FobeApiError'; this.status = status; this.cause = cause; }
}

const viteEnv = import.meta.env || {};
let currentIfcRevision = null;
export function setIfcInventoryRevision(revision) { currentIfcRevision = revision; }
export const MAPPING_INVALIDATION_KEY = 'fobe.mapping-invalidation';
export const IFC_REFRESH_KEY = 'fobe.ifc-refresh';
export const RUNTIME_CONFIG_TTL_MS = 30_000;

export function runtimeConfigUrl(basePath = '/') {
  const trimmed = String(basePath || '/').replace(/^\/+|\/+$/g, '');
  return `${trimmed ? `/${trimmed}/` : '/'}config/backend.json`;
}

export function normalizeApiBaseUrl(value) {
  try {
    const url = new URL(String(value || '').trim());
    if (url.protocol !== 'https:' || url.pathname.replace(/\/$/, '') !== '/api' || url.search || url.hash) return null;
    return url.toString().replace(/\/$/, '');
  } catch { return null; }
}

export function validateRuntimeConfig(config) {
  const apiBaseUrl = normalizeApiBaseUrl(config?.apiBaseUrl);
  if (!config || config.schemaVersion !== 1 || !apiBaseUrl || Number.isNaN(Date.parse(config.updatedAt || ''))) {
    throw new FobeApiError('Runtime API configuration is missing or invalid. Wait for the tunnel watcher to publish a valid HTTPS /api URL.');
  }
  return { schemaVersion: 1, apiBaseUrl, updatedAt: config.updatedAt };
}

function isPlaceholderRuntimeConfig(config) {
  try { return new URL(config.apiBaseUrl).hostname === 'example.trycloudflare.com'; } catch { return true; }
}

export function createRuntimeConfigResolver({ isDevelopment = false, fallbackBaseUrl = null, basePath = '/', fetchImpl = globalThis.fetch, now = () => Date.now(), ttlMs = RUNTIME_CONFIG_TTL_MS } = {}) {
  let cached = null;
  let expiresAt = 0;
  async function resolve({ forceRefresh = false } = {}) {
    if (isDevelopment) return '/api';
    if (!forceRefresh && cached && now() < expiresAt) return cached.apiBaseUrl;
    try {
      const response = await fetchImpl(`${runtimeConfigUrl(basePath)}?runtime=${now()}`, { cache: 'no-store', headers: { Accept: 'application/json' } });
      if (!response.ok) throw new Error(`runtime configuration returned HTTP ${response.status}`);
      cached = validateRuntimeConfig(await response.json());
      if (isPlaceholderRuntimeConfig(cached)) throw new Error('runtime configuration has not been published by the tunnel watcher');
      expiresAt = now() + ttlMs;
      return cached.apiBaseUrl;
    } catch (cause) {
      const fallback = normalizeApiBaseUrl(fallbackBaseUrl);
      if (fallback) return fallback;
      throw new FobeApiError('Unable to load the current public API configuration. The Cloudflare tunnel may be offline or its update may still be propagating.', { cause });
    }
  }
  return { resolve, clearCache: () => { cached = null; expiresAt = 0; } };
}

export function createApiClient({ resolver, isDevelopment = false, fallbackBaseUrl = null, fetchImpl = globalThis.fetch } = {}) {
  const configResolver = resolver || createRuntimeConfigResolver({ isDevelopment, fallbackBaseUrl, basePath: viteEnv.BASE_URL || '/', fetchImpl });
  async function request(path, { method = 'GET', body } = {}) {
    let baseUrl = await configResolver.resolve();
    let response;
    const revisionProtected = method === 'POST' && ['/mappings', '/mappings/verify', '/mappings/establish-baseline', '/mappings/remap', '/mappings/unlink'].includes(path);
    const options = { method, cache: 'no-store', headers: { Accept: 'application/json', ...(body ? { 'Content-Type': 'application/json' } : {}), ...(revisionProtected && currentIfcRevision ? { 'X-IFC-Revision': currentIfcRevision } : {}) }, ...(body ? { body: JSON.stringify(body) } : {}) };
    try { response = await fetchImpl(`${baseUrl}${path}`, options); }
    catch (cause) {
      if (!isDevelopment && method === 'GET') {
        try { baseUrl = await configResolver.resolve({ forceRefresh: true }); response = await fetchImpl(`${baseUrl}${path}`, options); }
        catch (refreshCause) { throw new FobeApiError('Unable to reach the asset API gateway after refreshing its tunnel configuration. Check Cloudflare, Node-RED, and the backend connection.', { cause: refreshCause }); }
      } else throw new FobeApiError('Unable to reach the asset API gateway. Check Node-RED and its backend connection.', { cause });
    }
    let data = null;
    if (response.status !== 204) { try { data = await response.json(); } catch (cause) { throw new FobeApiError('FOBE-API returned invalid JSON.', { status: response.status, cause }); } }
    if (!response.ok) throw new FobeApiError(`FOBE-API request failed (${response.status})${typeof data?.detail === 'string' ? `: ${data.detail}` : ''}`, { status: response.status });
    if (method !== 'GET' && (path === '/mappings' || path.startsWith('/mappings/'))) {
      try { globalThis.localStorage?.setItem(MAPPING_INVALIDATION_KEY, `${Date.now()}-${Math.random()}`); } catch { /* Storage may be disabled. */ }
    }
    return data;
  }
  return {
    request,
    getAssets: () => request('/assets?active_only=true&limit=500'),
    getRooms: () => request('/rooms'),
    getIfcActiveRevision: () => request('/ifc/revisions/active'),
    getIfcRevisionModel: (revision, modelKey) => request(`/ifc/revisions/${encodeURIComponent(revision)}/models/${encodeURIComponent(modelKey)}`),
    getIfcSyncStatus: () => request('/ifc/sync-status'),
    getFragmentMetadata: (revision, modelKey) => request(`/ifc/revisions/${encodeURIComponent(revision)}/models/${encodeURIComponent(modelKey)}/fragment/metadata`),
    getFragmentBinary: async (revision, modelKey, version) => {
      const path = `/ifc/revisions/${encodeURIComponent(revision)}/models/${encodeURIComponent(modelKey)}/fragment?${new URLSearchParams({ version })}`;
      let base = await configResolver.resolve(), response;
      try { response = await fetchImpl(`${base}${path}`, { headers: { Accept: 'application/octet-stream' } }); }
      catch (cause) {
        if (isDevelopment) throw new FobeApiError('Unable to retrieve the model fragment.', { cause });
        try { base = await configResolver.resolve({ forceRefresh: true }); response = await fetchImpl(`${base}${path}`, { headers: { Accept: 'application/octet-stream' } }); }
        catch (retryCause) { throw new FobeApiError('Unable to retrieve the model fragment.', { cause: retryCause }); }
      }
      if (!response.ok) throw new FobeApiError(`Model fragment unavailable (${response.status}).`, { status: response.status });
      return new Uint8Array(await response.arrayBuffer());
    },
    getCollections: () => request('/collections?active_only=true&limit=500'),
    getAsset: id => request(`/assets/${encodeURIComponent(id)}`),
    getMappings: () => request('/mappings'),
    getHealth: () => request('/health'),
    refreshCapability: () => request('/sync/refresh-capability'),
    startRefresh: () => request('/sync/refresh', { method: 'POST' }),
    getRefreshStatus: id => request(`/sync/refresh/${encodeURIComponent(id)}`),
    verificationCapability: async () => {
      try { return await request('/mappings/verification-capability'); }
      catch (error) {
        // Older Node-RED flows may forward refresh and review routes but not
        // the newer verification-capability route. A positive refresh capability
        // already requires the same server-side mapping-write flag. Actual
        // review and verification requests remain gated by the API itself.
        if (error.status !== 404) throw error;
        const refresh = await request('/sync/refresh-capability');
        return { can_read: refresh?.available === true, can_verify: refresh?.available === true };
      }
    },
    getPendingVerification: () => request('/mappings/pending-verification'),
    getMappingManagement: ({ modelKey, globalId }) => request(`/mappings/management?${new URLSearchParams({ model_key: modelKey, ifc_global_id: globalId })}`),
    establishBaseline: mapping => request('/mappings/establish-baseline', { method: 'POST', body: mapping }),
    verifyMapping: mapping => request('/mappings/verify', { method: 'POST', body: mapping }),
    resolutionCapability: () => request('/mappings/resolution-capability'),
    unlinkMapping: mapping => request('/mappings/unlink', { method: 'POST', body: mapping }),
    remapMapping: mapping => request('/mappings/remap', { method: 'POST', body: mapping }),
    getMappingStatus: ({ modelKey, globalId }) => request(`/mappings/status?${new URLSearchParams({ model_key: modelKey, ifc_global_id: globalId })}`),
    downloadMappedAssetsCsv: async (report = null, format = 'csv', includeMetadata = false) => {
      let baseUrl = await configResolver.resolve(); let response;
      const path = `/mapped-assets.csv${report ? `?${new URLSearchParams(format === 'csv' ? { report } : { report, format })}` : ''}`;
      const accept = format === 'xlsx' ? 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet' : 'text/csv';
      try { response = await fetchImpl(`${baseUrl}${path}`, { cache: 'no-store', headers: { Accept: accept } }); }
      catch (cause) {
        if (!isDevelopment) {
          try { baseUrl = await configResolver.resolve({ forceRefresh: true }); response = await fetchImpl(`${baseUrl}${path}`, { cache: 'no-store', headers: { Accept: accept } }); }
          catch (refreshCause) { throw new FobeApiError('Unable to reach the mapping CSV endpoint after refreshing its tunnel configuration. Check Cloudflare, Node-RED, and the backend connection.', { cause: refreshCause }); }
        } else throw new FobeApiError('Unable to reach the asset API gateway. Check Node-RED and its backend connection.', { cause });
      }
      if (!response.ok) { let detail = ''; try { detail = (await response.json())?.detail || ''; } catch { /* The gateway may return non-JSON. */ } throw new FobeApiError(`FOBE-API request failed (${response.status})${typeof detail === 'string' && detail ? `: ${detail}` : ''}`, { status: response.status }); }
      const blob = await response.blob();
      if (!includeMetadata) return blob;
      const disposition = response.headers.get('content-disposition') || '';
      const filename = /filename="?([^";]+)"?/i.exec(disposition)?.[1]?.replace(/[\\/]/g, '') || '';
      return { blob, filename };
    },
    createMapping: mapping => request('/mappings', { method: 'POST', body: mapping }),
    updateDisplayName: mapping => request('/mappings/display-name', { method: 'POST', body: mapping }),
  };
}

const isDevelopment = Boolean(viteEnv.DEV);
// A build-time URL is strictly a development override. Production must use the
// current public runtime config rather than silently falling back to a stale tunnel.
const publicResolver = createRuntimeConfigResolver({ isDevelopment, basePath: viteEnv.BASE_URL || '/' });
const client = createApiClient({ isDevelopment, resolver: publicResolver });
export const getAssets = client.getAssets;
export const getRooms = client.getRooms;
export const getIfcActiveRevision = client.getIfcActiveRevision;
export const getIfcRevisionModel = client.getIfcRevisionModel;
export const getIfcSyncStatus = client.getIfcSyncStatus;
export const getFragmentMetadata = client.getFragmentMetadata;
export const getFragmentBinary = client.getFragmentBinary;
export const getCollections = client.getCollections;
export const getAsset = client.getAsset;
export const getMappings = client.getMappings;
export const getHealth = client.getHealth;
export const refreshCapability = client.refreshCapability;
export const startRefresh = client.startRefresh;
export const getRefreshStatus = client.getRefreshStatus;
export const verificationCapability = client.verificationCapability;
export const getPendingVerification = client.getPendingVerification;
export const getMappingManagement = client.getMappingManagement;
export const establishBaseline = client.establishBaseline;
export const verifyMapping = client.verifyMapping;
export const resolutionCapability = client.resolutionCapability;
export const unlinkMapping = client.unlinkMapping;
export const remapMapping = client.remapMapping;
export const getMappingStatus = client.getMappingStatus;
export const downloadMappedAssetsCsv = client.downloadMappedAssetsCsv;
export const createMapping = client.createMapping;
export const updateDisplayName = client.updateDisplayName;
