# Phase 9: deferred personal acceptance

Use isolated sources and test mappings. Record actual outcomes; no case is marked passed.

- Change each monitored IFC and ItemIT field; confirm previous and latest values and explicit verification.
- Confirm classification-only changes do not create a property review while eligibility and classification display remain enforced.
- Check null, empty and whitespace-only descriptions, meaningful text and case changes, serial and location values, and boolean/numeric type changes.
- Check collection ordering, duplicates, addition, removal, renaming, legacy name-only snapshots and incomplete retrieval.
- Test A to B to C to A, partial reversion, stale verification, failed synchronization and unavailable sources.
- Verify snapshots and pending reviews survive until explicit verification, including missing historical fields and restored/deleted sources.
- Compare JSON and SQLite providers and check Detected Changes CSV/XLSX against mapped review.
- Add isolated Firestore transactional and browser coverage for these scenarios when resources permit; retain Phase 6 and Phase 7 acceptance checklists.
