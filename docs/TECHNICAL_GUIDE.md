# Technical guide

## Architecture

The browser uses FastAPI through Node-RED; GitHub Pages reaches the gateway through Cloudflare. `main.py`, `api/`, `handlers/` and `storage/` synchronize ItemIT items, locations, collections and bulk profiles into `data/asset_sync.db`. Public additional profile fields are explicitly allowlisted. Retrieval failures retain previously successful enrichment and are reported independently.

IfcOpenShell extracts discovered `ifc-source/*.ifc` into the revisioned `data/ifc_sync.db`. Filename stems are model keys; GlobalIds identify elements. FastAPI supplies the active revision and revision-pinned model inventory. Original IFC files are not renderable viewer resources: manually generated `fragment-source/*.frag` files are snapshotted into the content-addressed `data/fragment-store/`, with immutable revision associations in `ifc_sync.db`. SQLite is the IFC inventory provider; the former static IFC and fragment bundles are retired. The former `unmapped_change_monitor.db` is historical; unmapped Change Review is retired and the database is not a required runtime inventory.

Fragment synchronization never converts IFC to fragments. Hashes and matching filenames validate bytes, not that geometry was generated from a particular IFC. Associations are marked unverified; missing or stale geometry is not silently presented as current. A backend restart requires successful fragment validation in that process; run one FastAPI worker. Old fragment versions remain available by revision and version.

## Hybrid relational and JSON storage

SQLite uses relational columns for stable identities, joins and lifecycle relationships: ItemIT UUIDs, collection memberships, IFC model/version rows, IFC GlobalIds, revision membership, fragment associations and synchronization state. Those columns enforce uniqueness and foreign-key relationships and support the inventory, mapping and revision lookups without parsing JSON.

`ifc_elements.element_json` is a deliberately normalized IFC display projection, not a raw IFC copy. It retains the complete element payload required by the existing revision-pinned API, viewer, mapping review and reports, including flexible allowlisted display properties that do not justify one column each. The five monitored IFC fields are read from that projection so comparison semantics, meaningful null values and historical API responses remain stable. Unchanged source-model hashes reuse the existing model version and its elements; only changed models add a new immutable version. Historical versions remain because verified mappings, revision comparison and fragment provenance must be reproducible.

Complete upstream responses are stored only when a feature requires them. ItemIT inventory data remains the synchronized source record, while profile enrichment stores a minimized, explicitly allowlisted structural projection before it is exposed to the client. This avoids retaining comments, attachments, location coordinates, contact-like data and other unused upstream fields. Public responses apply a second allowlist. New fields must demonstrate an active consumer and a data-minimization review before storage; meaningful `null`, `false` and `0` values are preserved rather than discarded.

`frontend/` contains source and tests. Root Pages HTML, `assets/`, `wasm/` and `worker.mjs` are deployment outputs. The SQLite Pages build obtains IFC inventory and fragments from the backend rather than copying their static bundles. `config/backend.json` is public runtime configuration, not a secret store. The tunnel watcher can publish its URL; Node-RED and Cloudflare are separately managed.

## Mapping and review

Firestore collections `ifc_item_mappings`, `ifc_item_mapping_assignments` and `ifc_item_mapping_history` hold mappings, global `a2_` item reservations, verified snapshots and history. Each IFC `(modelKey, GlobalId)` and each ItemIT UUID can have one active mapping. Building Overview must resolve a GlobalId to a unique room model. `GET /rooms` compares model names against synchronized ItemIT location text; ambiguity, missing data and conflicts restrict mapping. Textual compatibility does not prove physical location.

Single mapping confirms one pair; batch confirmation submits sequentially, retaining earlier successes if a later submission fails. Display-name edits preserve identities and snapshots. Unmapping archives the relationship and releases its reservation. Confirmed views use verified properties; mapped Change Review compares the latest trusted inventory with that baseline. Review later preserves it; explicit successful verification advances it. Deletion, restoration and unavailable sources are distinct; an unavailable source is not evidence of deletion. Unmapped assets do not have Change Review entries. Existing baseline and revision protections remain in effect.

## Coordinated refresh and API

Manual **Retrieve all data** and the weekly scheduler use the same backend coordinator. Its independent outcomes cover ItemIT inventory and profiles, IFC extraction, fragment snapshots and mapping comparison. A source failure retains the last successful data; overall success requires all required stages. Scheduled occurrence state is persisted in `asset_sync.db`, with up to six attempts and bounded exponential backoff. The ItemIT lock and success marker prevent overlapping or redundant scheduled ItemIT requests; stale lock ownership is recovered only when provably stale. Interrupted controller work is recovered without treating an incomplete run as successful. The next actual Monday 04:00 Asia/Kuala_Lumpur execution remains pending observation.

The gateway forwards `/api/rooms`, `/api/assets`, mapping and refresh routes, `/api/ifc/revisions/active`, `/api/ifc/revisions/{revision}/models/{model_key}`, `/api/ifc/sync-status`, and each model's `/fragment/metadata` and `/fragment?version=...` routes. Preserve encoded paths, queries, response statuses, `X-IFC-Revision`, binary bytes, `Content-Type`, `ETag` and `Cache-Control`. Reports also need binary-safe forwarding and `Content-Disposition`. Mapping writes in SQLite mode require a matching `X-IFC-Revision`. POST `/mappings/display-name` updates only the custom name.

API feature flags are not authentication or authorization. Public reads and enabled write routes require a separately verified security boundary; do not assume the proxy authenticates callers. CORS controls browser access and does not protect the API from other clients. Restrict approved origins and expose headers needed by browsers; the currently observed gateway wildcard policy needs review.

## Reports, maintenance and tests

CSV and Excel retain mapping status and verified snapshot semantics; additional live properties are distinguished from verified source data. Normal refresh does not require JSON publication. See the setup guide for backups, rollout and rollback. Never reset Firestore or SQLite merely to test.

### Firestore mapping connectivity troubleshooting

Before changing credentials or mapping data, confirm that the configured
service-account file exists, its project matches `FOBE_FIREBASE_PROJECT_ID`,
and `FIRESTORE_EMULATOR_HOST` is not set for production. Never print a
credential value or private-key data. For mapping timeouts, perform one
bounded, read-only token refresh and Firestore list read; check DNS and
TCP/TLS reachability for `oauth2.googleapis.com` and
`firestore.googleapis.com`, the system clock, and process proxy variables.

An inherited stale local proxy can block Google authentication even when
direct HTTPS works. The API launcher preserves ordinary proxy settings but
adds the two Google hosts to `NO_PROXY`; do not remove a required corporate
proxy globally. After a launcher change, restart only the FOBE API, make
concurrent read-only mapping requests, inspect logs for Firebase default-app
initialization errors, and then validate mappings and CSV/XLSX exports. Do
not attempt Firestore writes while diagnosing credentials, permissions, or
network failures.

Use `python -m pytest tests FOBE-API/tests` with isolated data, `npm test` and, when available, Firestore emulator tests with `FOBE_RUN_FIRESTORE_EMULATOR=1` and a demo project. Browser lifecycle tests require their documented isolated fixtures. Test production frontend output in a separate directory with the SQLite inventory provider; do not overwrite deployed assets during validation. Personal local activation and gateway checks do not constitute faculty workstation deployment acceptance.
