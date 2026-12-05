from copy import deepcopy
import pytest
from model_identity_plan import plan_identity_migration


def index(key, source='Room.ifc'):
    return {'modelKey': key, 'sourceFile': source, 'sourceSha256': 'a' * 64,
            'elements': [{'identity': {'modelKey': key, 'globalId': 'id'}, 'name': 'Chair', 'tag': None}]}


def test_identity_change_and_property_difference_are_reported_separately():
    before, after = index('old'), index('Room')
    after['elements'][0]['tag'] = '123'
    row = plan_identity_migration({'Room.ifc': before}, {'Room.ifc': after})[0]
    assert (row['old_model_key'], row['new_model_key'], row['changed_fields']) == ('old', 'Room', {'tag': 1})
    assert before['elements'][0]['tag'] is None


@pytest.mark.parametrize('mutation', ['source', 'hash', 'identity', 'duplicate', 'missing'])
def test_conflicting_provenance_or_identity_fails_closed(mutation):
    before, after = index('old'), index('Room')
    if mutation == 'source': after['sourceFile'] = 'Different.ifc'
    elif mutation == 'hash': after['sourceSha256'] = 'b' * 64
    elif mutation == 'identity': after['elements'][0]['identity']['globalId'] = 'other'
    elif mutation == 'duplicate': after['elements'].append(deepcopy(after['elements'][0]))
    else: after['elements'] = []
    with pytest.raises(ValueError):
        plan_identity_migration({'Room.ifc': before}, {'Room.ifc': after})
