"""Automatic comparison of model names and synchronized ItemIT locations."""

class RoomRegistryError(ValueError):
    pass

def normalize(value):
    return ' '.join(value.casefold().split())


def automatic_room_candidates(model_keys, locations):
    """Resolve unambiguous textual matches; this does not prove physical identity."""
    from scripts.room_matching_experiment import compare, location_groups, normalize as compare_normalize
    keys = sorted(key for key in set(model_keys) if key != 'building')
    if not keys:
        return []
    groups, _ = location_groups(locations)
    try:
        rankings = compare(keys, groups)
    except ValueError as exc:
        raise RoomRegistryError('Ambiguous model names') from exc
    rooms = []
    generic = {'room', 'building', 'floor', 'area'}
    model_tokens = {key: set(compare_normalize(key).split()) - generic for key in keys}
    token_frequency = {token: sum(token in tokens for tokens in model_tokens.values()) for tokens in model_tokens.values() for token in tokens}
    for key in keys:
        validated, recommended = set(), set()
        own_tokens = set(compare_normalize(key).split())
        other_tokens = set().union(*(set(compare_normalize(other).split()) - own_tokens for other in keys if other != key)) if len(keys) > 1 else set()
        distinctive = {token for token in other_tokens if sum(token in compare_normalize(other).split() for other in keys) == 1}
        safe_partial = []
        for candidate in rankings[key]:
            # Any distinctive keyword of another model in the same location
            # is contradictory evidence even if its full name is absent.
            identifiers = {token for part in candidate['components'] for token in part.split()
                           if any(char.isalpha() for char in token) and any(char.isdigit() for char in token)}
            conflicting = len(identifiers) > 1 or any(token in part.split() for part in candidate['components'] for token in distinctive)
            if candidate['classification'] == 'exact' and not conflicting:
                validated.update(candidate['examples'])
            elif candidate['classification'] == 'partial' and not candidate['conflicting_exact_models'] and not conflicting:
                shared = set(candidate['shared_tokens']) - generic
                if shared and all(token_frequency.get(token) == 1 for token in shared):
                    safe_partial.append((candidate, frozenset(identifiers)))
        # A shared word is insufficient when it names multiple distinct places
        # or the same candidate also matches another model's distinctive tokens.
        components = {candidate['matching_component'] for candidate, _ in safe_partial}
        identifiers = {ids for _, ids in safe_partial if ids}
        has_exact = bool(validated)
        for candidate, _ in safe_partial:
            competitors = [other for other in keys if other != key and
                           (set(candidate['matching_component'].split()) & model_tokens[other])]
            if len(components) == 1 and len(identifiers) <= 1 and not competitors and not has_exact:
                validated.update(candidate['examples'])
            else:
                recommended.update(candidate['examples'])
        rooms.append({'modelKey': key, 'displayName': key, 'locations': sorted(validated),
                      'recommendedLocations': sorted(recommended - validated)})
    return rooms


def automatic_compatibility(model_key, location, rooms):
    if not location or not isinstance(location, str):
        return 'unknown'
    normalized = normalize(location)
    matches = [room['modelKey'] for room in rooms if any(normalize(value) == normalized for value in room['locations'])]
    if len(matches) != 1:
        return 'unknown'
    return 'same' if matches[0] == model_key else 'mismatch'
