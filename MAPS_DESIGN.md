# Maps Design

This file tracks the staged Mercator-map work on the `maps-design` branch.
The existing SVG experience on `/` remains the production path unless a stage
is explicitly promoted.

## Goals

- Keep the current `/` UI intact while iterating on a safer map renderer path.
- Use a real Web Mercator map as the geographic base.
- Keep Tube line placement as accurate as possible.
- Allow station and train presentation to simplify for readability, including
  kid-friendly motion later, without weakening API-driven truth.

## Stage Status

### Stage 1: Mercator Base

- Status: implemented
- Route: `/mercator`
- Scope:
  - standalone MapLibre route
  - real basemap
  - no station or train overlays required
- Key implementation notes:
  - route is client-only
  - MapLibre is dynamically imported in the component
  - resize stabilization is handled after mount and via `ResizeObserver`

### Stage 2: Metropolitan Line Overlay

- Status: implemented
- Route: `/mercator`
- Scope:
  - fetch the existing Metropolitan line payload from the current API
  - render the operational path geometry as GeoJSON over the Mercator map
  - fit the map to the operational line bounds
- Key implementation notes:
  - line truth comes from the existing `getLine()` API call
  - overlay uses `operational_paths`, not the older hand-shaped SVG geometry
  - branch accuracy is prioritized over station density

### Stage 3: Station Layers

- Status: implemented
- Route: `/mercator`
- Scope:
  - render operational stops and curated history stations as separate layers
  - keep label density controlled by labeling curated stations only
- Key implementation notes:
  - operational stops come from `line.operational_stations`
  - curated history stations come from the existing `getStations()` API call
  - operational stops are quieter network dots
  - curated stations are larger, distinct, and labeled

## Current Rules

- Backend API remains the source of truth.
- Renderer work on `/mercator` must not break `/`.
- Operational line geometry should stay geographically faithful.
- Station and train visuals may simplify later for comprehension.

### Stage 4: Station Interaction

- Status: implemented
- Route: `/mercator`
- Scope:
  - click operational and curated stations on the Mercator map
  - reuse the existing station detail and station arrivals APIs
  - show focused-state feedback and a side panel
- Key implementation notes:
  - all station clicks load arrivals
  - curated station clicks also load history detail
  - focused station is highlighted on the map with a dedicated overlay source
  - map interaction is still isolated to `/mercator`

### Stage 5: Train Markers

- Status: implemented
- Route: `/mercator`
- Scope:
  - show API-driven trains for the currently focused station
  - highlight the adjacent focused segments for those trains
  - keep the train count intentionally small and readable
- Key implementation notes:
  - train markers are derived from the existing station arrivals API
  - focused train overlays are separate map sources/layers from station layers
  - backend now ranks live trains by station-graph distance and returns only a
    small focused subset (`max 3`) to keep presentation readable
  - trains no longer need to be on a segment that directly touches the focused
    station; they only need to be among the closest usable live trains

## Next Planned Stages

### Stage 6: Motion

- Animate focused train markers smoothly between arrivals refreshes.
- Keep the motion API-driven but visually simplified where needed.
