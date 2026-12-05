"""Presentation categories; never changes relationship or reservation state."""
from storage.change_properties import meaningful_mapped_changes


def requires_review(mapping):
    statuses = (mapping.get('verification_status'), mapping.get('review_status'))
    snapshots = mapping.get('verified_snapshots') or {}
    return (any(value not in (None, 'VERIFIED') for value in statuses)
            or not any(statuses)
            or any(not isinstance(snapshots.get(source), dict) for source in ('ifc', 'itemit'))
            or bool(mapping.get('unavailable_sources') or mapping.get('restored_sources')
                    or mapping.get('room_issue') or mapping.get('eligibility_issue')
                    or meaningful_mapped_changes(mapping.get('detected_changes'))))
