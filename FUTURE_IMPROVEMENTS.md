# Future Improvements

This file captures improvements that are intentionally deferred so they can be
picked up later without losing the reasoning behind them.

## Live Movement

- Expand the station-focused live search outward from the selected station
  across neighboring segments until real trains are found.
- Only fall back to deterministic simulated local trains if that expanded
  station-neighborhood search still returns no live trains.
- Improve station-focused train positioning accuracy beyond the current
  fixed-segment interpolation model.
- Add a stronger branch-aware routing model for live movement across the full
  Metropolitan network.
- Consider showing a small arrivals list per focused station:
  train id, destination, direction, and minutes to station.

## Map UX

- Revisit zoom/pan with a more robust implementation instead of the removed
  custom SVG interaction layer.
- Make curated station labels zoom-aware as well, not just operational stop
  labels.
- Improve right-edge and dense-cluster readability further if the fixed framing
  still feels cramped.

## History and Data Quality

- Replace the current MVP editorial history copy with citation-backed historical
  content.
- Separate sourced facts, authored summaries, and provenance metadata in the
  historical data model.

## Ops and Platform

- Add a proper migration framework for Postgres-backed schema evolution.
- Add observability around live TfL fetch success/failure, station arrival
  counts, and fallback usage.
