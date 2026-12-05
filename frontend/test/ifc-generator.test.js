import test from 'node:test';
import assert from 'node:assert/strict';
import { indexIfc, discoverIfcModels } from '../../scripts/generate-ifc-index.mjs';
import { mkdtemp, writeFile, rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';

const header = "FILE_SCHEMA(('IFC4'));";
const guid = '0abcdefghijklmnopqrstu';
const typeGuid = '1abcdefghijklmnopqrstu';
const attrs = { [guid]: { ifcType: 'IFCBUILDINGELEMENTPROXY', name: 'Desk', description: null, objectType: null, tag: '1022768' }, [typeGuid]: { ifcType: 'IFCBUILDINGELEMENTPROXYTYPE', name: 'Desk type', description: null, objectType: null, tag: null } };

test('IFC schema excludes styles and retains physical objects and legitimate type definitions', () => {
  const source = `${header}#1=IFCBUILDINGELEMENTPROXY('${guid}',$,'Desk',$,$);#2=IFCSURFACESTYLE('Concrete, Cast In Situ',.BOTH.,());#3=IFCBUILDINGELEMENTPROXYTYPE('${typeGuid}',$,'Desk type',$,$);`;
  const elements = indexIfc(source, 'black', attrs);
  assert.deepEqual(elements.map(e => [e.ifcType, e.identity.globalId]), [['IFCBUILDINGELEMENTPROXY', guid], ['IFCBUILDINGELEMENTPROXYTYPE', typeGuid]]);
  assert.equal(elements[0].tag, '1022768');
});

test('invalid compressed IDs and duplicate identities fail rather than silently disappearing', () => {
  for (const invalid of ['Concrete, Cast In Situ', '4abcdefghijklmnopqrstu', '0abcdefghijklmnopqrs!u']) {
    assert.throws(() => indexIfc(`${header}#1=IFCBUILDINGELEMENTPROXY('${invalid}',$,'Desk',$,$);`, 'black'), /Invalid IFC GlobalId/);
  }
  assert.throws(() => indexIfc(`${header}#1=IFCBUILDINGELEMENTPROXY('${guid}',$,'A',$,$);#2=IFCBUILDINGELEMENTPROXY('${guid}',$,'B',$,$);`, 'black', attrs), /Duplicate IFC GlobalId/);
});

test('missing or conflicting authoritative attributes fail closed', () => {
  const source = `${header}#1=IFCBUILDINGELEMENTPROXY('${guid}',$,'Desk',$,$);`;
  assert.throws(() => indexIfc(source, 'black', {}), /missing or inconsistent/);
  assert.throws(() => indexIfc(source, 'black', { [guid]: { ifcType: 'IFCWALL' } }), /missing or inconsistent/);
});

test('unsupported schema is not interpreted as a complete model', () => {
  assert.throws(() => indexIfc("FILE_SCHEMA(('UNKNOWN'));", 'black'), /Unsupported or missing IFC schema/);
});

test('discovery preserves filename spelling and rejects unsafe names', async () => {
  const dir = await mkdtemp(join(tmpdir(), 'fobe-discovery-'));
  try {
    await writeFile(join(dir, 'New Room.IFC'), '');
    await writeFile(join(dir, 'ignore.txt'), '');
    assert.deepEqual(await discoverIfcModels(dir), [['New Room', 'New Room', 'New Room.IFC']]);
    await writeFile(join(dir, 'Ｎｅｗ Room.ifc'), '');
    await assert.rejects(discoverIfcModels(dir), /Conflicting IFC model filename/);
  } finally { await rm(dir, { recursive: true, force: true }); }
});
