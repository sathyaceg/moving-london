# Moving London

Moving London is a public map-first experience focused on the Metropolitan line.
The frontend is a Next.js app using a custom SVG geographic map renderer. The
backend is a FastAPI service with seeded historical content and live or
simulated train movement.

## Workspace layout

- `apps/web`: Next.js frontend
- `apps/api`: FastAPI backend

## Local development

### Rollback

This workspace is not currently a git repository. Before the MapLibre
migration, the frontend was snapshotted to:

`web-map-snapshot-before-maplibre.zip`

If you need to revert to the pre-MapLibre frontend quickly, restore the
archived `apps/web` directory from that snapshot.

### Short commands

From the repo root:

```bash
make api-install
make api-dev
make web-install
make web-dev
make api-test
make web-build
```

### API

```bash
cd apps/api
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
uvicorn app.main:app --reload
```

### Web

```bash
cd apps/web
npm install
npm run dev
```

Set `NEXT_PUBLIC_API_BASE_URL=http://127.0.0.1:8000/api/v1` in
`apps/web/.env.local`.

To enable live TfL-backed movement, set these in `apps/api/.env` or Railway:

```bash
TFL_USE_LIVE=true
TFL_APP_KEY=your_app_key
MOVEMENT_CACHE_TTL_SECONDS=8
```

When live mode is enabled, the backend uses two different data sources:

- **live remote source**: TfL arrivals, queried with `app_key`
- **local operational network source**:
  `apps/api/data/metropolitan_route_snapshot.json`

This distinction is intentional. Arrivals are allowed to be live and remote,
but the Metropolitan route graph is kept locally so route adjacency, branch
structure, tests, and station-focused train placement still work when outbound
TfL route-sequence requests are unavailable, rate-limited, or blocked in the
execution environment.

Current behavior:

- local station IDs are resolved through
  `apps/api/data/metropolitan_stop_point_map.json` before the backend calls TfL
  arrivals
- the backend prefers the local route snapshot for deterministic operational
  topology
- live TfL arrivals are layered onto that topology when `TFL_USE_LIVE=true`
- if TfL explicitly reports a train on a segment that does not touch the
  focused station, that prediction is dropped instead of being forced onto a
  fallback segment
- if live arrivals are unavailable for a focused station, the backend falls
  back to deterministic local simulation for that station
- train animation uses per-segment travel-time estimates derived from adjacent
  station coordinates rather than one fixed global segment duration

The stop-point mapping file is built from TfL `GET /Line/metropolitan/StopPoints`
and stores the canonical TfL arrivals stop-point ID for each local station
record. This is critical because some local/operational IDs, such as hub-style
IDs, are not the correct IDs to use directly against the TfL arrivals endpoint.

The current UI behavior is station-focused:

- no trains are shown by default
- clicking a station loads arrivals for that station only
- one station is focused at a time
- rendered train count in the footer and arrivals panel is taken from the same
  rendered train set used on the map

## Railway deployment

- Deploy `apps/web` as one service with `npm install && npm run build`
- Deploy `apps/api` as one service with `pip install -r requirements.txt`
- Attach Railway Postgres to the API service and set `DATABASE_URL`
- For the frontend service, set `NEXT_PUBLIC_API_BASE_URL` to the public Railway
  URL of the API service plus `/api/v1`

The backend defaults to SQLite for local development and switches to Postgres
when `DATABASE_URL` is provided.

For Railway or any other deployed environment, assume:

- arrival data depends on external TfL availability and valid credentials
- route topology does not depend on live TfL availability because the app ships
  with a local Metropolitan network snapshot

## Remaining Scope

- Live mode is now wired through TfL arrivals plus inferred train positions,
  but it is not exact vehicle GPS and still needs accuracy tuning.
- No protected admin auth or editorial UI exists yet.
- No write/admin API routes are implemented yet.
- No formal migration system is set up for Postgres. The backend seeds data on
  startup and uses SQLite locally unless `DATABASE_URL` is provided.
- No Redis, queue, worker service, or ingestion pipeline exists yet.
- No media asset pipeline or object storage integration exists yet.
- Historical coverage is limited to a seeded Metropolitan line MVP dataset.
- No observability stack or deployment automation has been added beyond
  Dockerfiles, env examples, and local verification.
