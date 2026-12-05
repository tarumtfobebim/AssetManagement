"""Read-only experiment: filename/location evidence, never an authorization decision.

This is deliberately disconnected from the room registry and mapping workflows.
"""
import argparse
from collections import Counter
from difflib import SequenceMatcher
import json
import math
from pathlib import Path
import re
import sqlite3
import unicodedata


def normalize(value):
    value = unicodedata.normalize('NFKC', value).casefold()
    return ' '.join(re.sub(r'[^\w]+', ' ', value, flags=re.UNICODE).split())


def discover_models(directory):
    paths = sorted((p for p in Path(directory).iterdir() if p.is_file() and p.suffix.casefold() == '.ifc'), key=lambda p: p.name.casefold())
    keys = [p.stem for p in paths]
    normalized = [normalize(key) for key in keys]
    if any(not key for key in normalized) or len(set(normalized)) != len(normalized):
        raise ValueError('Empty or ambiguous normalized IFC filenames')
    return keys


def location_groups(rows):
    groups = {}
    missing = 0
    for location in rows:
        if not location or not location.strip():
            missing += 1
            continue
        parts = tuple(sorted(set(filter(None, (normalize(part) for part in location.split(','))))))
        if not parts:
            missing += 1
            continue
        group = groups.setdefault(parts, {'count': 0, 'examples': set()})
        group['count'] += 1
        group['examples'].add(location.strip())
    return groups, missing


def compare(models, groups):
    """Rank evidence per model; approximate results are never accepted as identity."""
    normalized = {model: normalize(model) for model in models}
    if len(set(normalized.values())) != len(normalized) or any(not key for key in normalized.values()):
        raise ValueError('Empty or ambiguous normalized model keys')
    frequency = Counter(token for key in normalized.values() for token in set(key.split()))
    weights = {token: math.log((len(models) + 1) / (count + 1)) + 1 for token, count in frequency.items()}
    result = {}
    for model, key in normalized.items():
        model_tokens = set(key.split())
        candidates = []
        for parts, details in groups.items():
            competing = [other for other, value in normalized.items() if other != model and value in parts]
            best = None
            for part in parts:
                shared = model_tokens & set(part.split())
                overlap = sum(weights[token] for token in shared) / sum(weights[token] for token in model_tokens)
                similarity = SequenceMatcher(None, key, part, autojunk=False).ratio()
                score = 0.65 * overlap + 0.35 * similarity
                evidence = (score, part, overlap, similarity, sorted(shared))
                if best is None or evidence > best:
                    best = evidence
            score, component, overlap, similarity, shared = best
            exact = key in parts
            candidates.append({'components': list(parts), 'examples': sorted(details['examples']), 'assets': details['count'],
                'score': round(score, 4), 'similarity': round(similarity, 4), 'weighted_overlap': round(overlap, 4),
                'shared_tokens': shared, 'matching_component': component, 'exact': exact,
                'conflicting_exact_models': competing, 'classification': 'ambiguous' if exact and competing else 'exact' if exact else 'partial' if any(frequency[token] == 1 for token in shared) else 'weak' if shared else 'unmatched'})
        result[model] = sorted(candidates, key=lambda c: (-int(c['exact']), -c['score'], c['components']))
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source-dir', required=True)
    parser.add_argument('--database', required=True)
    args = parser.parse_args()
    db = Path(args.database).resolve()
    with sqlite3.connect(db.as_uri() + '?mode=ro', uri=True) as conn:
        rows = [row[0] for row in conn.execute('SELECT l.location FROM items i LEFT JOIN item_locations l ON l.item_id=i.id WHERE i.is_active=1')]
    groups, missing = location_groups(rows)
    print(json.dumps({'active_rows': len(rows), 'missing_locations': missing, 'models': discover_models(args.source_dir),
                      'results': compare(discover_models(args.source_dir), groups)}, indent=2, ensure_ascii=False))


if __name__ == '__main__':
    main()
