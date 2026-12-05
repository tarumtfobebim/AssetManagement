# Fragment viewer: isolated manual acceptance

Use a temporary IFC database, copied IFC sources and copied fragments with SQLite mode enabled only in the isolated backend and frontend. Use an isolated gateway; do not alter the live Node-RED flow or production files.

1. Refresh and open each model. Confirm its metadata and binary requests use the same IFC revision and the metadata's immutable fragment version. Verify the visible unverified-association warning.
2. Replace only one copied fragment, refresh and return to Model View. Confirm the active model reloads; check camera and selection where the selected GlobalId still exists. Switch models while a download is pending and confirm an older response cannot replace the newer selection.
3. Change only a copied IFC source, leaving its fragment unchanged. Confirm the viewer blocks that model with the stale-geometry warning. Remove a copied fragment and confirm the unavailable warning identifies any older stale snapshot without displaying it.
4. Inject a binary failure and a fragment parse failure. Confirm the viewer blocks the model and mapping actions and recovers after a valid refresh.
5. Check element selection, highlight, locate, navigation and Building Overview resolution with known renderable elements. Confirm a failed lookup never focuses another element.
6. Check Refresh reports IFC, ItemIT and fragment outcomes independently, including source failure. Repeat a JSON-provider session and confirm it still uses static fragments.

Record actual outcomes. Passing these checks does not prove fragment geometry originated from the associated IFC file. Verify the eventual live gateway's metadata, binary forwarding, CORS and caching separately before cutover.

Fragment synchronization attempts are persisted in the IFC database. Current metadata fails closed while an attempt is running, partial, failed or interrupted; explicitly versioned historical snapshots remain accessible. An abruptly terminated process can remain recorded as running until the next lock-protected synchronization marks it interrupted. Validate the isolated failure and recovery scenarios through the viewer before cutover.

Each backend process starts with fragment availability unvalidated, even if the database contains an older successful attempt. Run a successful Asset Mapping Refresh after a backend restart before expecting current fragments in Model View. Test database write failures and recovery, and verify that the Model View Refresh button performs reads only. The process-local safety gate assumes one backend worker; multiple workers require a shared cross-process invalidation design before deployment.
