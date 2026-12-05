"""Opt-in real subprocess crash recovery; exclusively temporary data."""
import os
import subprocess
import sys
import time
from pathlib import Path
import ifcopenshell
import ifcopenshell.guid
import pytest
from ifc_sync import IfcSynchronizer


@pytest.mark.skipif(os.getenv('FOBE_RUN_IFC_TERMINATION_TEST') != '1', reason='Explicit isolated termination opt-in required')
def test_killed_synchronizer_preserves_revision_and_recovers(tmp_path):
    source = tmp_path / 'sources'; source.mkdir()
    path = source / 'Room.ifc'; model = ifcopenshell.file(schema='IFC4')
    wall = model.create_entity('IfcWall', GlobalId=ifcopenshell.guid.new(), Name='Before'); model.write(str(path))
    db = tmp_path / 'ifc.db'; sync = IfcSynchronizer(db, source); old = sync.synchronize()['revision']
    wall.Name = 'After'; model.write(str(path))
    marker = tmp_path / 'extracting'
    script = '''import sys,time\nfrom pathlib import Path\nsys.path.insert(0,sys.argv[1])\nfrom ifc_sync import IfcSynchronizer\ns=IfcSynchronizer(sys.argv[2],sys.argv[3])\ndef blocked(p):\n Path(sys.argv[4]).write_text('active')\n time.sleep(120)\ns.extractor=blocked\ns.synchronize()\n'''
    process = subprocess.Popen([sys.executable, '-c', script, str(Path(__file__).resolve().parents[1]), str(db), str(source), str(marker)])
    try:
        deadline = time.monotonic() + 30
        while not marker.exists() and time.monotonic() < deadline:
            if process.poll() is not None: pytest.fail('Isolated subprocess exited before extraction')
            time.sleep(.1)
        assert marker.exists(), 'Isolated extraction did not start'
        if os.name == 'nt':
            subprocess.run(['taskkill', '/pid', str(process.pid), '/t', '/f'], check=True, capture_output=True)
        else:
            process.kill()
        process.wait(timeout=15)
        assert sync.inventory.active_revision() == old
        result = sync.synchronize()
        assert result['status'] == 'SUCCESS' and result['revision'] != old
        with sync.inventory.connect() as conn:
            assert conn.execute("SELECT count(*) FROM ifc_sync_runs WHERE status='INTERRUPTED'").fetchone()[0] == 1
        assert list(tmp_path.glob('ifc.lock.stale-*'))
    finally:
        if process.poll() is None:
            if os.name == 'nt': subprocess.run(['taskkill', '/pid', str(process.pid), '/t', '/f'], capture_output=True)
            else: process.kill()
            process.wait(timeout=15)
