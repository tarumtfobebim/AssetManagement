import hashlib
import json
import pytest
from ifc_index_store import IfcIndexError, local_index_bundle


def make_local_bundle(path):
    models = []
    for key in ['building', 'black', 'white', 'foyer', 'research']:
        source = 'a' * 64
        index = {'schemaVersion': '1.0', 'modelKey': key, 'sourceSha256': source, 'elementCount': 1, 'elements': [{'identity': {'modelKey': key, 'globalId': '0abcdefghijklmnopqrstu'}, 'name': 'Desk'}]}
        raw = json.dumps(index).encode()
        (path / f'{key}.index.json').write_bytes(raw)
        models.append({'key': key, 'file': f'{key}.index.json', 'sourceSha256': source, 'indexSha256': hashlib.sha256(raw).hexdigest(), 'elementCount': 1})
    (path / 'manifest.json').write_text(json.dumps({'schemaVersion': '1.0', 'generatedAt': '2026-01-01', 'models': models}), encoding='utf8')


def test_local_bundle_validates_hashes_and_complete_model_set(tmp_path):
    make_local_bundle(tmp_path)
    bundle = local_index_bundle(tmp_path)
    assert set(bundle['models']) == {'building', 'black', 'white', 'foyer', 'research'}
    assert bundle['models']['black'][0]['ifc_name'] == 'Desk'
    (tmp_path / 'black.index.json').write_text('{}', encoding='utf8')
    with pytest.raises(IfcIndexError): local_index_bundle(tmp_path)


def test_isolated_bundle_can_validate_explicit_discovered_model_with_spaces(tmp_path):
    key = 'New Room'
    source = 'a' * 64
    index = {'schemaVersion': '1.0', 'modelKey': key, 'sourceSha256': source, 'elementCount': 1,
             'elements': [{'identity': {'modelKey': key, 'globalId': '0abcdefghijklmnopqrstu'}}]}
    raw = json.dumps(index).encode()
    (tmp_path / f'{key}.index.json').write_bytes(raw)
    manifest = {'schemaVersion': '1.0', 'generatedAt': '2026-01-01', 'models': [
        {'key': key, 'file': f'{key}.index.json', 'sourceSha256': source,
         'indexSha256': hashlib.sha256(raw).hexdigest(), 'elementCount': 1}]}
    (tmp_path / 'manifest.json').write_text(json.dumps(manifest), encoding='utf8')
    assert set(local_index_bundle(tmp_path, expected_models={key})['models']) == {key}
    with pytest.raises(IfcIndexError):
        local_index_bundle(tmp_path, expected_models={key, 'Missing'})
    with pytest.raises(IfcIndexError):
        local_index_bundle(tmp_path)


def test_local_bundle_rejects_missing_model_and_legacy_manifest(tmp_path):
    make_local_bundle(tmp_path)
    manifest = json.loads((tmp_path / 'manifest.json').read_text())
    manifest['models'].pop()
    (tmp_path / 'manifest.json').write_text(json.dumps(manifest))
    with pytest.raises(IfcIndexError): local_index_bundle(tmp_path)
    make_local_bundle(tmp_path)
    manifest = json.loads((tmp_path / 'manifest.json').read_text())
    del manifest['models'][0]['indexSha256']
    (tmp_path / 'manifest.json').write_text(json.dumps(manifest))
    with pytest.raises(IfcIndexError): local_index_bundle(tmp_path)


def test_local_snapshot_detects_modification_and_missing_element(tmp_path):
    from mapping_change_detection import compare_sources
    make_local_bundle(tmp_path)
    current = local_index_bundle(tmp_path)['models']['black'][0]
    before = {'ifc': {**current, 'ifc_name': 'Previous desk'}, 'itemit': {'id': 'asset'}}
    result = compare_sources(before, {'ifc': current, 'itemit': {'id': 'asset'}}, {'ifc': True, 'itemit': True})
    assert result['status'] == 'PENDING_VERIFICATION'
    assert any(change['field'] == 'ifc_name' and change['latest'] == 'Desk' for change in result['changes'])
    result = compare_sources(before, {'ifc': None, 'itemit': {'id': 'asset'}}, {'ifc': True, 'itemit': True})
    assert result['status'] == 'IFC_DELETED'
    result = compare_sources(before, {'ifc': None, 'itemit': {'id': 'asset'}}, {'ifc': False, 'itemit': True})
    assert result['status'] == 'UNABLE_TO_VERIFY'


@pytest.mark.parametrize('bad_id', ['Concrete, Cast In Situ', '4abcdefghijklmnopqrstu', '0abcdefghijklmnopqrs!u'])
def test_hash_valid_local_bundle_rejects_invalid_identity(tmp_path, bad_id):
    make_local_bundle(tmp_path)
    path = tmp_path / 'black.index.json'
    index = json.loads(path.read_text())
    index['elements'][0]['identity']['globalId'] = bad_id
    raw = json.dumps(index).encode()
    path.write_bytes(raw)
    manifest_path = tmp_path / 'manifest.json'
    manifest = json.loads(manifest_path.read_text())
    next(model for model in manifest['models'] if model['key'] == 'black')['indexSha256'] = hashlib.sha256(raw).hexdigest()
    manifest_path.write_text(json.dumps(manifest))
    with pytest.raises(IfcIndexError): local_index_bundle(tmp_path)
