/* Generate trusted, read-only mapping indexes from IFC STEP source files.
 * This deliberately never emits Fragments local IDs and never writes mappings. */
import { createHash } from 'node:crypto';
import { mkdir, readFile, readdir, writeFile } from 'node:fs/promises';
import { basename, dirname, extname, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { IFC2X3, IFC4, IFC4X3 } from 'web-ifc';
import { execFileSync } from 'node:child_process';
import { existsSync } from 'node:fs';

const schemaVersion = '1.0';
const outputDirectory = resolve(process.env.IFC_INDEX_OUTPUT_DIR || resolve(process.cwd(), 'public', 'ifc-index'));
const defaultSource = process.env.IFC_SOURCE_DIR || resolve(dirname(fileURLToPath(import.meta.url)), '..', 'ifc-source');
const defaultModels = [
  ['building', 'Building Overview', 'building.ifc'], ['foyer', 'Foyer', 'foyer.ifc'],
  ['black', 'Black Room', 'black-room.ifc'], ['white', 'White Room', 'white-room.ifc'],
  ['research', 'Research Room', 'research-room.ifc']
];

// Discovery is opt-in while existing persisted mappings still use legacy keys.
// The filename is the identity; normalization is used only to reject collisions.
export async function discoverIfcModels(directory) {
  const entries = await readdir(directory, { withFileTypes: true });
  const files = entries.filter(entry => entry.isFile() && extname(entry.name).toLowerCase() === '.ifc');
  const seen = new Set();
  const models = files.map(({ name }) => {
    const key = name.slice(0, -extname(name).length);
    if (!key || key === '.' || key === '..' || /[<>:"/\\|?*\x00-\x1f]/u.test(key) || /[. ]$/u.test(key)) throw new Error(`Unsafe IFC filename: ${name}`);
    const collisionKey = key.normalize('NFKC').toLocaleLowerCase('en-US');
    if (seen.has(collisionKey)) throw new Error(`Conflicting IFC model filename: ${name}`);
    seen.add(collisionKey);
    return [key, key, name];
  });
  if (!models.length) throw new Error('No IFC source files found');
  return models.sort((a, b) => a[0].localeCompare(b[0], 'en'));
}

function splitArgs(text) {
  const values = []; let start = 0; let depth = 0; let quoted = false;
  for (let index = 0; index < text.length; index += 1) {
    const char = text[index];
    if (char === "'") { if (quoted && text[index + 1] === "'") { index += 1; continue; } quoted = !quoted; }
    else if (!quoted && char === '(') depth += 1;
    else if (!quoted && char === ')') depth -= 1;
    else if (!quoted && depth === 0 && char === ',') { values.push(text.slice(start, index)); start = index + 1; }
  }
  values.push(text.slice(start)); return values;
}
function stepString(value) { const match = /^'([\s\S]*)'$/.exec(String(value ?? '').trim()); return match ? match[1].replace(/''/g, "'") : null; }
function classify(ifcType, name, description, objectType) {
  const source = [name, description, objectType].filter(Boolean).join(' ');
  if (/^IFC(BEAM|BUILDING|BUILDINGSTOREY|COLUMN|COVERING|CURTAINWALL|DOOR|FOOTING|GRID|MEMBER|OPENINGELEMENT|PLATE|RAILING|RAMP|ROOF|SITE|SLAB|STAIR|WALL|WALLSTANDARDCASE|WINDOW)$/i.test(ifcType) || /\b(partition|wall|floor|ceiling|slab|beam|column|curtain\s*wall|room\s*boundary|opening)\b/i.test(source)) return { classification: 'BUILDING_COMPONENT', reason: 'ifc-type-or-name' };
  if (/^IFC(AIRTERMINAL|AUDIOVISUALAPPLIANCE|BOILER|CHILLER|CONTROLLER|DISTRIBUTIONBOARD|ELECTRICAPPLIANCE|ELECTRICMOTOR|FAN|FILTER|FLOWMETER|PUMP|SENSOR|SWITCHINGDEVICE|TRANSFORMER|UNITARYEQUIPMENT|VALVE|LIGHTFIXTURE|FURNISHINGELEMENT)$/i.test(ifcType) || /\b(computer|monitor|table|chair|desk|cabinet|storage|projector|display|screen|printer|scanner|server|switch|router|pump|fan|sensor|controller|boiler|chiller|transformer|valve|panel|equipment|device|appliance|unit)\b/i.test(source)) return { classification: 'LIKELY_ASSET', reason: 'ifc-type-or-name' };
  return { classification: 'NEEDS_REVIEW', reason: 'insufficient-asset-evidence' };
}
export function indexIfc(source, modelKey, attributes) {
  const schemaName = /FILE_SCHEMA\s*\(\s*\(\s*'([^']+)'/i.exec(source)?.[1]?.toUpperCase();
  const schema = schemaName === 'IFC2X3' ? IFC2X3 : schemaName === 'IFC4' ? IFC4 : schemaName?.startsWith('IFC4X3') ? IFC4X3 : null;
  if (!schema) throw new Error(`Unsupported or missing IFC schema: ${schemaName || 'unknown'}`);
  const rootTypes = new Set(Object.entries(schema).filter(([, type]) => typeof type === 'function' && type.prototype && schema.IfcRoot.prototype.isPrototypeOf(type.prototype)).map(([name]) => name.toUpperCase()));
  const elements = []; const expression = /#\d+\s*=\s*(IFC[A-Z0-9_]+)\s*\(([\s\S]*?)\);/g;
  const seen = new Set();
  for (const match of source.matchAll(expression)) {
    const ifcType = match[1];
    if (!rootTypes.has(ifcType)) continue;
    if (ifcType.startsWith('IFCREL') || ifcType.startsWith('IFCPROPERTY') || /^(IFCMATERIAL|IFCPROFILE|IFCSTYLE|IFCSHAPE|IFCGEOMETRIC|IFCCOLOUR|IFCCARTESIAN|IFCDIRECTION|IFCAXIS|IFCLOCALPLACEMENT|IFCMAPCONVERSION|IFCUNIT|IFCMEASURE|IFCOWNERHISTORY|IFCPERSON|IFCORGANIZATION|IFCAPPLICATION|IFCADDRESS|IFCCOST|IFCSCHEDULE|IFCTIME|IFCWORK|IFCPROJECT|IFCLIBRARY|IFCDOCUMENT|IFCCLASSIFICATION)/.test(ifcType)) continue;
    const args = splitArgs(match[2]); const globalId = stepString(args[0]);
    // IFC GlobalIds are 22 characters; never substitute a STEP/Fragments local ID.
    if (!globalId || !/^[0-3][0-9A-Za-z_$]{21}$/.test(globalId)) throw new Error(`Invalid IFC GlobalId in ${modelKey}: ${ifcType}`);
    if (seen.has(globalId)) throw new Error(`Duplicate IFC GlobalId in ${modelKey}: ${globalId}`);
    seen.add(globalId);
    const extracted = attributes?.[globalId];
    if (!extracted || extracted.ifcType !== ifcType) throw new Error(`IFC attribute extraction missing or inconsistent in ${modelKey}: ${globalId}`);
    const { name, description, objectType, tag, ...additional } = extracted;
    delete additional.ifcType;
    elements.push({ identity: { modelKey, globalId, stableKey: `${modelKey}:${globalId}` }, name, ifcType, description, objectType, tag, room: null, roomSource: 'NOT_INDEXED', identifyingProperties: {}, candidate: classify(ifcType, name, description, objectType), ...additional });
  }
  return elements.sort((left, right) => (left.name || '').localeCompare(right.name || '') || left.identity.globalId.localeCompare(right.identity.globalId));
}
async function main() {
  const discover = process.env.IFC_DISCOVER_MODELS === '1';
  if (discover && !process.env.IFC_INDEX_OUTPUT_DIR) throw new Error('Discovered models require an explicitly configured isolated IFC_INDEX_OUTPUT_DIR');
  const pathIdentity = path => process.platform === 'win32' ? resolve(path).toLowerCase() : resolve(path);
  if (discover && [resolve(process.cwd(), 'public', 'ifc-index'), resolve(process.cwd(), 'ifc-index')].map(pathIdentity).includes(pathIdentity(outputDirectory))) throw new Error('Discovered models cannot overwrite published index bundles');
  const models = discover ? await discoverIfcModels(defaultSource) : defaultModels;
  await mkdir(outputDirectory, { recursive: true }); const manifestModels = [];
  for (const [key, name, sourceFile] of models) {
    const sourcePath = resolve(defaultSource, sourceFile); const source = await readFile(sourcePath, 'utf8');
    const localPython = resolve(dirname(fileURLToPath(import.meta.url)), '..', '.venv', process.platform === 'win32' ? 'Scripts/python.exe' : 'bin/python');
    const python = process.env.IFC_PROPERTY_PYTHON || (existsSync(localPython) ? localPython : 'python');
    const properties = JSON.parse(execFileSync(python, [resolve(dirname(fileURLToPath(import.meta.url)), 'extract-ifc-display-properties.py'), sourcePath], { encoding: 'utf8', maxBuffer: 32 * 1024 * 1024 }));
    const elements = indexIfc(source, key, properties);
    if (!elements.length) throw new Error(`${sourcePath} produced no stable IFC GlobalIds; it was not accepted.`);
    const file = `${key}.index.json`; const index = { schemaVersion, generatedAt: new Date().toISOString(), generator: 'fobe-ifc-step-indexer-v1', modelKey: key, sourceFile: basename(sourcePath), sourceSha256: createHash('sha256').update(source).digest('hex'), elementCount: elements.length, stableIdentityCount: elements.length, elements };
    const indexJson = JSON.stringify(index); await writeFile(resolve(outputDirectory, file), indexJson, 'utf8'); manifestModels.push({ key, name, file, sourceSha256: index.sourceSha256, indexSha256: createHash('sha256').update(indexJson).digest('hex'), elementCount: elements.length });
    console.log(`${key}: ${elements.length} stable IFC identities`);
  }
  const manifest = { schemaVersion, generatedAt: new Date().toISOString(), generator: 'fobe-ifc-step-indexer-v1', models: manifestModels };
  await writeFile(resolve(outputDirectory, 'manifest.json'), JSON.stringify(manifest, null, 2), 'utf8'); console.log(`Wrote ${resolve(outputDirectory, 'manifest.json')}`);
}
// Retained temporarily for legacy unit tests; publishing uses the Python generator.
if (process.argv[1] && resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  console.error('This legacy generator is retired. Use npm run generate:ifc-index.');
  process.exitCode = 1;
}
