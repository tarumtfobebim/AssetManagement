"""Firestore-backed authoritative storage for IFC-to-itemit mappings."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import threading
import uuid
from datetime import datetime, timezone
from typing import Any
from mapping_schema import FIELDS, to_legacy, to_v2


COLLECTION_NAME = "ifc_item_mappings"
HISTORY_COLLECTION = "ifc_item_mapping_history"
ASSIGNMENT_COLLECTION = "ifc_item_mapping_assignments"
LOGGER = logging.getLogger(__name__)
_FIREBASE_APP_LOCK = threading.Lock()


class MappingStoreUnavailable(RuntimeError):
    """Raised when Firebase credentials or Firestore are unavailable."""


class MappingAlreadyExists(RuntimeError):
    """Raised when a mapping already exists for a stable IFC identity."""


class MappingConfirmed(RuntimeError):
    """Raised when an immutable confirmed mapping is targeted for a write."""


class MappingNotFound(RuntimeError):
    """Raised when no mapping exists for a stable IFC identity."""


class MappingAssetAssigned(RuntimeError):
    """Raised when an itemit asset is already actively mapped in any model."""


class StaleVerification(RuntimeError):
    """The review no longer corresponds to the latest checked source state."""


class ResolutionNotEligible(RuntimeError):
    """A mapping cannot be resolved using the requested action."""


def mapping_document_id(model_key: str, ifc_global_id: str) -> str:
    """Return a deterministic Firestore-safe ID for the complete identity pair."""
    encoded = json.dumps([model_key, ifc_global_id], ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return f"v1_{hashlib.sha256(encoded).hexdigest()}"


def global_assignment_document_id(itemit_item_id: str) -> str:
    encoded = json.dumps(itemit_item_id, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
    return 'a2_' + hashlib.sha256(encoded).hexdigest()


def _as_json_value(value: Any) -> Any:
    if isinstance(value, datetime):
        return value.astimezone(timezone.utc).isoformat()
    return value


def is_active_mapping(mapping: dict[str, Any]) -> bool:
    """Use is_mapped as the authority, with safe support for legacy rows."""
    mapping = to_legacy(mapping)
    if "is_mapped" in mapping:
        return mapping["is_mapped"] is True
    return mapping.get("mapping_status") == "CONFIRMED"


def mapping_lifecycle_id(mapping: dict[str, Any]) -> str | None:
    mapping = to_legacy(mapping)
    if mapping.get('mapping_lifecycle_id'): return mapping['mapping_lifecycle_id']
    created = _as_json_value(mapping.get('created_at'))
    if not created: return None
    identity = [mapping.get('model_key'), mapping.get('ifc_global_id'), str(created)]
    return 'legacy_' + hashlib.sha256(json.dumps(identity, ensure_ascii=False, separators=(',', ':')).encode()).hexdigest()


def normalize_history(data):
    if data.get('schema_version') != 2:
        return data
    resolution = data.get('resolution') or {}
    return {'history_id': data.get('history_id'), 'mapping_id': data.get('mapping_id'),
            'original_mapping': to_legacy(data.get('mapping_snapshot') or {}), **resolution}


def history_v2(data):
    snapshot = data['original_mapping']
    return {'schema_version': 2, 'history_id': data['history_id'], 'mapping_id': data['mapping_id'],
            'lifecycle_id': mapping_lifecycle_id(snapshot), 'operation': data['resolution'],
            'mapping_snapshot': to_v2(snapshot),
            'resolution': {key: value for key, value in data.items() if key not in {'history_id', 'mapping_id', 'original_mapping'}}}


class FirestoreMappingStore:
    """The sole runtime mapping store. It never falls back to SQLite writes."""

    def __init__(self, client=None):
        self._client = client

    @property
    def client(self):
        if self._client is not None:
            return self._client
        try:
            emulator = os.getenv('FIRESTORE_EMULATOR_HOST')
            if emulator:
                project_id = os.getenv('FOBE_FIREBASE_PROJECT_ID', '')
                if not (emulator.startswith('127.0.0.1:') or emulator.startswith('localhost:')) or not project_id.startswith('demo-'):
                    raise ValueError('Firestore emulator requires a loopback address and demo- project')
                from google.auth.credentials import AnonymousCredentials
                from google.cloud import firestore as cloud_firestore
                self._client = cloud_firestore.Client(project=project_id, credentials=AnonymousCredentials())
                return self._client
            import firebase_admin
            from firebase_admin import credentials, firestore

            # ``mapping_store()`` returns a short-lived store per request.
            # Concurrent first requests must not race while creating Firebase's
            # process-global default app.
            with _FIREBASE_APP_LOCK:
                if not firebase_admin._apps:
                    options = {}
                    project_id = os.getenv("FOBE_FIREBASE_PROJECT_ID")
                    if project_id:
                        options["projectId"] = project_id
                    credential_path = os.getenv("FOBE_FIREBASE_CREDENTIALS")
                    credential = credentials.Certificate(credential_path) if credential_path else None
                    firebase_admin.initialize_app(credential, options or None)
                self._client = firestore.client()
            return self._client
        except Exception as error:  # credentials and connectivity are deployment concerns
            LOGGER.exception("Firestore client initialization failed: %s: %s", type(error).__name__, error)
            raise MappingStoreUnavailable("Firestore is unavailable; check Firebase configuration") from error

    def _doc(self, model_key: str, ifc_global_id: str):
        return self.client.collection(COLLECTION_NAME).document(mapping_document_id(model_key, ifc_global_id))

    def _asset_mappings(self, itemit_item_id: str):
        return (self.client.collection(COLLECTION_NAME)
                .where("itemit_item_id", "==", itemit_item_id))

    def _nested_asset_mappings(self, itemit_item_id: str):
        return (self.client.collection(COLLECTION_NAME)
                .where('itemit.asset_id', '==', itemit_item_id))

    def _global_assignment(self, itemit_item_id):
        return self.client.collection(ASSIGNMENT_COLLECTION).document(global_assignment_document_id(itemit_item_id))

    @staticmethod
    def _transaction_snapshot(transaction, ref):
        """Return one document snapshot across supported Firestore SDK versions.

        google-cloud-firestore currently returns a generator from
        ``Transaction.get(DocumentReference)``; older test doubles returned a
        snapshot directly.
        """
        result = transaction.get(ref)
        return result if hasattr(result, "exists") else next(result, None)

    @staticmethod
    def _transaction_snapshots(transaction, query):
        """Return query snapshots across supported Firestore SDK versions."""
        result = transaction.get(query)
        return list(result) if not isinstance(result, list) else result

    @staticmethod
    def _serialize(snapshot) -> dict[str, Any]:
        if not snapshot.exists:
            raise MappingNotFound()
        data = {key: _as_json_value(value) for key, value in to_legacy(snapshot.to_dict()).items()}
        data.pop("document_id", None)
        return data

    @staticmethod
    def _timestamps():
        from firebase_admin import firestore
        return firestore.SERVER_TIMESTAMP

    @staticmethod
    def _mapping_updates(raw, changes):
        if raw.get('schema_version') != 2:
            return changes
        result = {}
        for name, value in changes.items():
            if name == 'verified_snapshots' and isinstance(value, dict):
                for source in ('ifc', 'itemit'):
                    if source in value:
                        result[f'{source}.verified_snapshot'] = value[source]
            elif name in FIELDS:
                group, field = FIELDS[name]
                result[f'{group}.{field}'] = value
            elif name == 'mapping_lifecycle_id':
                result['lifecycle_id'] = value
            else:
                result[f'legacy_fields.{name}'] = value
        return result

    def create(self, mapping: dict[str, Any]) -> dict[str, Any]:
        """Create the sole confirmed mapping for an IFC identity atomically."""
        from firebase_admin import firestore

        ref = self._doc(mapping["model_key"], mapping["ifc_global_id"])
        data = {
            **mapping,
            "mapping_id": ref.id,
            # Retained for existing API consumers while mapping_id is the
            # canonical schema field.
            "document_id": ref.id,
            "is_mapped": True,
            "mapping_status": "CONFIRMED",
            "mapping_lifecycle_id": uuid.uuid4().hex,
            "created_at": self._timestamps(),
            "updated_at": self._timestamps(),
        }

        @firestore.transactional
        def create_if_absent(transaction):
            snapshot = self._transaction_snapshot(transaction, ref)
            if snapshot and snapshot.exists:
                existing = snapshot.to_dict() or {}
                if is_active_mapping(existing):
                    raise MappingConfirmed()
                raise MappingAlreadyExists()
            assignment = self._global_assignment(mapping['itemit_item_id'])
            owner = self._transaction_snapshot(transaction, assignment)
            if owner and owner.exists:
                raise MappingAssetAssigned()
            for assigned in (self._transaction_snapshots(transaction, self._asset_mappings(mapping["itemit_item_id"])) +
                             self._transaction_snapshots(transaction, self._nested_asset_mappings(mapping["itemit_item_id"]))):
                assigned_data = assigned.to_dict() or {}
                if is_active_mapping(assigned_data):
                    raise MappingAssetAssigned()
            transaction.create(assignment, {'mapping_id': ref.id, 'model_key': mapping['model_key'], 'itemit_item_id': mapping['itemit_item_id'], 'lifecycle_id': data['mapping_lifecycle_id']})
            transaction.create(ref, to_v2(data) if os.getenv('FOBE_SCHEMA_V2_WRITES', '').lower() in {'1', 'true', 'yes'} else data)

        try:
            create_if_absent(self.client.transaction())
        except (MappingAlreadyExists, MappingConfirmed, MappingAssetAssigned):
            raise
        except Exception as error:
            code = getattr(error, "code", None)
            code_value = code() if callable(code) else code
            if code_value and "ALREADY_EXISTS" in str(code_value).upper():
                raise MappingAlreadyExists() from error
            if "AlreadyExists" in type(error).__name__:
                raise MappingAlreadyExists() from error
            LOGGER.exception(
                "Firestore mapping create failed: type=%s code=%s message=%s",
                type(error).__name__, code_value, error,
            )
            raise MappingStoreUnavailable("Firestore could not create the mapping") from error
        return self.get(mapping["model_key"], mapping["ifc_global_id"])

    def get(self, model_key: str, ifc_global_id: str) -> dict[str, Any]:
        try:
            return self._serialize(self._doc(model_key, ifc_global_id).get())
        except MappingNotFound:
            raise
        except Exception as error:
            raise MappingStoreUnavailable("Firestore could not retrieve the mapping") from error

    def list(self, model_key: str | None = None, itemit_item_id: str | None = None) -> list[dict[str, Any]]:
        try:
            # Mixed schema requires both representations. Filtering after a
            # complete collection read avoids silently omitting either form.
            rows = [self._serialize(snapshot) for snapshot in self.client.collection(COLLECTION_NAME).stream()]
            rows = [row for row in rows if is_active_mapping(row) and (not model_key or row.get('model_key') == model_key) and (not itemit_item_id or row.get('itemit_item_id') == itemit_item_id)]
            return sorted(rows, key=lambda row: (row["model_key"], row["ifc_global_id"]))
        except Exception as error:
            raise MappingStoreUnavailable("Firestore could not list mappings") from error

    def update(self, model_key: str, ifc_global_id: str, changes: dict[str, Any]) -> dict[str, Any]:
        """Update legacy inactive records without racing a confirmation."""
        from firebase_admin import firestore

        ref = self._doc(model_key, ifc_global_id)

        @firestore.transactional
        def update_if_mutable(transaction):
            snapshot = self._transaction_snapshot(transaction, ref)
            if not snapshot or not snapshot.exists:
                raise MappingNotFound()
            if is_active_mapping(snapshot.to_dict() or {}):
                raise MappingConfirmed()
            transaction.update(ref, self._mapping_updates(snapshot.to_dict() or {}, {**changes, "updated_at": self._timestamps()}))

        try:
            update_if_mutable(self.client.transaction())
            return self.get(model_key, ifc_global_id)
        except (MappingNotFound, MappingConfirmed):
            raise
        except Exception as error:
            raise MappingStoreUnavailable("Firestore could not update the mapping") from error

    def update_display_name(self, model_key: str, ifc_global_id: str, display_name: str) -> dict[str, Any]:
        """Update presentation metadata only; confirmed identities remain immutable."""
        from firebase_admin import firestore
        ref = self._doc(model_key, ifc_global_id)

        @firestore.transactional
        def update_name(transaction):
            snapshot = self._transaction_snapshot(transaction, ref)
            if not snapshot or not snapshot.exists:
                raise MappingNotFound()
            if not is_active_mapping(snapshot.to_dict() or {}):
                raise MappingAlreadyExists("Only confirmed mappings support display names")
            raw = snapshot.to_dict() or {}; data = to_legacy(raw)
            transaction.update(ref, self._mapping_updates(raw, {"display_name": display_name, "display_name_source": "CUSTOM", "updated_at": self._timestamps(), 'verification_version': data.get('verification_version', 0) + 1}))

        try:
            update_name(self.client.transaction())
            return self.get(model_key, ifc_global_id)
        except (MappingNotFound, MappingAlreadyExists):
            raise
        except Exception as error:
            raise MappingStoreUnavailable("Firestore could not update the display name") from error

    def check_verification(self, model_key, ifc_global_id, latest, available, expected_version=None, index_bundle=None):
        from firebase_admin import firestore
        from mapping_change_detection import compare_sources, source_revision
        ref = self._doc(model_key, ifc_global_id)
        now = datetime.now(timezone.utc).isoformat()

        @firestore.transactional
        def check(transaction):
            snapshot = self._transaction_snapshot(transaction, ref)
            if not snapshot or not snapshot.exists:
                raise MappingNotFound()
            raw = snapshot.to_dict() or {}; data = to_legacy(raw)
            if not is_active_mapping(data):
                raise MappingConfirmed('Mapping is no longer active')
            if data.get('verification_version', 0) != expected_version:
                raise StaleVerification('Mapping was checked or verified concurrently; retry the check')
            previous_status = data.get('review_status') or data.get('verification_status')
            result = compare_sources(data.get('verified_snapshots'), latest, available, previous_status,
                                     data.get('detected_changes'), data.get('restored_sources'))
            if result['unavailable']:
                for source in result['unavailable']:
                    result['changes'].extend(change for change in data.get('detected_changes', []) if change.get('source') == source)
                    if source in (data.get('detected_sources') or {}):
                        result['latest'][source] = data['detected_sources'][source]
                missing = {change.get('source') for change in result['changes'] if change.get('type') == 'DELETED'}
                if missing == {'ifc', 'itemit'}:
                    result['status'] = 'BOTH_DELETED'
                elif missing:
                    result['status'] = f"{next(iter(missing)).upper()}_DELETED"
                elif result['changes']:
                    result['status'] = 'PENDING_VERIFICATION'
            revision = source_revision({'latest': result['latest'], 'available': available})
            changes = {'verification_status': result['status'], 'detected_sources': result['latest'],
                       'detected_changes': result['changes'], 'unavailable_sources': result['unavailable'],
                       'source_revision': revision, 'last_checked_at': now,
                       'verification_version': data.get('verification_version', 0) + 1}
            if index_bundle is not None:
                changes['ifc_index_revision'] = index_bundle.get('revision')
                changes['ifc_index_retrieved_at'] = index_bundle.get('retrieved_at')
            if result['status'] == 'UNABLE_TO_VERIFY':
                changes['review_status'] = previous_status
            else:
                changes['review_status'] = result['status']
                restored = list(data.get('restored_sources') or [])
                previously_missing = {'IFC_DELETED': ['ifc'], 'ITEMIT_DELETED': ['itemit'], 'BOTH_DELETED': ['ifc', 'itemit']}.get(previous_status, [])
                for source in previously_missing:
                    if isinstance(result['latest'].get(source), dict) and source not in restored:
                        restored.append(source)
                changes['restored_sources'] = restored
            if revision != data.get('source_revision') or result['status'] != data.get('verification_status'):
                changes['detected_at'] = now
            transaction.update(ref, self._mapping_updates(raw, changes))
        try:
            check(self.client.transaction())
            return self.get(model_key, ifc_global_id)
        except (MappingNotFound, MappingConfirmed, StaleVerification):
            raise
        except Exception as error:
            raise MappingStoreUnavailable('Firestore could not check mapping changes') from error

    def verify_sources(self, model_key, ifc_global_id, revision, current_revision, actor, *, initial_sources=None, expected_version=None, expected_lifecycle=None):
        from firebase_admin import firestore
        ref = self._doc(model_key, ifc_global_id)
        now = datetime.now(timezone.utc).isoformat()

        @firestore.transactional
        def verify(transaction):
            snapshot = self._transaction_snapshot(transaction, ref)
            if not snapshot or not snapshot.exists:
                raise MappingNotFound()
            raw = snapshot.to_dict() or {}; data = to_legacy(raw)
            if not is_active_mapping(data) or revision != current_revision:
                raise StaleVerification('Sources or mapping changed; check changes again')
            if initial_sources is not None:
                existing = data.get('verified_snapshots') or {}
                if mapping_lifecycle_id(data) != expected_lifecycle or data.get('verification_version', 0) != expected_version or all(isinstance(existing.get(key), dict) for key in ('ifc', 'itemit')):
                    raise StaleVerification('Mapping changed or already has a baseline')
            elif revision != data.get('source_revision'):
                raise StaleVerification('Sources or mapping changed; check changes again')
            if initial_sources is None and data.get('verification_status') not in {'PENDING_VERIFICATION', 'BASELINE_REQUIRED'}:
                raise StaleVerification('Mapping is not eligible for verification')
            sources = initial_sources if initial_sources is not None else data.get('detected_sources') or {}
            if any(not isinstance(sources.get(key), dict) for key in ('ifc', 'itemit')):
                raise StaleVerification('Both sources must be available for verification')
            history = list(data.get('verification_history') or [])
            history.append({'action': 'BASELINE_VERIFIED' if initial_sources is not None or data.get('verification_status') == 'BASELINE_REQUIRED' else 'VERIFIED',
                            'at': now, 'actor': actor, 'revision': revision,
                            'previous_verified_snapshots': data.get('verified_snapshots'),
                            'verified_snapshots': sources, 'changes': data.get('detected_changes', [])})
            transaction.update(ref, self._mapping_updates(raw, {'verified_snapshots': sources, 'verification_status': 'VERIFIED',
                                     'review_status': 'VERIFIED', 'detected_changes': [], 'restored_sources': [], 'last_verified_at': now, 'verification_history': history,
                                     'verification_version': data.get('verification_version', 0) + 1}))
        try:
            verify(self.client.transaction())
            return self.get(model_key, ifc_global_id)
        except (MappingNotFound, StaleVerification):
            raise
        except Exception as error:
            raise MappingStoreUnavailable('Firestore could not verify mapping changes') from error

    def get_resolution(self, operation_id, fingerprint):
        ref = self.client.collection(HISTORY_COLLECTION).document(hashlib.sha256(operation_id.encode()).hexdigest())
        try:
            snapshot = ref.get()
            if not snapshot.exists: return None
            data = normalize_history(snapshot.to_dict() or {})
            if data.get('request_fingerprint') != fingerprint:
                raise StaleVerification('Operation identifier was already used for another request')
            return data['result']
        except StaleVerification:
            raise
        except Exception as error:
            raise MappingStoreUnavailable('Firestore could not retrieve the resolution') from error

    def list_history(self):
        try:
            return [{key: _as_json_value(value) for key, value in normalize_history(snapshot.to_dict() or {}).items()} for snapshot in self.client.collection(HISTORY_COLLECTION).stream()]
        except Exception as error:
            raise MappingStoreUnavailable('Firestore could not retrieve mapping history') from error

    def resolve_mapping(self, *, model_key, ifc_global_id, revision, expected_version, expected_lifecycle, reason,
                        operation_id, fingerprint, replacement=None):
        """Archive and unlink or replace in one transaction; all source values are server-supplied."""
        from firebase_admin import firestore
        ref = self._doc(model_key, ifc_global_id)
        archive_ref = self.client.collection(HISTORY_COLLECTION).document(hashlib.sha256(operation_id.encode()).hexdigest())
        now = datetime.now(timezone.utc)

        @firestore.transactional
        def resolve(transaction):
            archive = self._transaction_snapshot(transaction, archive_ref)
            if archive and archive.exists:
                prior = normalize_history(archive.to_dict() or {})
                if prior.get('request_fingerprint') != fingerprint:
                    raise StaleVerification('Operation identifier was already used for another request')
                return prior['result']
            snapshot = self._transaction_snapshot(transaction, ref)
            if not snapshot or not snapshot.exists: raise MappingNotFound()
            old_raw = snapshot.to_dict() or {}; old = to_legacy(old_raw)
            if not is_active_mapping(old) or not mapping_lifecycle_id(old) or mapping_lifecycle_id(old) != expected_lifecycle or old.get('source_revision') != revision or old.get('verification_version', 0) != expected_version:
                raise StaleVerification('Mapping or source revision changed; review again')
            state = old.get('verification_status')
            if replacement and (state not in {'ITEMIT_DELETED', 'IFC_DELETED', 'BOTH_DELETED'} or old.get('unavailable_sources')):
                raise ResolutionNotEligible('Only confirmed source deletions can be resolved')
            if replacement and state not in {'ITEMIT_DELETED', 'IFC_DELETED'}:
                raise ResolutionNotEligible('Replacement requires exactly one deleted source')
            old_global = self._global_assignment(old['itemit_item_id'])
            old_global_owner = self._transaction_snapshot(transaction, old_global)
            if old_global_owner and old_global_owner.exists:
                ownership = old_global_owner.to_dict() or {}
                if ownership.get('mapping_id') != ref.id or (ownership.get('lifecycle_id') and ownership['lifecycle_id'] != expected_lifecycle):
                    raise MappingAssetAssigned('Global assignment ownership is inconsistent')
            target = new_assignment = new_owner = None
            if replacement:
                target = self._doc(replacement['model_key'], replacement['ifc_global_id'])
                if state == 'ITEMIT_DELETED' and (target.id != ref.id or replacement['itemit_item_id'] == old['itemit_item_id']):
                    raise ResolutionNotEligible('Replacement must retain the IFC identity and change the asset')
                if state == 'IFC_DELETED' and (target.id == ref.id or replacement['itemit_item_id'] != old['itemit_item_id']):
                    raise ResolutionNotEligible('Replacement must retain the asset and change the IFC identity')
                if target.id != ref.id:
                    target_snapshot = self._transaction_snapshot(transaction, target)
                    if target_snapshot and target_snapshot.exists: raise MappingAlreadyExists()
                new_assignment = self._global_assignment(replacement['itemit_item_id'])
                new_owner = self._transaction_snapshot(transaction, new_assignment)
                if new_owner and new_owner.exists and (new_assignment.id != old_global.id or (new_owner.to_dict() or {}).get('mapping_id') != ref.id):
                    raise MappingAssetAssigned()
                for assigned in (self._transaction_snapshots(transaction, self._asset_mappings(replacement['itemit_item_id'])) + self._transaction_snapshots(transaction, self._nested_asset_mappings(replacement['itemit_item_id']))):
                    if assigned.id != ref.id and is_active_mapping(assigned.to_dict() or {}): raise MappingAssetAssigned()
            result = {'operation_id': operation_id, 'resolution': 'REMAP' if replacement else 'UNLINK',
                      'history_id': archive_ref.id, 'original_mapping_id': ref.id,
                      'replacement_mapping_id': target.id if target else None}
            archive_data = {'history_id': archive_ref.id, 'request_fingerprint': fingerprint,
                                            'mapping_id': ref.id, 'original_mapping': old,
                                            'resolution': result['resolution'], 'reason': reason,
                                            'pending_review_outcome': 'CLOSED_BY_UNMAPPING' if not replacement and old.get('verification_status', 'BASELINE_REQUIRED') != 'VERIFIED' else None,
                                            'resolved_at': now, 'actor': 'internal-maintenance',
                                            'replacement_mapping_id': result['replacement_mapping_id'],
                                            'replacement_relationship': ({key: replacement[key] for key in ('model_key', 'ifc_global_id', 'itemit_item_id', 'display_name')} if replacement else None), 'result': result}
            nested_archive = history_v2(archive_data)
            if old_raw.get('schema_version') == 2:
                nested_archive['mapping_snapshot'] = old_raw
            transaction.create(archive_ref, nested_archive if os.getenv('FOBE_SCHEMA_V2_WRITES', '').lower() in {'1', 'true', 'yes'} else archive_data)
            if old_global_owner and old_global_owner.exists and (not new_assignment or old_global.id != new_assignment.id): transaction.delete(old_global)
            if replacement:
                new_lifecycle = uuid.uuid4().hex
                reservation = {'mapping_id': target.id, 'model_key': replacement['model_key'], 'itemit_item_id': replacement['itemit_item_id'], 'lifecycle_id': new_lifecycle}
                if not new_owner or not new_owner.exists: transaction.create(new_assignment, reservation)
                else: transaction.set(new_assignment, reservation)
                new_data = {**replacement, 'mapping_id': target.id, 'document_id': target.id,
                            'mapping_lifecycle_id': new_lifecycle,
                            'mapping_status': 'CONFIRMED', 'is_mapped': True, 'created_at': now, 'updated_at': now,
                            'verification_version': 0, 'verification_status': 'VERIFIED', 'last_verified_at': now.isoformat(),
                            'verification_history': [], 'resolution_history_id': archive_ref.id}
                replacement_data = to_v2(new_data) if os.getenv('FOBE_SCHEMA_V2_WRITES', '').lower() in {'1', 'true', 'yes'} else new_data
                if target.id == ref.id: transaction.set(ref, replacement_data)
                else: transaction.delete(ref); transaction.create(target, replacement_data)
            else:
                transaction.delete(ref)
            return result

        try:
            return resolve(self.client.transaction())
        except (MappingNotFound, StaleVerification, ResolutionNotEligible, MappingAlreadyExists, MappingAssetAssigned):
            raise
        except Exception as error:
            raise MappingStoreUnavailable('Firestore could not resolve mapping; no partial change was applied') from error

    def delete(self, model_key: str, ifc_global_id: str) -> None:
        """Hard-delete an active mapping so its IFC element can be remapped."""
        from firebase_admin import firestore

        ref = self._doc(model_key, ifc_global_id)

        @firestore.transactional
        def delete_if_mutable(transaction):
            snapshot = self._transaction_snapshot(transaction, ref)
            if not snapshot or not snapshot.exists:
                raise MappingNotFound()
            transaction.delete(ref)

        try:
            delete_if_mutable(self.client.transaction())
        except MappingNotFound:
            raise
        except Exception as error:
            raise MappingStoreUnavailable("Firestore could not delete the mapping") from error
