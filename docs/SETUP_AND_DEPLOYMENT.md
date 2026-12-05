# Setup and deployment

## Windows installation

Install Git, Node.js/npm, Python 3.11 or compatible, Node-RED and cloudflared. Obtain authorized itemit and Firebase access; the Firebase service-account JSON belongs outside the checkout. From the repository root:

```powershell
npm ci
py -3.11 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r .\requirements.txt -r .\FOBE-API\requirements.txt
Copy-Item .\.env.example .\.env
```

Edit `.env` locally and keep it private. Set `ITEMIT_API_KEY`, `ITEMIT_USER_ID`, `ITEMIT_USER_TOKEN`, `ITEMIT_WORKSPACE_ID`, `FOBE_FIREBASE_PROJECT_ID` and `FOBE_FIREBASE_CREDENTIALS` as needed. `ITEMIT_BASE_URL`, rate and cache settings are optional; consult `.env.example`. `FOBE_ASSET_DB` defaults to `data/asset_sync.db`; `data/unmapped_change_monitor.db` is historical and is not required by mapped Change Review. Use only authorized data and do not copy credentials into Git or frontend configuration.

The synchronizer creates its SQLite database on an authorized initial run: `.\.venv\Scripts\python.exe .\main.py`. It contacts itemit and writes local data; do not run it against production during testing. `ITEMIT_COLLECTION_SYNC_APPLY` controls applying collection membership changes.

## Local application

Start FastAPI with `.\.venv\Scripts\python.exe .\FOBE-API\scripts\start_api.py`. `FOBE_API_HOST` and `FOBE_API_PORT` default to `127.0.0.1` and `8001`; set `FOBE_API_PORT=8000` in the root `.env` for personal development. Start the separately maintained Node-RED flow, normally on port `1880`, and make its upstream port match FastAPI. Verify `/health` directly and `/api/health` through Node-RED. Then run `npm run dev` and open `/AssetManagement/`; Asset Mapping is `/AssetManagement/asset-mapping.html`.

These are personal development defaults, not proof of the FOBE workstation's configuration. On the deployment workstation, confirm the FastAPI and Node-RED ports, upstream forwarding, proxy-server authentication and CORS, and Cloudflare ingress and tunnel-log ownership with the teammate responsible for those components. Do not assume the external proxy authenticates users.

Vite uses `FOBE_NODE_RED_TARGET` when set, otherwise `http://127.0.0.1:1880`. Production uses the public HTTPS `/api` endpoint in `config/backend.json`, which is not a secret store. The normal application does not require a maintenance gateway or verification token.

`FOBE_ENABLE_MAPPING_WRITES`, `FOBE_MANUAL_REFRESH_ENABLED` and `FOBE_MANUAL_RESOLUTION_ENABLED` default to false. Refresh additionally requires the first two flags; unlink/remap require the first and third. Enable only in an appropriately protected environment. These flags do not authenticate users. The current public asset, mapping and report fields may contain institutional information; obtain approval and restrict access before publication.

Other settings include `FOBE_IFC_INDEX_DIR` (index used for lookup), `FOBE_MANUAL_SYNC_TIMEOUT_SECONDS` (default 1800), `FOBE_MAPPING_ACTOR` (audit label, not an authenticated user), and `FOBE_SCHEMA_V2_WRITES` (default false). `ITEMIT_REQUESTS_PER_MINUTE` and the three `ITEMIT_*_CACHE_TTL_SECONDS` settings control synchronization rate and caches. `FIRESTORE_EMULATOR_HOST` is for isolated emulator tests only. Runtime backend configuration is public; do not put credentials in `VITE_` variables or `config/backend.json`.

### Environment variable inventory

The example uses safe defaults and comments out optional paths and deployment-only credentials. Required means required for the stated operation, not for every application process. None of the following is obsolete unless explicitly described as legacy.

| Variable | Consumer and purpose | Default and requirement |
| --- | --- | --- |
| `ITEMIT_API_KEY`, `ITEMIT_USER_ID`, `ITEMIT_USER_TOKEN`, `ITEMIT_WORKSPACE_ID` | `api/itemit_client.py`, `ItemitClient.__init__`: request credentials | No default; required for itemit synchronization. |
| `ITEMIT_BASE_URL` | `ItemitClient.__init__`: API endpoint | `https://api.itemit.com/v1`; optional. |
| `ITEMIT_REQUESTS_PER_MINUTE` | `ItemitClient.__init__`: request budget | `70`; optional. |
| `ITEMIT_ITEM_CACHE_TTL_SECONDS` | `ItemitClient.__init__`: item cache lifetime | `1800`; optional. |
| `ITEMIT_COLLECTION_CACHE_TTL_SECONDS` | `ItemitClient.__init__`: collection cache lifetime | `1800`; optional. |
| `ITEMIT_LOCATION_CACHE_TTL_SECONDS` | `ItemitClient.__init__`: location cache lifetime | `3600`; optional. |
| `ITEMIT_COLLECTION_SYNC_APPLY` | root `main.py`, `main`: apply membership synchronization | `false`; optional. |
| `FOBE_FIREBASE_PROJECT_ID` | `firestore_mapping_store.py`, `FirestoreMappingStore.client`: project selection | Unset; set for the intended project, and required as a `demo-` project for the emulator. |
| `FOBE_FIREBASE_CREDENTIALS` | `FirestoreMappingStore.client`: service-account JSON path | Unset; optional when Google application-default credentials are configured. |
| `FIRESTORE_EMULATOR_HOST` | `FirestoreMappingStore.client` and `mapping_integrity_audit.py`: isolated emulator | Unset; optional, restricted to loopback and a `demo-` project. |
| `FOBE_ENABLE_MAPPING_WRITES` | `FOBE-API/main.py`, `require_mapping_writes_enabled`: mapping/review access gate | `false`; optional, not authentication. |
| `FOBE_MANUAL_REFRESH_ENABLED` | `require_refresh_access`: enable manual refresh | `false`; optional; mapping writes must also be enabled. |
| `FOBE_MANUAL_RESOLUTION_ENABLED` | `require_resolution_access`: enable unlink/remap | `false`; optional; mapping writes must also be enabled. |
| `FOBE_SCHEMA_V2_WRITES` | `FirestoreMappingStore.create` and `resolve_mapping`: nested v2 writes | `false`; optional; legacy and v2 reads remain supported. |
| `FOBE_MAPPING_ACTOR` | `main.py`, `mapping_actor`: audit label | `local-unverified`; optional and not an authenticated identity. |
| `FOBE_MANUAL_SYNC_TIMEOUT_SECONDS` | `refresh_jobs.py`, `RefreshJobs._run`: synchronization/wait timeout | `1800`; optional. |
| `FOBE_ASSET_DB` | `main.py` module initialization and `scripts/start_api.py`, `main`: SQLite inventory path | `<repository>/data/asset_sync.db`; optional. |
| `IFC_SOURCE_DIR` | `scripts/generate_ifc_index.py`: IFC source directory | `<repository>/ifc-source`; optional override. |
| `IFC_INDEX_OUTPUT_DIR` | `scripts/generate_ifc_index.py`: candidate output directory | `<repository>/.ifc-index-candidate`; optional override. |
| `FOBE_API_HOST`, `FOBE_API_PORT` | `FOBE-API/scripts/start_api.py`: Windows API bind address and port | `127.0.0.1`, `8001`; set `8000` for local development. |
| `FOBE_NODE_RED_TARGET` | `vite.config.js`: local `/api` proxy target | `http://127.0.0.1:1880`; optional and development-only. |
| `GITHUB_TOKEN`, `REPO_OWNER`, `REPO_NAME` | `scripts/watch-tunnel.cjs`, `start`: publish runtime config | Unset; required for watcher GitHub publication. |
| `GITHUB_BRANCH` | watcher `start`: target branch | `main`; optional. |
| `TUNNEL_LOG_PATH` | watcher `start`: tunnel log path | `logs/tunnel.log`, resolved from repository root; optional. |
| `GITHUB_PAGES_ORIGIN` | watcher `start` / `validateTunnel`: optional CORS-origin validation | Unset; optional. |
| `VITE_API_BASE_URL` | watcher `updateEnvApiBaseUrl`: writes a legacy local URL after tunnel validation | Unset; optional legacy watcher output. The current production resolver does **not** read it; it uses `config/backend.json`. Never put secrets in it. |

Vite's built-in `DEV` and `BASE_URL` are supplied by Vite; they are not user-configured `.env.example` entries. Firebase/Google SDK application-default credential configuration, such as `GOOGLE_APPLICATION_CREDENTIALS`, is managed by the SDK rather than read directly by the application. `mapping_schema.py`, change comparison and `excel_reports.py` do not directly read environment variables. Test-only options such as `FOBE_RUN_FIRESTORE_EMULATOR`, `FOBE_RUN_LIFECYCLE_E2E`, `FOBE_BROWSER_STATIC_DIR`, `FOBE_TEST_CHROMIUM` and `FOBE_UI_REFERENCE_DIR` are documented by their tests and are not deployment configuration.

## Node-RED and Excel

The active flow is external to this repository. Forward the methods, path and query string for the FastAPI endpoints listed in the technical guide; preserve request bodies and upstream status and content headers. For `/api/mapped-assets.csv`, forward `report` and `format`, and configure the HTTP Request node to return a **binary buffer** (`ret: "bin"`). Pass the buffer unchanged to HTTP Response with `Content-Type` and `Content-Disposition`. For cross-origin requests expose `Content-Disposition`, allow `Content-Type` and the necessary methods, and restrict allowed origins to the approved frontend. CORS is not authentication. Inspect existing HTTP In nodes before importing a flow; avoid duplicate active routes.

## IFC and Pages

IFC synchronization reads the configured source directory into SQLite. Fragment conversion remains manual; place corresponding fragments in the fragment source directory. The Pages frontend retrieves inventory and fragments through the backend. The build retains WASM and worker resources and preserves `config/backend.json`; use the `/AssetManagement/` base path. A filename or hash alone does not prove geometric correspondence.

## Scheduled tasks and recovery

The `FOBE Asset Management` controller supervises FastAPI and the tunnel watcher. It schedules the coordinated refresh for Monday 04:00 Asia/Kuala_Lumpur and catches up missed occurrences. The backend runs ItemIT inventory and profiles, IFC synchronization, fragment snapshotting and mapping comparison. Completion requires all stages; occurrence state is durable, retries are bounded to six with backoff, and successful ItemIT data is reused when safe. `scripts\sync_now.bat` requests a coordinated manual refresh. The next actual weekly execution remains pending observation.

The ItemIT synchronization lock and guard serialize runs. Stale recovery requires a provably dead or replaced process identity; unknown ownership fails closed. Never remove an active or uncertain lock. Preserve all source files, fragment snapshots, Firestore records and local databases.

Before upgrades or rollback, stop the controller and all writers after active refreshes finish. Back up `asset_sync.db` and `ifc_sync.db` with the SQLite backup API, together with `.env`, the fragment store and Firestore backup under access-controlled storage. Confirm backup integrity and revision association. Restore matching backups only while writers are stopped; restoration discards later database changes and must be coordinated with Firestore and fragment snapshots. Do not reset historical monitoring data during an ordinary upgrade.

## Troubleshooting

- Connection refused or 502: check FastAPI's port, Node-RED upstream and tunnel health.
- Mapping or refresh unavailable: check feature flags, capability endpoints and forwarding; do not mistake cached reload for synchronization.
- IFC bundle unavailable: check all five files and manifest hashes; do not infer deletion.
- Invalid Excel: ensure only the intended route is active and Node-RED forwards a binary buffer; compare direct API, Node-RED and Vite responses.
- Firestore/SQLite 503: check authorized credentials and database paths. Never place secrets in browser code.
- Node child-process `EPERM` during tests: use a permitted local environment.

# Windows single-task startup (implementation under validation)

The `FOBE Asset Management` startup task is designed to run `scripts\start_all.bat` in the foreground. It was observed running on the personal development computer; this does not confirm installation or acceptance on the FOBE workstation. Its controller supervises the existing FastAPI launcher and tunnel watcher; Node-RED and Cloudflare remain the teammate's responsibility. The controller uses Monday 04:00 Asia/Kuala_Lumpur and records the complete coordinated workflow by due occurrence. A successful manual ItemIT run after the due time can satisfy its ItemIT stage, while IFC, fragments and comparison still run. It does not use seven days after the last run. The existing ItemIT lock remains in use; `run_sync.cmd` is a standalone compatibility launcher, not the coordinated scheduler. No new scheduling environment variables are required.

The deployment branch also supplies `scripts\install_startup_task.bat`, which directly registers an ONLOGON task and is not a preview. The separate `FOBE-API\scripts\install_sync_task.ps1` registers a weekly task; do not run it alongside the controller schedule without first resolving duplicate ownership. Neither script was executed during the merge.

Preview only, without changing Task Scheduler:

```powershell
.\scripts\install_startup_task.ps1
```

Before installation, export the existing `FOBE API Server` and `FOBE Asset Synchronization` tasks using Task Scheduler and identify the existing watcher launcher. Obtain explicit approval before disabling or replacing them. The installer refuses to apply while either named old task remains enabled. Account credentials are requested interactively by Windows; do not put a password in a script. An authorized account must be able to run at startup without interactive login and access the repository, `.venv`, Node.js, Firebase credentials, SQLite, the teammate's tunnel log and network. The dry-run does not verify these permissions.

After the old services and watcher are safely retired and migration is explicitly approved, installation is requested with `scripts\install_startup_task.ps1 -Apply`. `-Replace` additionally permits replacing the new task. The installer does not migrate, disable, stop or remove old services. To roll back, stop the new controller with `scripts\stop_all.bat`, disable the new task, and restore or re-enable the previously exported tasks and identified watcher launcher. Confirm an active synchronization is complete before changing process ownership.

Manual commands: `scripts\start_all.bat` runs the controller in the foreground; `scripts\check_services.bat` reports status; `scripts\stop_all.bat` requests shutdown; and `scripts\sync_now.bat` requests the coordinated backend refresh. These commands are operational: do not run them against a live installation until migration is approved. The stop request waits while the synchronization lock exists; investigate uncertain or stale locks rather than removing them by age.

The controller uses Windows job ownership for API and watcher descendants. Manual refresh synchronization is configured to break away from that job, so controller failure does not forcibly terminate that synchronization. Service-manager and child supervisor output logs use bounded rotation. Isolated Windows tests cover manual-refresh and standalone synchronization shutdown, controller crash and recovery, and SQLite integrity. Installer safeguards and a manual rollback sequence have been simulated with mocked task definitions. The actual startup account, migration and desktop restart still require controlled deployment acceptance; the runbook is manual and does not automatically restore task settings on failure.

### Future migration and rollback commands

These commands are a procedure to review, not an instruction to execute now. Do not execute migration until controlled acceptance on the target account is approved and its access to every required dependency is verified. Run PowerShell as an administrator on the target computer. Export definitions to a protected backup directory; an XML export does not preserve a stored account password.

```powershell
$backupDir = Join-Path $env:USERPROFILE 'FOBE-task-backup'
New-Item -ItemType Directory -Path $backupDir -Force | Out-Null
Export-ScheduledTask -TaskName 'FOBE API Server' | Set-Content -Encoding UTF8 (Join-Path $backupDir 'api.xml')
Export-ScheduledTask -TaskName 'FOBE Asset Synchronization' | Set-Content -Encoding UTF8 (Join-Path $backupDir 'sync.xml')
Get-ScheduledTask -TaskName 'FOBE API Server','FOBE Asset Synchronization' | Format-List *
Get-ScheduledTaskInfo -TaskName 'FOBE API Server','FOBE Asset Synchronization'
.\scripts\install_startup_task.ps1
```

Inspect the sync lock and wait for any manual or scheduled sync to finish. Identify the watcher launcher and its owner; stop only the verified old watcher and API after separate migration approval. Do not stop Node-RED or Cloudflare. Once their current processes are safely retired, disable the two old triggers and install the new task:

```powershell
Disable-ScheduledTask -TaskName 'FOBE API Server'
Disable-ScheduledTask -TaskName 'FOBE Asset Synchronization'
.\scripts\install_startup_task.ps1 -Apply
Start-ScheduledTask -TaskName 'FOBE Asset Management'
.\scripts\check_services.bat
```

If validation fails, request controller shutdown and wait for it to finish any active synchronization before disabling the new task. Then re-enable the still-preserved old tasks and restore the identified watcher launcher. Do not stop an active synchronizer or blindly terminate a Python or Node process.

```powershell
.\scripts\stop_all.bat
Get-ScheduledTaskInfo -TaskName 'FOBE Asset Management'
Disable-ScheduledTask -TaskName 'FOBE Asset Management'
Enable-ScheduledTask -TaskName 'FOBE API Server'
Enable-ScheduledTask -TaskName 'FOBE Asset Synchronization'
Start-ScheduledTask -TaskName 'FOBE API Server'
```

After rollback, verify the restored synchronization task's actual trigger against the exported definition; do not assume its frequency. If the old tasks were removed, use the exported XML with `Register-ScheduledTask` and supply the original authorized account and password interactively; validate its principal before enabling it. No automatic script in this project stops the legacy watcher because its ownership and restart method must be verified on the target computer.

The controller submits the scheduled occurrence to the running FastAPI refresh coordinator, which passes `--scheduled-due <ISO-8601-time>` to the ItemIT synchronizer. After acquiring the existing sync lock, `main.py` reads the completed-run marker again before contacting itemit. If a manual run already satisfied that occurrence, it exits **76** without contacting itemit or recording another success. Existing meanings remain 0 (completed), 75 (busy or uncertain lock), and 1 (failed). Ordinary manual runs do not use the scheduled-occurrence check. The controller rechecks history after every outcome.


Before controlled deployment acceptance, verify: the authorized account can run without login and access Python, Node.js, `.env`, Firebase credentials, SQLite and logs; `TUNNEL_LOG_PATH` points to the teammate's current Cloudflare log; identify and retire the existing watcher launcher only with approval; confirm Node-RED and FastAPI upstream ports; ensure only one GitHub endpoint publisher exists; export the existing task definitions; rehearse the documented manual rollback; and verify service health and the weekly schedule after a desktop restart. An XML task export does not contain saved account passwords.


Forward Node-RED `GET /api/rooms` to FastAPI `GET /rooms`. Room associations are computed from the current IFC model inventory and synchronized ItemIT location values; missing or ambiguous matches block mapping. Deploy `scripts/room_matching_experiment.py` with the backend because the resolver imports it at runtime. Verify gateway routing with the teammate before deployment.

## SQLite IFC and fragment configuration

SQLite is the application inventory provider. Optionally configure `IFC_SOURCE_DIR`, `FOBE_IFC_SYNC_DB`, `FOBE_FRAGMENT_SOURCE_DIR` and `FOBE_FRAGMENT_STORE_DIR`; defaults are `ifc-source/`, `data/ifc_sync.db`, `fragment-source/` and `data/fragment-store/`. Use forward slashes in Windows `.env` paths to avoid escape interpretation. Associate each manually converted `.frag` with the same IFC filename stem. Do not copy preview databases to production.

The gateway must forward revision inventory and fragment metadata/binary routes, queries, response headers and `X-IFC-Revision`; see the technical guide. Local direct and gateway checks do not establish faculty workstation readiness. Keep a single FastAPI worker and validate model rendering, retrieval and failure recovery on the target machine before cutover. IFC-to-fragment conversion is manual, and hashes do not prove geometric correspondence.
