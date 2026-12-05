import hashlib
import importlib.util
import json
from pathlib import Path
import pytest

spec = importlib.util.spec_from_file_location('identity_bundle', Path(__file__).resolve().parents[2] / 'scripts' / 'build_identity_only_bundle.py')
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


def fixture_bundle(directory, source, keys):
    directory.mkdir()
    models = []
    for old_key, new_key in keys:
        source_name = new_key + '.ifc'
        source_path = source / source_name
        if not source_path.exists(): source_path.write_bytes(source_name.encode())
        digest = hashlib.sha256(source_path.read_bytes()).hexdigest()
        index = {'schemaVersion': '1.0', 'sourceFile': source_name, 'modelKey': old_key, 'sourceSha256': digest,
                 'elementCount': 1, 'elements': [{'identity': {'modelKey': old_key, 'globalId': '0abcdefghijklmnopqrstu', 'stableKey': old_key + ':0abcdefghijklmnopqrstu'}, 'tag': 'original', 'candidate': {'classification': 'LIKELY_ASSET'}}]}
        raw = json.dumps(index).encode()
        filename = old_key + '.index.json'
        (directory / filename).write_bytes(raw)
        models.append({'key': old_key, 'name': old_key, 'file': filename, 'sourceSha256': digest, 'indexSha256': hashlib.sha256(raw).hexdigest(), 'elementCount': 1})
    (directory / 'manifest.json').write_text(json.dumps({'schemaVersion': '1.0', 'generatedAt': '2026-01-01', 'models': models}), encoding='utf8')


def test_identity_only_bundle_preserves_properties_and_rejects_reuse(tmp_path):
    source = tmp_path / 'source'; source.mkdir()
    pairs = [('building', 'building'), ('black', 'black-room'), ('white', 'white-room'), ('foyer', 'foyer'), ('research', 'research-room')]
    old, new, output = tmp_path / 'old', tmp_path / 'new', tmp_path / 'output'
    fixture_bundle(old, source, pairs)
    fixture_bundle(new, source, [(b, b) for _, b in pairs])
    result = module.generate(old, new, source, output)
    assert all(row['changed_elements'] == 0 for row in result)
    assert json.loads((output / 'black-room.index.json').read_text(encoding='utf8'))['elements'][0]['tag'] == 'original'
    with pytest.raises(ValueError, match='empty'):
        module.generate(old, new, source, output)


def test_rejects_changed_original_source(tmp_path):
    source = tmp_path / 'source'; source.mkdir()
    pairs = [(x, x) for x in ('building', 'black', 'white', 'foyer', 'research')]
    old, new = tmp_path / 'old', tmp_path / 'new'
    fixture_bundle(old, source, pairs); fixture_bundle(new, source, pairs)
    (source / 'black.ifc').write_bytes(b'changed')
    with pytest.raises(ValueError, match='hash mismatch'):
        module.generate(old, new, source, tmp_path / 'output')
