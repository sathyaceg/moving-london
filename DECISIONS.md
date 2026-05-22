# Design Decisions

This file records the current design and implementation decisions for
`moving-london`. It should be updated whenever the architecture, data model,
runtime behavior, or major product assumptions change.

## Product Shape

- The product is a public London rail map focused on the **Metropolitan line**.
- The primary interaction is **map first, history second**:
  users see train movement on a geographic map and open historical content by
  selecting stations.
- The historical layer is currently **station-led** rather than train-led or
  segment-led.

## Frontend

- Frontend stack: **Next.js + TypeScript**.
- The current map renderer is a **custom SVG geographic board**.
- A first MapLibre migration was attempted and then reverted.
- Reason:
  the first migration did not initialize reliably in the current app/runtime,
  so the working SVG renderer remains the production path until a smaller,
  staged migration is ready.
- Some labels are intentionally hidden to reduce central-London clutter.
- A station chip selector below the map exists as a fallback interaction layer
  for dense station clusters.
- The map now renders **all operational Metropolitan stops** as a faint network
  layer, while keeping only curated stations as clickable history anchors.
- The base rail drawing now uses TfL **operational branch polylines** rather
  than the curated history-station chain.
- Train markers are now rendered as oriented carriage-style icons rather than
  plain dots, using the next stop to derive heading.
- When a station is focused, the map now highlights only the active segments
  implied by the visible trains so the movement scope is legible without
  relying on subtle train markers alone.
- Active segment highlighting now uses the exact backend-resolved placement
  segment for each train, not a frontend guess derived from `currentLocation`
  text.
- The focused map view now prioritizes recognition over strict visual realism:
  it shows only a small number of station-relevant trains, enlarges them, dims
  the rest of the network, and uses simpler movement wording such as
  `Coming to ...` and `Leaving for ...`.

## Backend

- Backend stack: **FastAPI**.
- Deployment shape: separate frontend service + separate Python API service +
  Postgres on Railway.
- Local development defaults to SQLite unless `DATABASE_URL` is provided.
- The backend owns all public data contracts used by the frontend.

## Data Model

- There are currently two different station concepts:
  - **operational live network**: used for live movement inference
  - **curated history stations**: used for editorial/history content in
    `seed_data.py`
- There is now a third explicit identity layer for live integrations:
  - **TfL stop-point mapping**: local station ID -> canonical TfL arrivals
    stop-point ID
- This separation is intentional and should remain.
- The frontend now reflects that separation visually:
  operational stops provide network density, curated stations provide history
  interactions.
- The curated history dataset in `seed_data.py` is incomplete and currently
  contains hand-authored editorial text that still needs citation-backed
  revision.
- The canonical mapping file lives at
  `apps/api/data/metropolitan_stop_point_map.json`.
- The mapping is sourced from TfL `/Line/metropolitan/StopPoints`, stored
  locally, and used at runtime instead of discovering stop IDs on each click.
- The mapping is not enough on its own for live route-sequence parsing, because
  TfL can mix hub-style IDs and station NaPTAN IDs within the same
  `Route/Sequence/all` payload.

## Live Train Movement

- Train movement endpoint:
  `/api/v1/lines/metropolitan/movement`
- The endpoint keeps the same frontend contract whether movement is simulated or
  live.
- Response includes:
  - `mode`
  - `generated_at`
  - `trains`

### Simulated Mode

- Simulated mode remains the fallback when live TfL data is unavailable.
- Simulation is deterministic and lightweight.

### Live Mode

- Live mode is enabled with:
  - `TFL_USE_LIVE=true`
  - `TFL_APP_KEY=...`
- `TFL_APP_ID` is **not** used.
- Live mode uses TfL official arrivals data plus route-sequence data.
- Train positions are **inferred**, not exact GPS coordinates.

### Live Routing Decisions

- The backend separates **live arrivals** from **operational route topology**.
- Live arrivals may come from TfL when enabled and available.
- Operational route topology is intentionally available locally through
  `apps/api/data/metropolitan_route_snapshot.json`.
- Live arrival lookups resolve local station IDs through the local stop-point
  mapping before calling TfL, and TfL prediction IDs are resolved back into
  local operational IDs before segment placement.
- Live route-sequence parsing now resolves stop IDs in two stages:
  - first by explicit local stop-point mapping
  - then by normalized station name against the route payload's station list
- Reason:
  TfL `Route/Sequence/all` can use inconsistent identifiers within one branch
  (for example hub IDs in the station list and NaPTAN IDs in stop sequences).
- Reason:
  the Metropolitan line has multiple branches and cannot be modeled as one
  simple station chain.
- Reason for the local snapshot:
  external route-sequence fetches are not reliable enough to be a hard runtime
  dependency for local development, test stability, or sandboxed execution.
- The backend uses:
  - full stop IDs and branch sequences from the local snapshot as the
    deterministic base graph
  - canonical TfL stop-point IDs from the local stop-point mapping for live
    arrival requests
  - live TfL route-sequence data only as an optional enrichment/fallback source
  - `currentLocation` from arrivals when available
  - sequence-based fallback segment inference when `currentLocation` is missing
- Explicit TfL `currentLocation` data now wins over local inference:
  if TfL says a train is on a segment that does not touch the focused station,
  that prediction is dropped instead of being forced onto a fallback segment.
- Current live movement queries poll Metropolitan stops for arrivals and infer
  positions between real station pairs on top of the local operational graph.
- A dedicated debug endpoint exists for station arrivals:
  `/api/v1/debug/stations/{station_id}/arrivals`
- Purpose:
  expose mapped stop IDs, live fetch success/failure, live prediction counts,
  adjacent segment counts, and final fallback mode when debugging station-level
  movement issues.

### Live Movement Limits

- Current live positioning is still approximate.
- It does **not** yet use:
  - exact vehicle GPS
  - a full timetable engine
  - a polished branch state machine
- Position interpolation now uses a per-segment travel-time estimate derived
  from the actual adjacent station coordinates, not one generic global segment
  duration.
- This is good enough for a live-feeling map, but not yet precise enough for
  high-fidelity operational playback.

## Station-Focused Interaction

- The UI no longer depends on globally loading trains by default.
- Trains are now primarily loaded through **station arrivals** when the user
  clicks a station.
- Only one station is focused at a time.
- This reduces visual ambiguity and matches the product intent better than a
  sparse always-on global train layer.
- Focused-station trains are now chosen as the **closest usable live trains**
  on the station graph, rather than requiring every visible train to sit on a
  segment that directly touches the selected station.
- The backend ranks candidate live trains by graph distance from the focused
  station and then by `timeToStation`, with a visible cap of `3`.
- Reason:
  strict adjacency removed too many valid live trains at dense or branching
  stations such as Wembley Park and Great Portland Street.
- Station-focused train counts in the UI now use the same rendered train set as
  the map markers and arrivals panel, so the visible count and displayed count
  stay aligned.
- The UI intentionally caps visible focused-station trains to a small set so
  the motion remains readable, while the backend still remains API-driven.
- If live TfL arrivals are missing for a selected station, the backend now
  returns a deterministic station-local simulated fallback instead of showing no
  movement.
- The station-arrivals debug endpoint now exposes accepted and rejected live
  predictions, including rejection reasons such as `outside_station_window`,
  `duplicate_vehicle_id`, `unknown_next_station`, `unresolved_segment`, and
  `beyond_visible_limit`.

## Caching and Performance

- Live movement responses are cached in memory on the API service.
- Current default movement cache TTL: `8` seconds.
- Route-sequence metadata is also cached in memory.
- Reason:
  reduce TfL API pressure and keep the map responsive without introducing Redis
  in v1.

## Security and Ops

- Public map is read-only.
- Database credentials stay server-side.
- No public write APIs exist.
- No admin UI exists yet.
- No Redis, worker queue, or background ingestion service exists yet.
- Dockerfiles exist for both frontend and backend.

## Historical Content

- Historical content is currently seeded in code.
- This content is **not yet authoritative** and should not be treated as
  publication-ready.
- Next content-quality step:
  separate sourced facts from authored summaries and add provenance/citation
  fields.

## Known Deviations From Original Plan

- Original plan assumed a cleaner, more complete historical dataset; current
  history content is MVP-quality only.
- Original plan started with curated simulated movement; the project now also
  supports inferred live TfL-backed movement.

## Remaining Important Gaps

- Citation-backed history content is not done yet.
- Full editorial/admin workflow is not implemented.
- The live movement model still needs accuracy tuning.
- The map does not yet render the full operational station network as clickable
  UI stations.
- No migration framework is set up for durable Postgres schema management.
