"""Isolated integration against copies of the five supplied IFC sources."""
import os
import shutil
from pathlib import Path

import ifcopenshell
import pytest
from ifc_sync import IfcSynchronizer

pytestmark = pytest.mark.skipif(os.getenv('FOBE_RUN_REAL_IFC_TEST') != '1', reason='Explicit isolated five-model test opt-in required')


def test_five_copied_models_and_incremental_source_change(tmp_path):
    root = Path(__file__).resolve().parents[2]
    source = tmp_path / 'sources'; source.mkdir()
    expected = {'building': 1353, 'black-room': 535, 'white-room': 521, 'research-room': 142, 'foyer': 430}
    for key in expected:
        shutil.copy2(root / 'ifc-source' / f'{key}.ifc', source / f'{key}.ifc')
    sync = IfcSynchronizer(tmp_path / 'ifc.db', source)
    first = sync.synchronize()
    assert first['status'] == 'SUCCESS' and first['extracted'] == 5
    assert {row['model_key']: row['element_count'] for row in sync.inventory.models(first['revision'])} == expected
    unchanged = sync.synchronize()
    assert unchanged['status'] == 'UNCHANGED' and unchanged['revision'] == first['revision'] and unchanged['extracted'] == 0
    path = source / 'black-room.ifc'
    model = ifcopenshell.open(str(path))
    record = sync.inventory.index('black-room', first['revision'])['elements'][0]
    element = model.by_guid(record['identity']['globalId'])
    element.Description = 'Isolated Phase 6B test description'
    model.write(str(path))
    changed = sync.synchronize()
    assert changed['status'] == 'SUCCESS' and changed['revision'] != first['revision'] and changed['extracted'] == 1
    assert sum(row['element_count'] for row in sync.inventory.models(changed['revision'])) == 2981
    assert sync.inventory.index('black-room', first['revision'])['elements'] != sync.inventory.index('black-room', changed['revision'])['elements']
