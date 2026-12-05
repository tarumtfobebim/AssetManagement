# FOBE Asset Management

FOBE-Assets is an FYP application connecting BIM/IFC elements to itemit assets. Staff can explore a building model, create confirmed mappings, review source changes and download a complete Excel asset report.

The system combines a Vite/Three.js IFC viewer, Python itemit synchronization to SQLite, FastAPI, Firestore, Node-RED, Cloudflare and GitHub Pages. Mapping identities use a model key and IFC GlobalId plus the itemit asset UUID.

`data/asset_sync.db` holds the ItemIT inventory, approved profile enrichment and synchronization history. In SQLite provider mode, `data/ifc_sync.db` stores revisioned IFC inventory and fragment associations; immutable fragment binaries live under `data/fragment-store/`. Firestore stores mapping relationships, verified snapshots, reservations and history. The JSON provider and static indexes remain available for compatibility.

Change Review covers mapped assets; confirmed mapping information uses the last verified snapshots until a user verifies a detected change. Refresh coordinates ItemIT, IFC, fragments and mapping comparison. Fragment conversion is a separate manual operation.

## Quick start (Windows)

Install Node.js, Python 3.11 or compatible, Git and Node-RED. From the repository root:

```powershell
npm ci
py -3.11 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r .\requirements.txt -r .\FOBE-API\requirements.txt
Copy-Item .\.env.example .\.env
```

Configure credentials and a synchronized local database as described in the setup guide. Start FastAPI and Node-RED, then run `npm run dev` and open `http://localhost:5173/AssetManagement/`. The API launcher defaults to `127.0.0.1:8001`; Vite proxies `/api` to Node-RED at `127.0.0.1:1880`.

- [Setup and deployment](docs/SETUP_AND_DEPLOYMENT.md)
- [Technical guide](docs/TECHNICAL_GUIDE.md)
- [User guide](docs/USER_GUIDE.md)

**Security:** write, refresh and resolution flags are off by default. The API does not authenticate individual users; flags are not access control. Do not expose maintenance routes publicly without explicit approval and an appropriate security boundary. Never commit `.env`, credentials, live databases or logs.

## Project structure

| Path | Purpose |
| --- | --- |
| `FOBE-API/` | FastAPI routes, SQLite IFC inventory, fragment delivery, mapping services and backend tests. |
| `api/`, `handlers/`, `storage/`, `main.py` | ItemIT client, synchronization handlers, local inventory and scheduler/controller support. |
| `frontend/` | Vite source, unit tests and isolated browser tests. |
| `scripts/` | Build, IFC extraction, startup, service-management and tunnel-watcher scripts. `generate_ifc_index.py` and `room_matching_experiment.py` are runtime dependencies. |
| `assets/`, root HTML, `wasm/`, `worker.mjs` | Versioned GitHub Pages deployment output. Rebuild only through `npm run build`. |
| `public/` | Frontend static inputs retained by the Pages build, including the WASM binary and worker. |
| `config/` | Trackable deployment configuration. Verify `backend.json` points to the approved gateway before staging it. |
| `docs/` | Handover guides plus retained manual-acceptance and validation evidence. |
| `data/`, `.env`, `ifc-source/`, `fragment-source/`, `logs/`, `outputs/` | Private or runtime-only resources; ignored and never deploy or commit them. |


`GET /rooms` resolves IFC model names against synchronized ItemIT location text. Ambiguous or missing associations restrict mapping; text matching does not prove physical room identity.
