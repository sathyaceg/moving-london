# Kid-Friendly Train Motion Re-Architecture

## Why Re-Architecture

The current system is geographically accurate, but motion is not consistently perceptible for kids/toddlers. We need to preserve API truth while making movement obvious, legible, and emotionally engaging.

## Product Goal

Make train movement visibly understandable for young children within 2-3 seconds of looking at the map, without breaking direction/order truth from live data.

## Core Principle

Use a dual-layer model:

- **Truth layer**: API-driven positions, times, segments (authoritative).
- **Presentation layer**: kid-friendly motion derived from truth, optimized for perception.

Truth stays correct. Presentation can be simplified and visually amplified.

## Proposed Architecture

## 1. Data Layers

1. **Truth Layer**
- Poll arrivals/state at fixed interval (e.g. 5-6s).
- Keep stable identifiers per train and segment.
- Keep timestamps and freshness metadata.

2. **Presentation Layer**
- Maintain continuous render-time state (position, velocity, animation phase).
- Interpolate between truth snapshots at 30-60fps.
- Apply bounded visual amplification when movement is too subtle.

## 2. Motion Engine (Frontend Service)

Create a dedicated `trainMotionEngine` with responsibilities:

- Snapshot ingestion from API.
- Segment-matched interpolation using normalized progress (`0..1`) on segment geometry.
- State machine transitions:
  - `approaching`
  - `at_station`
  - `departing`
- Perception guards:
  - minimum visible px/sec
  - max exaggeration factor cap
  - smooth easing (no jumps)
- Graceful stale-data behavior (fade/hold/remove).

## 3. Renderer (MapLibre)

Split rendering into dedicated layers/components:

- `trainRenderer`: icons, halo, pulse, optional trail.
- `focusRenderer`: hero train emphasis.
- `labelRenderer`: minimal text, avoid clutter.

Renderer should be stateless relative to truth; it consumes presentation state only.

## 4. Focus Controller

Add `focusController` to choose 1-3 “hero” trains for kid mode:

- Prioritize trains relevant to focused station.
- Prefer trains with clear directional story (approaching/departing).
- Keep count intentionally low for cognitive simplicity.

## 5. Modes

Introduce explicit UI modes:

- **Kid Mode** (default for this effort)
  - Larger icons
  - Fewer trains (1-3)
  - Strong motion cues (trail/pulse)
  - Reduced text/noise
- **Expert Mode**
  - Existing dense/technical display behavior

## Required Contract Additions (Backend/API)

Add fields needed for stable animation:

- `segment_id` (stable across polls)
- `segment_progress` (normalized position along segment)
- `prediction_timestamp` / freshness
- confidence/quality signal (optional but useful)

If progress cannot be provided directly, frontend computes from start/end + time-to-station but backend-provided progress is preferred.

## Visual Language for Kids

- High contrast icons with clear silhouette.
- Motion first, text second.
- Arrival pulse at station.
- Directional cues via short trail/ghosts.
- Minimal labels and no crowded overlays.

## Implementation Plan (Phased)

## Phase 0: Foundation

- Add mode switch (`Kid Mode` / `Expert Mode`).
- Introduce presentation-state store separate from API state.
- Keep current `/mercator` route and current APIs functional.

## Phase 1: Motion Engine MVP

- Implement `trainMotionEngine` with interpolation between polls.
- Add frame loop (`requestAnimationFrame`) and state machine skeleton.
- Render one hero train with smooth motion.

## Phase 2: Perception Rules

- Add minimum visible-speed guard.
- Add bounded exaggeration for tiny live movement.
- Add stale-data behavior and transition smoothing.

## Phase 3: Kid-Centric Rendering

- Hero icon + halo + trail + station pulse.
- Cap to 1-3 trains.
- Reduce label density and panel complexity.

## Phase 4: API Tightening

- Add/consume `segment_progress` and stable IDs.
- Remove fallback heuristics where backend truth is now explicit.

## Phase 5: Validation

- Manual kid-visibility review sessions.
- Telemetry: time-to-first-noticeable-motion, dropped-frame rate, jitter events.

## Acceptance Criteria

1. In Kid Mode, at least one train shows clearly perceptible continuous motion at all times when data exists.
2. Movement direction remains consistent with truth layer.
3. No hard position jumps during normal polling updates.
4. Maximum visible trains in Kid Mode is capped (default 3).
5. If data is stale/missing, UI degrades gracefully (hold/fade/message), not jitter.

## Risks and Mitigations

1. **Risk**: Over-amplification distorts trust.
- **Mitigation**: hard cap exaggeration; preserve ordering and direction.

2. **Risk**: Performance issues on low-end devices.
- **Mitigation**: throttle FPS, cap animated objects, simplify effects.

3. **Risk**: Backend contract churn.
- **Mitigation**: additive fields first, keep compatibility path until stable.

## Suggested File/Module Structure

- `apps/web/lib/motion/trainMotionEngine.ts`
- `apps/web/lib/motion/trainStateMachine.ts`
- `apps/web/lib/motion/focusController.ts`
- `apps/web/components/mercator/TrainRenderer.ts`
- `apps/web/components/mercator/KidModeToggle.tsx`

## Notes for Next Session

- Start with Phase 0 + Phase 1 in `/mercator`.
- Keep current Stage 1-5 behavior behind Expert Mode fallback.
- Update `MAPS_DESIGN.md` once Phase 1 lands.
