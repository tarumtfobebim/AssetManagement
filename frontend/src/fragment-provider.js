import { getFragmentMetadata, getFragmentBinary } from './api.js';

const hash = value => typeof value === 'string' && /^[a-f0-9]{64}$/.test(value);
export const currentFragmentRequest = (ticket, currentTicket, revision, currentRevision) => ticket === currentTicket && revision === currentRevision;

export async function fragmentAssociation(revision, model, { metadata = getFragmentMetadata } = {}) {
  if (!hash(revision)) throw new Error('IFC revision unavailable.');
  const result = await metadata(revision, model.key);
  const reject = message => { const error = new Error(message); error.metadata = result; throw error; };
  if (result?.revision !== revision || result.modelKey !== model.key || result.ifcSourceSha256 !== model.sourceSha256) reject('Fragment association does not match the IFC inventory.');
  if (!result.available || result.associationStatus === 'UNAVAILABLE') reject(result.previous ? 'Current fragment unavailable; a previous stale snapshot exists.' : 'Current fragment unavailable.');
  if (!hash(result.version) || (result.attemptStatus && result.attemptStatus !== 'SUCCESS')) reject('Fragment synchronization is incomplete.');
  if (result.associationStatus === 'IFC_CHANGED_FRAGMENT_UNCHANGED') reject('IFC changed but its fragment did not; geometry may be stale.');
  if (result.associationStatus !== 'UNVERIFIED' || !hash(result.fragmentSha256)) reject('Fragment association is invalid.');
  return result;
}

export async function fragmentBytes(revision, model, association, { binary = getFragmentBinary } = {}) {
  const data = await binary(revision, model.key, association.version);
  if (!(data instanceof Uint8Array) || !data.length || data.length !== association.size) throw new Error('Model fragment is incomplete.');
  if (!globalThis.crypto?.subtle) throw new Error('Fragment integrity verification is unavailable.');
  const digest = [...new Uint8Array(await globalThis.crypto.subtle.digest('SHA-256', data))].map(byte => byte.toString(16).padStart(2, '0')).join('');
  if (digest !== association.fragmentSha256) throw new Error('Model fragment integrity check failed.');
  return data;
}
