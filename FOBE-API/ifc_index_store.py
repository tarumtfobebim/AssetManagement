"""Validated, read-only access to generated IFC element indexes."""

from __future__ import annotations

import json
import hashlib
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


INDEX_SCHEMA_VERSION = "1.0"
_INDEX_FILE = re.compile(r'^[^<>:"/\\|?*\x00-\x1f]+\.index\.json$')


class IfcIndexError(RuntimeError):
    """Raised when the generated IFC index bundle is unavailable or invalid."""


def local_index_bundle(directory: str | Path, *, expected_models=None, require_filename_identity=False) -> dict[str, Any]:
    """Read an integrity-checked local published bundle without writing to it."""
    root = Path(directory).resolve()
    marker = root.parent / f'.{root.name}.publishing'
    if marker.exists(): raise IfcIndexError('IFC index publication is in progress')
    def fetch(name, limit):
        try:
            path = (root / name).resolve()
            if path.parent != root:
                raise IfcIndexError('IFC index path escapes the configured directory')
            with path.open('rb') as source:
                data = source.read(limit + 1)
            if len(data) > limit:
                raise IfcIndexError('Local IFC index exceeds size limit')
            return data
        except IfcIndexError:
            raise
        except OSError as error:
            raise IfcIndexError(f'Local IFC index unavailable: {name}') from error
    required = {'building', 'black', 'white', 'foyer', 'research'} if expected_models is None else set(expected_models)
    if not required:
        raise IfcIndexError('Expected IFC model identities must not be empty')
    result = _validated_index_bundle(fetch, required_models=required, require_filename_identity=require_filename_identity)
    if marker.exists(): raise IfcIndexError('IFC index publication interrupted retrieval')
    return result


def _validated_index_bundle(fetch, required_models=None, require_filename_identity=False) -> dict[str, Any]:
    """Validate both local and HTTPS bundles using identical integrity checks."""
    def parse(raw):
        try:
            result = json.loads(raw)
            if not isinstance(result, dict): raise ValueError('not an object')
            return result
        except (ValueError, UnicodeDecodeError) as error:
            raise IfcIndexError('Invalid published IFC index JSON') from error
    manifest_bytes = fetch('manifest.json', 1024 * 1024)
    manifest = parse(manifest_bytes)
    if manifest.get('schemaVersion') != INDEX_SCHEMA_VERSION or not isinstance(manifest.get('models'), list) or not manifest.get('generatedAt'):
        raise IfcIndexError('Invalid published IFC manifest')
    records, seen = {}, set()
    for model in manifest['models']:
        if not isinstance(model, dict): raise IfcIndexError('Invalid published IFC model')
        key, filename, digest = model.get('key'), model.get('file'), model.get('indexSha256')
        if not isinstance(key, str) or not key or key in records or not isinstance(filename, str) or not _INDEX_FILE.fullmatch(filename) or not isinstance(digest, str) or not re.fullmatch(r'[a-f0-9]{64}', digest):
            raise IfcIndexError('Published IFC manifest requires unique models and index SHA-256')
        raw = fetch(filename, 50 * 1024 * 1024)
        if hashlib.sha256(raw).hexdigest() != digest: raise IfcIndexError('Published IFC index hash mismatch')
        index = parse(raw)
        if require_filename_identity:
            source = index.get('sourceFile')
            if not isinstance(source, str) or not re.fullmatch(r'[^<>:"/\\|?*\x00-\x1f]+\.ifc', source, re.IGNORECASE) or source[:-4] != key:
                raise IfcIndexError('IFC source filename provenance does not match the model identity')
        elements = index.get('elements')
        if index.get('schemaVersion') != INDEX_SCHEMA_VERSION or index.get('modelKey') != key or index.get('sourceSha256') != model.get('sourceSha256') or not re.fullmatch(r'[a-f0-9]{64}', str(model.get('sourceSha256', ''))) or not isinstance(elements, list) or len(elements) != model.get('elementCount') or index.get('elementCount') != len(elements):
            raise IfcIndexError('Published IFC index identity or revision mismatch')
        if required_models is not None and (not elements or not isinstance(model.get('elementCount'), int)):
            raise IfcIndexError('Local IFC model index is empty or incomplete')
        rows = []
        for element in elements:
            identity = element.get('identity') if isinstance(element, dict) else None
            if not isinstance(identity, dict) or identity.get('modelKey') != key or not isinstance(identity.get('globalId'), str) or not identity['globalId'] or (key, identity['globalId']) in seen:
                raise IfcIndexError('Published IFC index contains invalid or duplicate identity')
            if required_models is not None and not re.fullmatch(r'[0-3][0-9A-Za-z_$]{21}', identity['globalId']):
                raise IfcIndexError('Local IFC index contains an invalid GlobalId')
            seen.add((key, identity['globalId']))
            rows.append(normalise_ifc_element(element))
        records[key] = rows
    if not records: raise IfcIndexError('Published IFC manifest contains no models')
    if required_models is not None and set(records) != required_models:
        raise IfcIndexError('IFC manifest does not match the trusted model set')
    if fetch('manifest.json', 1024 * 1024) != manifest_bytes:
        raise IfcIndexError('IFC manifest changed during retrieval')
    return {'models': records, 'revision': hashlib.sha256(manifest_bytes).hexdigest(), 'retrieved_at': datetime.now(timezone.utc).isoformat()}



def normalise_ifc_element(element: dict[str, Any]) -> dict[str, Any]:
    identity = element["identity"]
    candidate = element.get("candidate") or {}
    return {
        "model_key": identity["modelKey"],
        "ifc_global_id": identity["globalId"],
        "ifc_stable_key": identity.get("stableKey") or f'{identity["modelKey"]}:{identity["globalId"]}',
        "ifc_name": element.get("name"),
        "ifc_type": element.get("ifcType"),
        "ifc_description": element.get("description"),
        "ifc_object_type": element.get("objectType"),
        "ifc_tag": element.get("tag"),
        "ifc_classification": candidate.get("classification"),
        "ifc_type_name": element.get("typeName"),
        "ifc_storey": element.get("storey"),
        "ifc_source_classification": element.get("ifcClassification"),
        "ifc_display_properties": element.get("properties") if isinstance(element.get("properties"), dict) else {},
    }
