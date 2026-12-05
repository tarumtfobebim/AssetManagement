# User guide

## Model View

Open the application and select a model. Use the camera controls to orbit, pan and zoom. Select an IFC element to see its original IFC name, type, model, GlobalId and mapping status. Confirmed elements show their saved mapping name and a link to the mapping. Building Overview elements can be mapped only when they resolve to one room-model element; ambiguous elements must be reviewed in the appropriate room model.

Mapping Results lists confirmed links. Search or use the category filter, and use **Locate in 3D** to find a mapped element. **Export Excel Report** downloads the complete register with summary, confirmed mappings, unmapped IFC elements, unmapped itemit assets and detected changes. Report availability depends on the backend and local access settings.

## Asset Mapping

Open Asset Mapping from Model View. Select an IFC element on the left and an itemit asset on the right; Mapping Review is in the centre. Use search and filters to narrow either list. In Single mode, check the two source cards and confirm the mapping. In Batch mode, select and assign eligible pairs before confirming. If an entry fails, earlier successful mappings remain saved and the failed and later entries remain for review; reload and check before retrying an uncertain network failure. A confirmed relationship can have its display name edited without changing either source name.

Use **Retrieve all data** to synchronize ItemIT and, in SQLite mode, the IFC inventory and fragment snapshots and check for changes. A refresh can wait for an already-running scheduled synchronization. Do not close the page until the result is shown. If source retrieval fails, follow the error and retry; an unavailable source is not proof of deletion.

Confirmed mappings show last verified source values. Change Review shows newer values until you explicitly verify them; unmapped inventory shows the latest available information.

Open **Change Review** to inspect detected changes. Expand a record to compare last verified and latest values. Verify changes after reviewing them. **Review later** leaves the change pending. A legacy mapping without a verified baseline is handled in Mapping Review by explicitly establishing its baseline. Deletion and availability warnings require attention; they do not automatically remove a relationship.

The review tracks IFC name, type, description, object type, tag and classification; for ItemIT it tracks name, serial, description, type, location, collections and archived status. Collection changes appear once, using collection names. Geometry and IFC property-set changes are not currently tracked.

To unmap a confirmed relationship, use its Mapping Review action, enter a reason and confirm. The system archives the relationship and retains the original source records. Eligible replacement actions are available where supported.

## Common messages

- **Source synchronization unavailable:** ask the administrator to check API connectivity and refresh settings; cached data alone is not a successful synchronization.
- **Source unavailable:** retry after connectivity or publication is restored; do not treat it as deleted.
- **Initial review required:** review current source values and establish the baseline explicitly.
- **Mapping conflict or stale review:** reload the current data and review again before acting.
- **Excel download failed:** ask the administrator to check FastAPI and binary-safe Node-RED forwarding.


Select an IFC element to see assets from its room. If its location is unknown or in a different room, update the itemit location or manage the existing mapping; mismatches cannot be verified. Existing mappings are not automatically removed.
