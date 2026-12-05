"""Meaningful source-property normalization shared by mapping and monitoring."""
from __future__ import annotations

IFC_PROPERTIES = ('ifc_name', 'ifc_type', 'ifc_description', 'ifc_object_type', 'ifc_tag')
ITEMIT_PROPERTIES = ('name', 'serial', 'description', 'type', 'current_location', 'collections', 'archived')
OPTIONAL_TEXT = {'ifc_description', 'ifc_object_type', 'description'}

def equivalent(field, left, right):
    if field in OPTIONAL_TEXT:
        def absent(value):
            return value is None or (isinstance(value, str) and not value.strip())
        if absent(left) and absent(right): return True
    # Python otherwise considers booleans equal to the numbers 0 and 1.
    if isinstance(left, bool) != isinstance(right, bool): return False
    return left == right

def collections_value(snapshot):
    """Compare IDs and names, excluding ordering and internal provenance."""
    memberships = snapshot.get('collection_memberships')
    if isinstance(memberships, list):
        if any(not isinstance(x, dict) or not (x.get('id') or x.get('name')) for x in memberships): return None
        entries = {(str(x.get('id') or ''), str(x.get('name') or '')) for x in memberships if isinstance(x, dict) and (x.get('id') or x.get('name'))}
        return [list(entry) for entry in sorted(entries)]
    names = snapshot.get('collections')
    if isinstance(names, list):
        return [list(entry) for entry in sorted({('', str(name)) for name in names if isinstance(name, str) and name})]
    return None

def comparison_values(source, snapshot):
    if not isinstance(snapshot, dict): return {}
    if source == 'ifc':
        return {key: snapshot[key] for key in IFC_PROPERTIES if key in snapshot}
    values = {key: snapshot[key] for key in ITEMIT_PROPERTIES if key in snapshot and key != 'collections'}
    if 'location' in snapshot and 'current_location' not in values: values['current_location'] = snapshot['location']
    collections = collections_value(snapshot)
    if collections is not None: values['collections'] = collections
    return values

def differences(source, previous, latest):
    before, after = comparison_values(source, previous), comparison_values(source, latest)
    if 'collections' in before and 'collections' in after:
        a, b = before['collections'], after['collections']
        # Legacy snapshots may have only display names, without collection IDs.
        if any(not entry[0] for entry in a + b):
            before['collections'] = [['', name] for name in sorted({entry[1] for entry in a})]
            after['collections'] = [['', name] for name in sorted({entry[1] for entry in b})]
    # An absent historical field is not evidence of a previous null value.
    return {key: {'previous': before[key], 'latest': after[key]}
            for key in before.keys() & after.keys() if not equivalent(key, before[key], after[key])}

def display_value(field, value):
    if field == 'collections' and isinstance(value, list):
        return ', '.join((str(entry[1] or entry[0]) if isinstance(entry, (list, tuple)) and len(entry) == 2 else str(entry)) for entry in value)
    return value

def recorded_changes(source, changes):
    """Present older current records without exposing excluded metadata."""
    allowed = IFC_PROPERTIES if source == 'ifc' else ITEMIT_PROPERTIES
    result = {}
    for field, values in (changes or {}).items():
        canonical = 'current_location' if source == 'itemit' and field == 'location' else field
        if source == 'itemit' and field == 'collection_memberships': canonical = 'collections'
        if canonical not in allowed or not isinstance(values, dict): continue
        if canonical == 'collections' and field == 'collections' and 'collection_memberships' in changes: continue
        if canonical == 'collections' and field == 'collection_memberships':
            previous = collections_value({'collection_memberships': values.get('previous')})
            latest = collections_value({'collection_memberships': values.get('latest')})
            result[canonical] = {'previous': display_value(canonical, previous), 'latest': display_value(canonical, latest)}
        else:
            result[canonical] = {key: display_value(canonical, values.get(key)) for key in ('previous', 'latest')}
    return result

def meaningful_mapped_changes(changes):
    result = []
    # Old records can contain both membership IDs and derived names.
    has_memberships = any(c.get('source') == 'itemit' and c.get('field') == 'collection_memberships' and c.get('type') == 'MODIFIED' for c in (changes or []))
    for change in changes or []:
        source, field = change.get('source'), change.get('field')
        if change.get('type') != 'MODIFIED':
            result.append(change)
            continue
        if source == 'itemit' and field == 'collections' and has_memberships: continue
        normalized = recorded_changes(source, {field: {'previous': change.get('previous'), 'latest': change.get('latest')}})
        for key, values in normalized.items():
            if not equivalent(key, values['previous'], values['latest']):
                result.append({**change, 'field': key, **values})
    return result
