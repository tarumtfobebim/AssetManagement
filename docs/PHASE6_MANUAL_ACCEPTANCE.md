# Phase 6: remaining manual acceptance

Testing was stopped at the user's request. Preserve production configuration and use only an isolated SQLite provider, copied IFC sources, synthetic ItemIT data, Firestore emulator, and a representative gateway. Do not use live mapping or ItemIT records for these checks.

## Outstanding checks

- Repeat the final two-session viewer run through its second IFC revision activation and confirm Model View reloads the complete new revision while preserving the active model. The run was interrupted; no result is recorded for it.
- In Building Overview, select a renderable element that resolves uniquely to one room model and follow its own mapping action into Asset Mapping. Confirm that an unresolved element has no mapping action; do not substitute a different element after a failed selection.
- In each of the five models, manually confirm the picked element's GlobalId, correct model, visible highlight, camera focus, and appropriate navigation. The isolated automated viewer run previously passed selection, lookup, focus and highlighting for all five and navigation for the four room models; it did not prove that fragment geometry matches the current IFC source revision.
- Confirm the partial-retrieval and comparison-failure warnings and recovery messages are understandable to a user, and that pending changes and verified snapshots remain intact. Isolated automated injection checks previously passed; production gateway behavior was not tested.
- Verify the applicable revision and CORS headers, encoded model paths and binary report forwarding on the eventual deployment gateway, without modifying live routes during acceptance preparation. No live Node-RED or Cloudflare behavior has been validated by the representative proxy.

CSV is supported through the API; the current interface provides an Excel export button and no CSV download control. Do not add one solely for acceptance. An isolated browser-fetch CSV check and an actual Excel browser download were previously validated.

## Safety and handover

The former `data/ifc_sync.preview.db` was an inspection artifact, not the configured production database, and was removed during cleanup. Faculty deployment still requires coordinated cutover and validation. Successful fragment loading or picking does not prove that fragment geometry corresponds to an IFC revision.

Do not mark Phase 6 complete solely on the basis of the checks above. Record the actual outcome and evidence for every outstanding item before deciding whether to begin Phase 7.
