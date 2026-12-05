"""Build an isolated IFC index bundle changing identity fields only."""
import argparse
import copy
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'FOBE-API'))
from ifc_index_store import local_index_bundle  # noqa: E402
from model_identity_plan import plan_identity_migration  # noqa: E402


def read_indexes(directory):
    manifest = json.loads((directory / 'manifest.json').read_text(encoding='utf-8-sig'))
    indexes = {}
    for model in manifest['models']:
        index = json.loads((directory / model['file']).read_text(encoding='utf-8-sig'))
        source = index['sourceFile']
        if source in indexes:
            raise ValueError('Duplicate source filename')
        indexes[source] = index
    return manifest, indexes


def generate(published, discovered, source_dir, output):
    published, discovered, source_dir, output = map(lambda p: Path(p).resolve(), (published, discovered, source_dir, output))
    protected = [ROOT / 'public' / 'ifc-index', ROOT / 'ifc-index', published, discovered, source_dir]
    if any(output == p.resolve() or p.resolve() in output.parents or output in p.resolve().parents for p in protected):
        raise ValueError('Output overlaps a protected input or published bundle')
    if output.exists() and any(output.iterdir()):
        raise ValueError('Output directory must be empty')
    local_index_bundle(published)
    previous_manifest, previous = read_indexes(published)
    discovered_manifest, candidate = read_indexes(discovered)
    keys = {row['key'] for row in discovered_manifest['models']}
    local_index_bundle(discovered, expected_models=keys)
    plan = plan_identity_migration(previous, candidate)
    for source in previous:
        path = (source_dir / source).resolve()
        if path.parent != source_dir or not path.is_file():
            raise ValueError('Invalid source filename or missing IFC source')
        if hashlib.sha256(path.read_bytes()).hexdigest() != previous[source]['sourceSha256']:
            raise ValueError(f'IFC source hash mismatch: {source}')
        if candidate[source]['modelKey'] != path.stem:
            raise ValueError(f'Candidate model key does not match IFC filename: {source}')
    old_metadata = {row['key']: row for row in previous_manifest['models']}
    output.mkdir(parents=True, exist_ok=True)
    manifest = copy.deepcopy(previous_manifest)
    manifest['generatedAt'] = datetime.now(timezone.utc).isoformat()
    manifest['models'] = []
    for source in sorted(previous):
        index = copy.deepcopy(previous[source])
        old_key, new_key = index['modelKey'], candidate[source]['modelKey']
        index['modelKey'] = new_key
        for element in index['elements']:
            identity = element['identity']
            identity['modelKey'] = new_key
            identity['stableKey'] = f"{new_key}:{identity['globalId']}"
        filename = f'{new_key}.index.json'
        raw = json.dumps(index, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
        (output / filename).write_bytes(raw)
        row = copy.deepcopy(old_metadata[old_key])
        row.update(key=new_key, file=filename, indexSha256=hashlib.sha256(raw).hexdigest())
        manifest['models'].append(row)
    (output / 'manifest.json').write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding='utf-8')
    local_index_bundle(output, expected_models=keys)
    _, result = read_indexes(output)
    result_plan = plan_identity_migration(previous, result)
    if any(row['changed_elements'] for row in result_plan):
        raise ValueError('Identity-only bundle unexpectedly changed indexed properties')
    return result_plan


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('published', 'discovered', 'source-dir', 'output'):
        parser.add_argument(f'--{name}', required=True)
    args = parser.parse_args()
    print(json.dumps(generate(args.published, args.discovered, args.source_dir, args.output), indent=2))


if __name__ == '__main__':
    main()
