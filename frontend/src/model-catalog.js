// Source filenames connect index identities to their renderable fragments.
export function catalogFromIndexes(manifest, indexes) {
  return manifest.models.map(model => {
    const source = indexes.get(model.key)?.sourceFile;
    if (typeof source !== 'string' || !/^[^/\\]+\.ifc$/i.test(source) || source === '.' || source === '..') throw new Error('Invalid IFC source filename');
    const sourceSha256 = indexes.get(model.key)?.sourceSha256;
    return { key: model.key, name: model.name || model.key, frag: source.replace(/\.ifc$/i, '.frag'), ...(sourceSha256 ? { sourceSha256 } : {}) };
  });
}
