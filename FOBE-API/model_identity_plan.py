"""Read-only migration planning for IFC filename-derived identities.

This module does not write mappings or modify index bundles. A property change
is reported independently from an identity change; callers must not assume the
candidate bundle is safe to publish merely because GlobalIds match.
"""
from collections import Counter


def plan_identity_migration(previous, candidate):
    """Compare validated index objects keyed by source filename.

    Both arguments must contain complete, already integrity-validated indexes.
    Their source hashes and complete element identity sets must match.
    """
    if not previous or set(previous) != set(candidate):
        raise ValueError('Source filename sets differ or are empty')
    old_keys, new_keys, result = set(), set(), []
    for source in sorted(previous):
        before, after = previous[source], candidate[source]
        old_key, new_key = before.get('modelKey'), after.get('modelKey')
        if not isinstance(old_key, str) or not old_key or not isinstance(new_key, str) or not new_key:
            raise ValueError(f'Missing model identity for {source}')
        if before.get('sourceFile') != source or after.get('sourceFile') != source:
            raise ValueError(f'Source filename provenance mismatch: {source}')
        if not before.get('sourceSha256') or before.get('sourceSha256') != after.get('sourceSha256'):
            raise ValueError(f'Source hash mismatch: {source}')
        if old_key in old_keys or new_key in new_keys:
            raise ValueError('Conflicting model identities')
        old_keys.add(old_key)
        new_keys.add(new_key)

        def elements(index, key):
            result = {}
            for row in index.get('elements', []):
                identity = row.get('identity', {})
                global_id = identity.get('globalId')
                if identity.get('modelKey') != key or not global_id or global_id in result:
                    raise ValueError(f'Invalid or duplicate identity in {source}')
                result[global_id] = row
            return result

        old_elements, new_elements = elements(before, old_key), elements(after, new_key)
        if not old_elements or old_elements.keys() != new_elements.keys():
            raise ValueError(f'IFC identity set changed: {source}')
        changes = Counter()
        changed = 0
        for global_id, old in old_elements.items():
            new = new_elements[global_id]
            differences = [field for field in old.keys() | new.keys()
                           if field != 'identity' and old.get(field) != new.get(field)]
            if differences:
                changed += 1
                changes.update(differences)
        result.append({'source_file': source, 'old_model_key': old_key, 'new_model_key': new_key,
                       'element_count': len(old_elements), 'changed_elements': changed,
                       'changed_fields': dict(sorted(changes.items()))})
    return result
