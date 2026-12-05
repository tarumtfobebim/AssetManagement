"""Pure comparison of verified mapping snapshots against complete source reads.

Callers must establish source completeness before marking a source available.
This module never writes mappings or treats an unavailable source as deleted.
"""
from __future__ import annotations

from copy import deepcopy
import hashlib
import json
from typing import Any
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1])) if str(Path(__file__).resolve().parents[1]) not in sys.path else None
from storage.change_properties import differences, display_value, comparison_values, IFC_PROPERTIES, ITEMIT_PROPERTIES


def source_revision(latest: dict[str, Any]) -> str:
    encoded = json.dumps(latest, sort_keys=True, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
    return hashlib.sha256(encoded).hexdigest()


def compare_sources(verified: dict[str, Any] | None, latest: dict[str, Any],
                    available: dict[str, bool], previous_status: str | None = None,
                    previous_changes: list[dict] | None = None, restored_sources=None) -> dict[str, Any]:
    """Compare the two source snapshots without mutating the verified baseline.

    Each source is either a snapshot object or None (confirmed absent). A source
    is only considered absent when its caller explicitly marks it available.
    """
    sources = ("ifc", "itemit")
    # Keep both keys stable.  A temporarily unavailable source must not erase
    # a previously detected change on the other source.
    current = {source: deepcopy(latest.get(source)) if available.get(source, False) else None for source in sources}
    unavailable = [source for source in sources if not available.get(source, False)]
    if not verified or any(source not in verified for source in sources):
        # A legacy relationship cannot claim a property modification without a
        # trusted baseline.  It can, however, still report a reliably absent
        # source when the complete source is available.
        deleted = [source for source in sources if available.get(source, False) and latest.get(source) is None]
        if len(deleted) == 2:
            status = 'BOTH_DELETED'
        elif deleted:
            status = f'{deleted[0].upper()}_DELETED'
        elif unavailable:
            status = 'UNABLE_TO_VERIFY'
        else:
            status = 'BASELINE_REQUIRED'
        return {"status": status, "unavailable": unavailable, "latest": current, "changes": []}

    changes = []
    missing = []
    for source in sources:
        if not available.get(source, False):
            continue
        before = verified[source]
        after = current[source]
        if after is None:
            missing.append(source)
            changes.append({"source": source, "field": None, "type": "DELETED", "previous": deepcopy(before), "latest": None})
        elif before is None:
            changes.append({"source": source, "field": None, "type": "RESTORED", "previous": None, "latest": deepcopy(after)})
        else:
            for field, values in sorted(differences(source, before, after).items()):
                changes.append({"source": source, "field": field, "type": "MODIFIED", "previous": deepcopy(display_value(field, values["previous"])), "latest": deepcopy(display_value(field, values["latest"]))})
            # Missing fields are unknown, not a reversion. Keep previously
            # recorded monitored differences until both values are comparable.
            before_values, after_values = comparison_values(source, before), comparison_values(source, after)
            allowed = IFC_PROPERTIES if source == 'ifc' else ITEMIT_PROPERTIES
            for old in previous_changes or []:
                field = old.get('field')
                if old.get('source') == source and old.get('type') == 'MODIFIED' and field in allowed and (field not in before_values or field not in after_values):
                    changes.append(deepcopy(old))
    # Confirmed absence takes priority over ordinary modification.  An
    # unavailable source is intentionally absent from ``missing``.
    if len(missing) == 2:
        status = "BOTH_DELETED"
    elif missing:
        status = f"{missing[0].upper()}_DELETED"
    elif changes or previous_status in {"IFC_DELETED", "ITEMIT_DELETED", "BOTH_DELETED"} or restored_sources:
        status = "PENDING_VERIFICATION"
    elif unavailable:
        status = "PENDING_VERIFICATION" if previous_status == "PENDING_VERIFICATION" else "UNABLE_TO_VERIFY"
    elif previous_status == 'PENDING_VERIFICATION' and previous_changes is None:
        status = 'PENDING_VERIFICATION'  # no evidence about the prior review
    else:
        status = "VERIFIED"
    return {"status": status, "unavailable": unavailable, "latest": current, "changes": changes}
