"""In-process refresh jobs. The existing synchronizer owns the cross-process lock."""
from __future__ import annotations

import os
import logging
import json
import subprocess
import sys
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from storage.run_lock import owner_is_stale
from storage.coordinated_refresh import begin_occurrence, finish_occurrence
from storage.database_config import asset_database_path


def timestamp():
    return datetime.now(timezone.utc).isoformat()


class RefreshBusy(RuntimeError):
    pass


class RefreshJobs:
    def __init__(self, root: Path, check, latest_sync, *, asset_db=None, completed_run=None, runner=subprocess.run, spawn_thread=True, sleep=time.sleep, monotonic=time.monotonic, ifc_sync=None, fragment_sync=None, active_ifc_revision=None, profile_status=None):
        self.root, self.check, self.latest_sync = Path(root), check, latest_sync
        self.asset_db = asset_database_path(asset_db) if asset_db is not None else (self.root / 'data' / 'asset_sync.db').resolve()
        self.completed_run = completed_run or (lambda started_at: None)
        self.runner, self.spawn_thread = runner, spawn_thread
        self.ifc_sync = ifc_sync
        self.fragment_sync = fragment_sync
        self.active_ifc_revision = active_ifc_revision
        self.profile_status = profile_status
        self.sleep, self.monotonic = sleep, monotonic
        self.guard = threading.Lock()
        self.job = None

    def start(self, scheduled_due=None):
        with self.guard:
            if self.job and self.job['status'] in {'RUNNING', 'WAITING_FOR_SYNC', 'SYNCING_ITEMIT', 'SYNCING_IFC', 'RETRIEVING_IFC', 'CHECKING_MAPPINGS', 'CHECKING_UNMAPPED'}:
                raise RefreshBusy('A manual refresh is already running')
            if scheduled_due and not begin_occurrence(self.asset_db, scheduled_due):
                raise RefreshBusy('Scheduled occurrence is completed, waiting to retry, or exhausted')
            self.job = {'scheduled_due': scheduled_due, 'job_id': uuid.uuid4().hex, 'status': 'RUNNING', 'started_at': timestamp(), 'completed_at': None,
                        'last_successful_itemit_sync': None, 'last_successful_ifc_retrieval': None, 'warnings': [], 'summary': None}
            job_id = self.job['job_id']
        if self.spawn_thread:
            threading.Thread(target=self._run, args=(job_id,), daemon=True, name='fobe-refresh').start()
        else:
            self._run(job_id)
        return self.get(job_id)

    def _update(self, job_id, **values):
        with self.guard:
            if self.job and self.job['job_id'] == job_id:
                self.job.update(values)

    def get(self, job_id=None):
        with self.guard:
            if not self.job or (job_id and self.job['job_id'] != job_id): return None
            from copy import deepcopy
            return deepcopy(self.job)

    def _wait_for_sync(self, job_id, timeout):
        lock = self.asset_db.with_suffix('.lock')
        deadline = self.monotonic() + timeout
        owner = None
        self._update(job_id, status='WAITING_FOR_SYNC')
        while self.monotonic() < deadline:
            try:
                contents = lock.read_text(encoding='utf-8')
            except FileNotFoundError:
                if owner:
                    return bool(self.completed_run(owner))
                return False
            except OSError:
                contents = ''
            try:
                candidate = json.loads(contents)
                candidate = candidate.get('started_at') if isinstance(candidate, dict) else None
            except (ValueError, TypeError):
                candidate = None
            if owner and candidate != owner:
                return False
            if candidate:
                owner = candidate
            self.sleep(min(0.5, max(0, deadline - self.monotonic())))
        return False

    def _run(self, job_id):
        warnings = []
        try:
            self._update(job_id, status='SYNCING_ITEMIT')
            try:
                previous_sync = self.latest_sync()
            except Exception:
                logging.exception('Unable to read previous ItemIT synchronization status')
                previous_sync = None
                warnings.append('ItemIT synchronization history is unavailable.')
            timeout = max(1, int(os.getenv('FOBE_MANUAL_SYNC_TIMEOUT_SECONDS', '1800')))
            lock = self.root / 'data' / 'asset_sync.lock'
            sync_ok = False
            stale = False
            if lock.exists():
                try:
                    stale = owner_is_stale(lock.read_text(encoding='utf-8'))
                except OSError:
                    pass  # Unknown ownership remains fail-closed.
            if lock.exists() and not stale:
                sync_ok = self._wait_for_sync(job_id, timeout)
                if not sync_ok:
                    warnings.append('The existing synchronization did not complete successfully, could not be identified, or timed out.')
            else:
                try:
                    kwargs = {'cwd': str(self.root), 'timeout': timeout, 'capture_output': True, 'text': True}
                    # The controller's Windows job owns the API, but must not
                    # kill an in-flight synchronization if the controller exits.
                    if os.name == 'nt' and os.getenv('FOBE_MANAGED_JOB') == '1':
                        kwargs['creationflags'] = subprocess.CREATE_BREAKAWAY_FROM_JOB
                    command = [sys.executable, str(self.root / 'main.py'), '--manual-refresh']
                    due = self.get(job_id).get('scheduled_due')
                    if due: command += ['--scheduled-due', due]
                    result = self.runner(command, **kwargs)
                    if result.returncode == 75:
                        sync_ok = self._wait_for_sync(job_id, timeout)
                        if not sync_ok:
                            warnings.append('The competing synchronization did not complete successfully, could not be identified, or timed out.')
                    else:
                        sync_ok = result.returncode == 0 or (result.returncode == 76 and bool(due))
                        if not sync_ok:
                            warnings.append(f'itemit synchronization failed (exit {result.returncode}).')
                except subprocess.TimeoutExpired:
                    warnings.append('itemit synchronization timed out; inspect the synchronizer lock before retrying.')
                except OSError:
                    warnings.append('Unable to start the itemit synchronizer.')
                except Exception:
                    logging.exception('Unexpected ItemIT synchronization failure')
                    warnings.append('ItemIT synchronization failed unexpectedly.')
            try:
                last_sync = self.latest_sync()
            except Exception:
                logging.exception('Unable to read ItemIT synchronization status')
                last_sync = None
                warnings.append('ItemIT synchronization history is unavailable.')
            if sync_ok and not last_sync:
                sync_ok = False
                warnings.append('Synchronizer exited without a successful sync record.')
            if sync_ok and not lock.exists() and last_sync == previous_sync and self.get(job_id)['status'] != 'WAITING_FOR_SYNC' and not (self.get(job_id).get('scheduled_due') and locals().get('result') and result.returncode == 76):
                sync_ok = False
                warnings.append('Synchronizer exited without a new successful sync record.')
            if self.profile_status is not None:
                try:
                    profile = self.profile_status() if sync_ok else None
                    profile_ok = bool(profile and profile.get('status') == 'SUCCESS' and profile.get('attempted_at') and profile.get('attempted_at') == profile.get('last_sync_started_at'))
                    if sync_ok and not profile_ok and self.get(job_id).get('scheduled_due'):
                        kwargs = {'cwd': str(self.root), 'timeout': timeout, 'capture_output': True, 'text': True}
                        if os.name == 'nt' and os.getenv('FOBE_MANAGED_JOB') == '1': kwargs['creationflags'] = subprocess.CREATE_BREAKAWAY_FROM_JOB
                        retried = self.runner([sys.executable, str(self.root / 'main.py'), '--profiles-only'], **kwargs)
                        if retried.returncode == 0:
                            profile = self.profile_status()
                            profile_ok = bool(profile and profile.get('status') == 'SUCCESS' and profile.get('attempted_at') and profile.get('attempted_at') == profile.get('last_sync_started_at'))
                    self._update(job_id, profile_outcome={'status': 'SUCCESS' if profile_ok else 'FAILED' if sync_ok else 'SKIPPED'})
                    if sync_ok and not profile_ok:
                        warnings.append('ItemIT profile enrichment did not complete successfully; previous profile data was retained.')
                except Exception:
                    logging.exception('Unable to read profile enrichment status')
                    self._update(job_id, profile_outcome={'status': 'FAILED'})
                    warnings.append('ItemIT profile enrichment status is unavailable.')
            # A failed itemit run is not a successful refresh, but a trusted
            # IFC bundle can still be compared.  ``check`` receives sync_ok
            # and must not use stale SQLite data as current itemit data.
            self._update(job_id, status='RETRIEVING_IFC', last_successful_itemit_sync=last_sync, warnings=warnings)
            if self.ifc_sync:
                self._update(job_id, status='SYNCING_IFC', itemit_outcome={'status': 'SUCCESS' if sync_ok else 'FAILED', 'last_successful_sync': last_sync})
                try:
                    result = self.ifc_sync()
                    if result.get('status') not in {'SUCCESS', 'UNCHANGED'} or not result.get('revision'):
                        raise ValueError('IFC synchronization returned an invalid result')
                    ifc_outcome = {'status': result['status'], 'revision': result['revision']}
                except Exception:
                    logging.exception('IFC synchronization failed')
                    ifc_outcome = {'status': 'FAILED', 'revision': None}
                    warnings.append('IFC synchronization failed; IFC source information is unavailable for comparison.')
                self._update(job_id, ifc_outcome=ifc_outcome)
                if self.fragment_sync:
                    # A failed source extraction does not make an already
                    # published IFC revision, or its separately registered
                    # fragments, unavailable.  If a prior revision remains,
                    # it is a valid association target for a fragment-source
                    # attempt; comparison still receives the failed outcome.
                    fragment_revision = ifc_outcome['revision']
                    if fragment_revision is None and self.active_ifc_revision:
                        try:
                            fragment_revision = self.active_ifc_revision()
                        except Exception:
                            logging.exception('Unable to read the active IFC revision for fragment synchronization')
                    if not fragment_revision:
                        fragment_outcome = {'status': 'SKIPPED', 'reason': 'No active IFC revision for fragment association'}
                    else:
                        try:
                            fragment_outcome = self.fragment_sync(fragment_revision)
                            if fragment_outcome.get('status') not in {'SUCCESS', 'INCOMPLETE', 'FAILED'}: raise ValueError('Invalid fragment outcome')
                            if fragment_outcome['status'] != 'SUCCESS' or any(model.get('status') == 'IFC_CHANGED_FRAGMENT_UNCHANGED' for model in fragment_outcome.get('models', []) if isinstance(model, dict)):
                                warnings.append('Some fragments are unavailable or may be stale; previous snapshots have been retained.')
                        except Exception:
                            logging.exception('Fragment snapshot failed')
                            fragment_outcome = {'status': 'FAILED'}
                            warnings.append('Fragment snapshot failed; previous snapshots have been retained.')
                    self._update(job_id, fragment_outcome=fragment_outcome, warnings=warnings)
                # The comparison callback must read precisely this revision and
                # mark IFC unavailable when the synchronization failed.
                summary = self.check(sync_ok, lambda stage: self._update(job_id, status=stage), ifc_outcome)
            else:
                if self.get(job_id).get('scheduled_due'):
                    warnings.append('IFC and fragment synchronization require the SQLite IFC provider.')
                    self._update(job_id, itemit_outcome={'status': 'SUCCESS' if sync_ok else 'FAILED', 'last_successful_sync': last_sync}, ifc_outcome={'status': 'UNAVAILABLE'}, fragment_outcome={'status': 'SKIPPED'})
                summary = self.check(sync_ok, lambda stage: self._update(job_id, status=stage))
            comparison_warnings = summary.pop('warnings', [])
            warnings.extend(comparison_warnings)
            result_status = 'FAILED' if self.ifc_sync and not sync_ok and ifc_outcome['status'] == 'FAILED' else ('COMPLETED' if sync_ok and not warnings else 'PARTIALLY_COMPLETED')
            self._update(job_id, comparison_outcome='SUCCESS' if not comparison_warnings else 'INCOMPLETE', status=result_status, completed_at=timestamp(),
                         last_successful_ifc_retrieval=summary.get('ifc_retrieved_at'), summary=summary, warnings=warnings)
        except Exception:
            logging.exception('Manual refresh processing failed')
            self._update(job_id, status='FAILED', comparison_outcome='FAILED', completed_at=timestamp(), warnings=warnings + ['Refresh processing failed; inspect backend logs.'])
        finally:
            job = self.get(job_id)
            if job and job.get('scheduled_due'):
                try:
                    finish_occurrence(self.asset_db, job['scheduled_due'], job['status'], {key: job.get(key) for key in ('itemit_outcome', 'profile_outcome', 'ifc_outcome', 'fragment_outcome', 'comparison_outcome')})
                except Exception:
                    logging.exception('Unable to persist coordinated refresh outcome')
