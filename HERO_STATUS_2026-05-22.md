# Hero Map Status (2026-05-22)

- Hero page currently combines Metropolitan + Central.
- Central behavior has been moved toward strict/raw rendering, but parity issues remain between API snapshots and UI rendering.
- Metropolitan can return simulated trains; UI handling for simulated mode still needs explicit unconditional rendering.
- Direction/segment consistency logic has been patched multiple times; needs one clean consolidation pass.

## Next recommended steps

1. Render all trains unconditionally when `arrivals.mode == "simulated"`.
2. For `live`, keep minimal filtering and avoid UI-side direction rewrites.
3. Add a tiny debug strip in panel: raw count, rendered count, rendered vehicle IDs.
4. Re-test Leyton and Baker Street with fixed snapshot logging.
