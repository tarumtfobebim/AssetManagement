"""Revision-pinned adapter for the existing backend IFC store contract."""
from contextvars import ContextVar
import sqlite3
from ifc_index_store import IfcIndexError, normalise_ifc_element
from ifc_sync import IfcInventory, IfcSyncError

request_revision = ContextVar('ifc_request_revision', default=None)
UNAVAILABLE_REVISION = object()


class SqliteIfcProvider:
    def __init__(self, inventory=None):
        self.inventory = inventory or IfcInventory()

    def active_revision(self):
        try:
            if not self.inventory.path.is_file(): raise IfcSyncError('uninitialized')
            revision = self.inventory.active_revision()
            if not revision: raise IfcSyncError('uninitialized')
            return revision
        except (sqlite3.Error, OSError, IfcSyncError) as error:
            raise IfcIndexError('IFC inventory unavailable') from error

    def revision(self):
        revision = request_revision.get()
        if revision is UNAVAILABLE_REVISION:
            raise IfcIndexError('IFC inventory unavailable')
        return revision or self.active_revision()

    def records(self):
        revision = self.revision()
        try:
            return [normalise_ifc_element(element) for model in self.inventory.models(revision)
                    for element in self.inventory.index(model['model_key'], revision)['elements']]
        except (IfcSyncError, sqlite3.Error, OSError) as error:
            raise IfcIndexError('IFC inventory unavailable') from error

    def get(self, model_key, ifc_global_id):
        try:
            row = self.inventory.element(model_key, ifc_global_id, self.revision())
            return normalise_ifc_element(row) if row else None
        except (IfcSyncError, sqlite3.Error, OSError) as error:
            raise IfcIndexError('IFC inventory unavailable') from error

    def fresh_model_records(self, model_key):
        try:
            return [normalise_ifc_element(element) for element in self.inventory.index(model_key, self.revision())['elements']]
        except (IfcSyncError, sqlite3.Error, OSError) as error:
            raise IfcIndexError('IFC inventory unavailable') from error

    def resolve_mapping_identity(self, model_key, ifc_global_id):
        if model_key != 'building':
            return (model_key, ifc_global_id) if self.get(model_key, ifc_global_id) else None
        matches = [row for row in self.records() if row['model_key'] != 'building' and row['ifc_global_id'] == ifc_global_id]
        return (matches[0]['model_key'], ifc_global_id) if len(matches) == 1 else None
