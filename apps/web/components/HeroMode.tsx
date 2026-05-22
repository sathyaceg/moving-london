"use client";

import { useEffect, useMemo, useRef, useState } from "react";
import type { Map as MapLibreMap, MapLayerMouseEvent, StyleSpecification } from "maplibre-gl";

import { getLine, getStation, getStationArrivals } from "../lib/api";
import { MotionFusion, type FusionTrain } from "../lib/motionFusion";
import type { Coordinate, Line, OperationalStop, StationArrivalTrain, StationDetail } from "../lib/types";

const INITIAL_CENTER: [number, number] = [-0.118, 51.509];
const INITIAL_ZOOM = 9.8;
const POLL_MS = 1000;
const TRAIN_ICON_ID = "hero-train-icon";

const LINE_SOURCE_ID = "hero-line-source";
const LINE_LAYER_ID = "hero-line-layer";
const STOP_SOURCE_ID = "hero-stop-source";
const STOP_LAYER_ID = "hero-stop-layer";
const FOCUSED_STOP_SOURCE_ID = "hero-focused-stop-source";
const FOCUSED_STOP_LAYER_ID = "hero-focused-stop-layer";
const TRAIN_SEGMENTS_SOURCE_ID = "hero-train-segments-source";
const TRAIN_SEGMENTS_LAYER_ID = "hero-train-segments-layer";
const TRAIN_TRAILS_SOURCE_ID = "hero-train-trails-source";
const TRAIN_TRAILS_LAYER_ID = "hero-train-trails-layer";
const TRAIN_SOURCE_ID = "hero-train-source";
const TRAIN_BODY_LAYER_ID = "hero-train-body-layer";
const TRAIN_ICON_LAYER_ID = "hero-train-icon-layer";
const TRAIN_LABELS_LAYER_ID = "hero-train-label-layer";
const LINE_IDS = ["metropolitan", "central"] as const;
const EMPTY_STOPS_BY_ID = new Map<string, OperationalStop>();

function envNumber(value: string | undefined, fallback: number) {
  if (!value) {
    return fallback;
  }
  const parsed = Number(value);
  return Number.isFinite(parsed) ? parsed : fallback;
}

const BASE_STYLE: StyleSpecification = {
  version: 8,
  name: "Hero Mode",
  glyphs: "https://demotiles.maplibre.org/font/{fontstack}/{range}.pbf",
  sources: {
    osm: {
      type: "raster",
      tiles: [
        "https://a.tile.openstreetmap.org/{z}/{x}/{y}.png",
        "https://b.tile.openstreetmap.org/{z}/{x}/{y}.png",
        "https://c.tile.openstreetmap.org/{z}/{x}/{y}.png",
      ],
      tileSize: 256,
      attribution:
        '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors',
    },
  },
  layers: [
    {
      id: "background",
      type: "background",
      paint: { "background-color": "#e7e0d2" },
    },
    {
      id: "osm",
      type: "raster",
      source: "osm",
      minzoom: 0,
      maxzoom: 19,
      paint: {
        "raster-opacity": 0.93,
        "raster-saturation": -0.22,
        "raster-contrast": 0.08,
      },
    },
  ],
};

export function HeroMode() {
  const containerRef = useRef<HTMLDivElement | null>(null);
  const mapRef = useRef<MapLibreMap | null>(null);
  const lineStopsByIdRef = useRef<Map<string, Map<string, OperationalStop>>>(new Map());
  const stopFeatureLookupRef = useRef<Map<string, { lineId: string; stop: OperationalStop }>>(
    new Map()
  );
  const fusionRef = useRef(
    new MotionFusion({
      max_meters_per_second: envNumber(process.env.NEXT_PUBLIC_HERO_MAX_METERS_PER_SECOND, 32),
      max_jump_meters: envNumber(process.env.NEXT_PUBLIC_HERO_MAX_JUMP_METERS, 1200),
      station_capture_seconds: envNumber(
        process.env.NEXT_PUBLIC_HERO_STATION_CAPTURE_SECONDS,
        30
      ),
      station_holdback_meters: envNumber(
        process.env.NEXT_PUBLIC_HERO_STATION_HOLDBACK_METERS,
        140
      ),
    })
  );
  const animationFrameRef = useRef<number | null>(null);
  const trailByTrainRef = useRef<Map<string, Array<[number, number]>>>(new Map());
  const fusedTrainsRef = useRef<FusionTrain[]>([]);
  const centralRawTrainsRef = useRef<StationArrivalTrain[]>([]);

  const [status, setStatus] = useState<"initializing" | "ready" | "failed">("initializing");
  const [errorMessage, setErrorMessage] = useState<string | null>(null);
  const [lineSummary, setLineSummary] = useState<string>("Loading Metropolitan + Central lines.");
  const [focusedStation, setFocusedStation] = useState<OperationalStop | null>(null);
  const [focusedLineId, setFocusedLineId] = useState<string | null>(null);
  const [arrivalsMode, setArrivalsMode] = useState<string>("n/a");
  const [lastUpdateMs, setLastUpdateMs] = useState<number | null>(null);
  const [rawCount, setRawCount] = useState<number>(0);
  const [renderCount, setRenderCount] = useState<number>(0);
  const [heldCount, setHeldCount] = useState<number>(0);
  const [stationDetail, setStationDetail] = useState<StationDetail | null>(null);
  const [stationDetailLoading, setStationDetailLoading] = useState<boolean>(false);
  const [stationDetailError, setStationDetailError] = useState<string | null>(null);

  const dataAgeSeconds = useMemo(
    () => (lastUpdateMs ? Math.max(0, Math.floor((Date.now() - lastUpdateMs) / 1000)) : null),
    [lastUpdateMs]
  );

  function lineGeoJson(lines: Array<{ lineId: string; line: Line }>) {
    return {
      type: "FeatureCollection" as const,
      features: lines.flatMap(({ lineId, line }) =>
        line.operational_paths.map((path, index) => ({
          type: "Feature" as const,
          properties: {
            line_id: lineId,
            line_name: line.name,
            line_color: line.color,
            segment_index: index,
          },
          geometry: {
            type: "LineString" as const,
            coordinates: path.map((point) => [point.longitude, point.latitude]),
          },
        }))
      ),
    };
  }

  function stopsGeoJson(lines: Array<{ lineId: string; line: Line }>) {
    return {
      type: "FeatureCollection" as const,
      features: lines.flatMap(({ lineId, line }) =>
        line.operational_stations.map((stop) => ({
          type: "Feature" as const,
          properties: {
            id: stop.id,
            name: stop.name,
            line_id: lineId,
            feature_key: `${lineId}:${stop.id}`,
          },
          geometry: { type: "Point" as const, coordinates: [stop.longitude, stop.latitude] },
        }))
      ),
    };
  }

  function focusedStopGeoJson(stop: OperationalStop | null, lineId: string | null) {
    return {
      type: "FeatureCollection" as const,
      features: stop
        ? [
            {
              type: "Feature" as const,
              properties: { id: stop.id, name: stop.name, line_id: lineId ?? "" },
              geometry: { type: "Point" as const, coordinates: [stop.longitude, stop.latitude] },
            },
          ]
        : [],
    };
  }

  function clearTrainLayers() {
    const map = mapRef.current;
    if (!map) {
      return;
    }
    const sourceIds = [TRAIN_SEGMENTS_SOURCE_ID, TRAIN_TRAILS_SOURCE_ID, TRAIN_SOURCE_ID] as const;
    for (const sourceId of sourceIds) {
      const source = map.getSource(sourceId) as import("maplibre-gl").GeoJSONSource | undefined;
      source?.setData({ type: "FeatureCollection", features: [] });
    }
  }

  function updateFocusedStopLayer(stop: OperationalStop | null, lineId: string | null) {
    const map = mapRef.current;
    if (!map) {
      return;
    }
    const source = map.getSource(FOCUSED_STOP_SOURCE_ID) as
      | import("maplibre-gl").GeoJSONSource
      | undefined;
    source?.setData(focusedStopGeoJson(stop, lineId));
  }

  function createFallbackTrainIcon() {
    const canvas = document.createElement("canvas");
    canvas.width = 80;
    canvas.height = 80;
    const context = canvas.getContext("2d");
    if (!context) {
      return null;
    }

    context.clearRect(0, 0, canvas.width, canvas.height);
    context.fillStyle = "#f7f2e8";
    context.strokeStyle = "#17304f";
    context.lineWidth = 4;
    context.beginPath();
    context.roundRect(22, 28, 36, 24, 8);
    context.fill();
    context.stroke();

    context.fillStyle = "#d4473b";
    context.beginPath();
    context.roundRect(22, 28, 36, 9, 8);
    context.fill();

    context.fillStyle = "#2d86de";
    context.beginPath();
    context.roundRect(26, 37, 8, 9, 2);
    context.roundRect(36, 37, 8, 9, 2);
    context.roundRect(46, 37, 8, 9, 2);
    context.fill();

    return context.getImageData(0, 0, canvas.width, canvas.height);
  }

  async function ensureTrainIcon(map: MapLibreMap) {
    if (map.hasImage(TRAIN_ICON_ID)) {
      return;
    }
    const fallback = createFallbackTrainIcon();
    if (fallback) {
      map.addImage(TRAIN_ICON_ID, fallback, { pixelRatio: 2 });
    }
  }

  function fitMapToLines(map: MapLibreMap, lines: Array<{ lineId: string; line: Line }>) {
    const points = lines.flatMap(({ line }) => line.operational_paths.flat());
    if (points.length === 0) {
      return;
    }
    let minLongitude = points[0].longitude;
    let maxLongitude = points[0].longitude;
    let minLatitude = points[0].latitude;
    let maxLatitude = points[0].latitude;
    for (const point of points) {
      minLongitude = Math.min(minLongitude, point.longitude);
      maxLongitude = Math.max(maxLongitude, point.longitude);
      minLatitude = Math.min(minLatitude, point.latitude);
      maxLatitude = Math.max(maxLatitude, point.latitude);
    }
    map.fitBounds(
      [
        [minLongitude, minLatitude],
        [maxLongitude, maxLatitude],
      ],
      {
        padding: { top: 42, right: 42, bottom: 42, left: 42 },
        duration: 0,
        maxZoom: 11.1,
      }
    );
  }

  function resolveStopByIdAnyLine(stopId: string) {
    for (const stopsById of lineStopsByIdRef.current.values()) {
      const stop = stopsById.get(stopId);
      if (stop) {
        return stop;
      }
    }
    return null;
  }

  function segmentCardinalDirection(train: { segment_start_id: string; segment_end_id: string }) {
    const start = resolveStopByIdAnyLine(train.segment_start_id);
    const end = resolveStopByIdAnyLine(train.segment_end_id);
    if (!start || !end || train.segment_start_id === train.segment_end_id) {
      return null;
    }
    const deltaLongitude = end.longitude - start.longitude;
    return deltaLongitude >= 0 ? "eastbound" : "westbound";
  }

  function segmentDirectionLabel(train: FusionTrain) {
    const cardinal = segmentCardinalDirection(train);
    if (!cardinal) {
      return train.display_direction;
    }
    return cardinal;
  }

  function updateTrail(fusedTrains: FusionTrain[]) {
    const seen = new Set<string>();
    for (const train of fusedTrains) {
      seen.add(train.id);
      const existing = trailByTrainRef.current.get(train.id) ?? [];
      const next = [...existing, [train.render_longitude, train.render_latitude] as [number, number]]
        .slice(-16);
      trailByTrainRef.current.set(train.id, next);
    }
    for (const id of Array.from(trailByTrainRef.current.keys())) {
      if (!seen.has(id)) {
        trailByTrainRef.current.delete(id);
      }
    }
  }

  function renderFusedTrainsFrame() {
    const map = mapRef.current;
    if (!map) {
      return;
    }
    const trainSource = map.getSource(TRAIN_SOURCE_ID) as import("maplibre-gl").GeoJSONSource | undefined;
    const trailSource = map.getSource(TRAIN_TRAILS_SOURCE_ID) as import("maplibre-gl").GeoJSONSource | undefined;
    const segmentSource = map.getSource(TRAIN_SEGMENTS_SOURCE_ID) as
      | import("maplibre-gl").GeoJSONSource
      | undefined;
    if (!trainSource || !trailSource || !segmentSource) {
      return;
    }

    const activeStopsById = focusedLineId
      ? lineStopsByIdRef.current.get(focusedLineId) ?? EMPTY_STOPS_BY_ID
      : EMPTY_STOPS_BY_ID;
    let fusedTrains: FusionTrain[] = [];
    if (focusedLineId === "central") {
      const centralFiltered = centralRawTrainsRef.current;
      fusedTrains = centralFiltered.map((train) => ({
        ...train,
        render_latitude:
          focusedStation &&
          train.next_station_id === focusedStation.id &&
          train.current_location.trim().toLowerCase().startsWith("at platform")
            ? focusedStation.latitude
            : train.latitude,
        render_longitude:
          focusedStation &&
          train.next_station_id === focusedStation.id &&
          train.current_location.trim().toLowerCase().startsWith("at platform")
            ? focusedStation.longitude
            : train.longitude,
        confidence: 1,
        stale: false,
        age_seconds: 0,
      }));
    } else {
      fusedTrains = fusionRef.current.render(Date.now(), activeStopsById);
    }
    fusedTrainsRef.current = fusedTrains;
    const staleCount =
      focusedLineId === "central" ? 0 : fusedTrains.filter((train) => train.stale).length;
    setHeldCount(staleCount);
    setRenderCount(Math.max(0, fusedTrains.length - staleCount));
    updateTrail(fusedTrains);

    const trainFeatures = fusedTrains.map((train) => ({
      type: "Feature" as const,
      properties: {
        id: train.id,
        vehicle_id: train.id,
        destination: train.destination_name,
        display_direction: train.display_direction,
        stale: train.stale ? 1 : 0,
        confidence: train.confidence,
      },
      geometry: {
        type: "Point" as const,
        coordinates: [train.render_longitude, train.render_latitude],
      },
    }));

    const segmentFeatures = fusedTrains
      .map((train) => {
        const start = activeStopsById.get(train.segment_start_id);
        const end = activeStopsById.get(train.segment_end_id);
        if (!start || !end || train.segment_start_id === train.segment_end_id) {
          return null;
        }
        return {
          type: "Feature" as const,
          properties: { id: train.id, stale: train.stale ? 1 : 0 },
          geometry: {
            type: "LineString" as const,
            coordinates: [
              [start.longitude, start.latitude],
              [end.longitude, end.latitude],
            ],
          },
        };
      })
      .filter((feature): feature is NonNullable<typeof feature> => Boolean(feature));

    const trailFeatures = Array.from(trailByTrainRef.current.entries())
      .filter(([, points]) => points.length > 1)
      .map(([id, points]) => ({
        type: "Feature" as const,
        properties: { id },
        geometry: {
          type: "LineString" as const,
          coordinates: points,
        },
      }));

    trainSource.setData({ type: "FeatureCollection", features: trainFeatures });
    segmentSource.setData({ type: "FeatureCollection", features: segmentFeatures });
    trailSource.setData({ type: "FeatureCollection", features: trailFeatures });
  }

  function startAnimation() {
    if (animationFrameRef.current !== null) {
      return;
    }
    const tick = () => {
      renderFusedTrainsFrame();
      animationFrameRef.current = window.requestAnimationFrame(tick);
    };
    animationFrameRef.current = window.requestAnimationFrame(tick);
  }

  function stopAnimation() {
    if (animationFrameRef.current !== null) {
      window.cancelAnimationFrame(animationFrameRef.current);
      animationFrameRef.current = null;
    }
  }

  async function refreshStation(station: OperationalStop, lineId: string) {
    try {
      const arrivals = await getStationArrivals(station.id, lineId);
      setArrivalsMode(arrivals.mode);
      setRawCount(arrivals.trains.length);
      setLastUpdateMs(Date.now());
      if (lineId === "central") {
        centralRawTrainsRef.current = arrivals.trains;
        fusionRef.current.clear();
      } else {
        centralRawTrainsRef.current = [];
        fusionRef.current.ingest(arrivals.trains, Date.now());
      }
      setErrorMessage(null);
    } catch (error) {
      setErrorMessage(error instanceof Error ? error.message : "Failed to load station arrivals");
    }
  }

  async function refreshStationDetail(station: OperationalStop, lineId: string) {
    if (lineId !== "metropolitan") {
      setStationDetail(null);
      setStationDetailLoading(false);
      setStationDetailError("London history is currently available for Metropolitan line only.");
      return;
    }
    try {
      setStationDetailLoading(true);
      const detail = await getStation(station.id);
      setStationDetail(detail);
      setStationDetailError(null);
    } catch (error) {
      setStationDetail(null);
      setStationDetailError(
        error instanceof Error ? error.message : "Failed to load station history"
      );
    } finally {
      setStationDetailLoading(false);
    }
  }

  async function loadAllLines(map = mapRef.current) {
    if (!map) {
      return;
    }
    try {
      const lines = await Promise.all(
        LINE_IDS.map(async (lineId) => ({
          lineId,
          line: await getLine(lineId),
        }))
      );
      lineStopsByIdRef.current = new Map(
        lines.map(({ lineId, line }) => [
          lineId,
          new Map(line.operational_stations.map((stop) => [stop.id, stop])),
        ])
      );
      stopFeatureLookupRef.current = new Map(
        lines.flatMap(({ lineId, line }) =>
          line.operational_stations.map((stop) => [`${lineId}:${stop.id}`, { lineId, stop }] as const)
        )
      );

      const lineSource = map.getSource(LINE_SOURCE_ID) as import("maplibre-gl").GeoJSONSource | undefined;
      const stopSource = map.getSource(STOP_SOURCE_ID) as import("maplibre-gl").GeoJSONSource | undefined;
      lineSource?.setData(lineGeoJson(lines));
      stopSource?.setData(stopsGeoJson(lines));
      fitMapToLines(map, lines);

      setFocusedStation(null);
      setFocusedLineId(null);
      setArrivalsMode("n/a");
      setRawCount(0);
      setRenderCount(0);
      setHeldCount(0);
      setLastUpdateMs(null);
      setStationDetail(null);
      setStationDetailError(null);
      trailByTrainRef.current.clear();
      fusionRef.current.clear();
      centralRawTrainsRef.current = [];
      clearTrainLayers();
      updateFocusedStopLayer(null, null);

      setLineSummary("Metropolitan + Central loaded. Click a station to view trains.");
      setErrorMessage(null);
    } catch (error) {
      setErrorMessage(error instanceof Error ? error.message : "Failed to load tube lines");
    }
  }

  useEffect(() => {
    if (!containerRef.current || mapRef.current) {
      return;
    }

    let cancelled = false;
    let resizeObserver: ResizeObserver | null = null;

    async function init() {
      try {
        const maplibregl = await import("maplibre-gl");
        if (cancelled || !containerRef.current) {
          return;
        }
        const map = new maplibregl.Map({
          container: containerRef.current,
          style: BASE_STYLE,
          center: INITIAL_CENTER,
          zoom: INITIAL_ZOOM,
          attributionControl: {},
        });
        mapRef.current = map;

        map.once("load", async () => {
          if (cancelled) {
            return;
          }
          try {
            await ensureTrainIcon(map);

            map.addSource(LINE_SOURCE_ID, {
              type: "geojson",
              data: lineGeoJson([]),
            });
            map.addLayer({
              id: LINE_LAYER_ID,
              type: "line",
              source: LINE_SOURCE_ID,
              layout: { "line-cap": "round", "line-join": "round" },
              paint: {
                "line-color": ["coalesce", ["get", "line_color"], "#7a2735"],
                "line-width": ["interpolate", ["linear"], ["zoom"], 8, 3.2, 12, 6.4],
              },
            });

            map.addSource(STOP_SOURCE_ID, {
              type: "geojson",
              data: stopsGeoJson([]),
            });
            map.addLayer({
              id: STOP_LAYER_ID,
              type: "circle",
              source: STOP_SOURCE_ID,
              paint: {
                "circle-radius": ["interpolate", ["linear"], ["zoom"], 8, 4.5, 12, 7],
                "circle-color": "#f4eee4",
                "circle-stroke-color": "#22384f",
                "circle-stroke-width": 1.8,
              },
            });

            map.addSource(FOCUSED_STOP_SOURCE_ID, {
              type: "geojson",
              data: focusedStopGeoJson(null, null),
            });
            map.addLayer({
              id: FOCUSED_STOP_LAYER_ID,
              type: "circle",
              source: FOCUSED_STOP_SOURCE_ID,
              paint: {
                "circle-radius": ["interpolate", ["linear"], ["zoom"], 8, 7, 12, 10],
                "circle-color": "#ffd26f",
                "circle-stroke-color": "#6f2330",
                "circle-stroke-width": 2.2,
              },
            });

            map.addSource(TRAIN_SEGMENTS_SOURCE_ID, {
              type: "geojson",
              data: { type: "FeatureCollection", features: [] },
            });
            map.addLayer({
              id: TRAIN_SEGMENTS_LAYER_ID,
              type: "line",
              source: TRAIN_SEGMENTS_SOURCE_ID,
              layout: { "line-cap": "round", "line-join": "round" },
              paint: {
                "line-color": "#ffd26f",
                "line-width": ["interpolate", ["linear"], ["zoom"], 8, 4.5, 12, 8],
                "line-opacity": 0.7,
              },
            });

            map.addSource(TRAIN_TRAILS_SOURCE_ID, {
              type: "geojson",
              data: { type: "FeatureCollection", features: [] },
            });
            map.addLayer({
              id: TRAIN_TRAILS_LAYER_ID,
              type: "line",
              source: TRAIN_TRAILS_SOURCE_ID,
              layout: { "line-cap": "round", "line-join": "round" },
              paint: {
                "line-color": "rgba(255, 210, 111, 0.55)",
                "line-width": ["interpolate", ["linear"], ["zoom"], 8, 2.6, 12, 5],
                "line-blur": 0.9,
              },
            });

            map.addSource(TRAIN_SOURCE_ID, {
              type: "geojson",
              data: { type: "FeatureCollection", features: [] },
            });
            map.addLayer({
              id: TRAIN_BODY_LAYER_ID,
              type: "circle",
              source: TRAIN_SOURCE_ID,
              paint: {
                "circle-radius": ["interpolate", ["linear"], ["zoom"], 8, 7.5, 12, 11],
                "circle-color": "#0e72cf",
                "circle-stroke-color": "#f9f5ea",
                "circle-stroke-width": 2.8,
              },
            });
            map.addLayer({
              id: TRAIN_ICON_LAYER_ID,
              type: "symbol",
              source: TRAIN_SOURCE_ID,
              layout: {
                "icon-image": TRAIN_ICON_ID,
                "icon-size": ["interpolate", ["linear"], ["zoom"], 8, 1.45, 12, 2.1],
                "icon-allow-overlap": true,
                "icon-ignore-placement": true,
              },
            });
            map.addLayer({
              id: TRAIN_LABELS_LAYER_ID,
              type: "symbol",
              source: TRAIN_SOURCE_ID,
              layout: {
                "text-field": [
                  "concat",
                  ["coalesce", ["get", "destination"], "Train"],
                  " • ",
                  ["coalesce", ["get", "vehicle_id"], "unknown"],
                ],
                "text-font": ["Noto Sans Regular"],
                "text-size": 12,
                "text-offset": [0, 2.2],
                "text-anchor": "top",
              },
              paint: {
                "text-color": "#4a241c",
                "text-halo-color": "rgba(255, 249, 238, 0.98)",
                "text-halo-width": 1.4,
              },
            });

            map.on("mouseenter", STOP_LAYER_ID, () => {
              map.getCanvas().style.cursor = "pointer";
            });
            map.on("mouseleave", STOP_LAYER_ID, () => {
              map.getCanvas().style.cursor = "";
            });
            map.on("click", STOP_LAYER_ID, (event: MapLayerMouseEvent) => {
              const feature = event.features?.[0];
              const stationId = feature?.properties?.id;
              const lineId = String(feature?.properties?.line_id ?? "");
              const featureKey = String(feature?.properties?.feature_key ?? "");
              if (!stationId || !lineId || !featureKey) {
                return;
              }
              const resolved = stopFeatureLookupRef.current.get(featureKey);
              if (!resolved) {
                return;
              }
              const stop = resolved.stop;
              setFocusedStation(stop);
              setFocusedLineId(lineId);
              trailByTrainRef.current.clear();
              fusionRef.current.clear();
              setStationDetail(null);
              setStationDetailError(null);
              updateFocusedStopLayer(stop, lineId);
              void refreshStation(stop, lineId);
              void refreshStationDetail(stop, lineId);
            });

            map.addControl(
              new maplibregl.NavigationControl({ visualizePitch: false }),
              "top-right"
            );
            setStatus("ready");
            void loadAllLines(map);
          } catch (error) {
            setStatus("failed");
            setErrorMessage(
              error instanceof Error ? error.message : "Failed to initialize hero mode"
            );
          }
        });

        resizeObserver = new ResizeObserver(() => map.resize());
        resizeObserver.observe(containerRef.current);
      } catch (error) {
        setStatus("failed");
        setErrorMessage(error instanceof Error ? error.message : "MapLibre failed to initialise");
      }
    }

    void init();

    return () => {
      cancelled = true;
      resizeObserver?.disconnect();
      stopAnimation();
      if (mapRef.current) {
        mapRef.current.remove();
        mapRef.current = null;
      }
    };
  }, []);

  useEffect(() => {
    if (!focusedStation || !focusedLineId) {
      stopAnimation();
      clearTrainLayers();
      return;
    }

    startAnimation();
    void refreshStation(focusedStation, focusedLineId);
    const timer = window.setInterval(() => {
      void refreshStation(focusedStation, focusedLineId);
    }, POLL_MS);
    return () => window.clearInterval(timer);
  }, [focusedStation, focusedLineId]);

  return (
    <section className="mercator-shell">
      <div className="mercator-header">
        <div>
          <p className="eyebrow">Hero Mode</p>
          <h1>Station All-Trains Motion</h1>
        </div>
        <p className="mercator-summary">
          Metropolitan and Central are shown together. Click a station to render all returned
          trains with velocity+ETA fusion and jump guardrails.
        </p>
      </div>

      <div className="mercator-layout">
        <div className="mercator-card">
          <div ref={containerRef} className="mercator-map" />
          <div className="mercator-overlay">
            <strong>
              {status === "ready"
                ? "Renderer ready"
                : status === "failed"
                  ? "Renderer failed"
                  : "Initializing renderer"}
            </strong>
            <span>{lineSummary}</span>
            {errorMessage ? <span className="mercator-error">{errorMessage}</span> : null}
          </div>
        </div>

        <aside className="mercator-panel">
          <p className="eyebrow">Focused Station</p>
          <h3>{focusedStation ? focusedStation.name : "Select a station"}</h3>
          {focusedLineId ? (
            <div className="mercator-panel__meta">
              <span>Line</span>
              <strong>{focusedLineId}</strong>
            </div>
          ) : null}
          {focusedLineId ? (
            <div className="mercator-panel__meta">
              <span>Mode</span>
              <strong>{focusedLineId === "central" ? "strict-raw" : "fused"}</strong>
            </div>
          ) : null}
          <p className="mercator-panel__summary">
            {focusedStation
              ? "Showing all trains for this station with fused motion interpolation."
              : "Click any operational stop on the map to start."}
          </p>
          <div className="mercator-panel__meta">
            <span>Arrivals mode</span>
            <strong>{arrivalsMode}</strong>
          </div>
          <div className="mercator-panel__meta">
            <span>Raw trains</span>
            <strong>{rawCount}</strong>
          </div>
          <div className="mercator-panel__meta">
            <span>Active rendered</span>
            <strong>{renderCount}</strong>
          </div>
          <div className="mercator-panel__meta">
            <span>Held stale</span>
            <strong>{heldCount}</strong>
          </div>
          <div className="mercator-panel__meta">
            <span>Data age</span>
            <strong>{dataAgeSeconds !== null ? `${dataAgeSeconds}s` : "n/a"}</strong>
          </div>

          {fusedTrainsRef.current.length > 0 ? (
            <div className="mercator-arrivals">
              {fusedTrainsRef.current.map((train) => (
                (() => {
                  const focusedStationId = focusedStation?.id ?? null;
                  const etaTargetName = focusedStation?.name ?? "selected station";
                  const segmentBound = segmentDirectionLabel(train);
                  const feedBound = (train.display_direction || "").toLowerCase();
                  const centralDirectionConflict =
                    focusedLineId === "central" &&
                    (feedBound === "eastbound" || feedBound === "westbound") &&
                    (segmentBound === "eastbound" || segmentBound === "westbound") &&
                    feedBound !== segmentBound;
                  const approachingFocused =
                    focusedStationId !== null &&
                    (train.next_station_id === focusedStationId ||
                      train.segment_end_id === focusedStationId);
                  const centralStatus =
                    focusedLineId === "central"
                      ? centralDirectionConflict
                        ? "direction unclear"
                        : train.current_location.trim().toLowerCase().startsWith("at platform")
                          ? `at ${etaTargetName} platform`
                        : approachingFocused
                          ? `towards ${etaTargetName}`
                          : `away from ${etaTargetName}`
                      : null;
                  const computedDirection =
                    focusedLineId === "central"
                      ? centralStatus ?? train.display_direction
                      : segmentDirectionLabel(train);
                  return (
                    <article key={train.id} className="mercator-arrival-card">
                      <strong>{train.destination_name}</strong>
                      <span>{computedDirection}</span>
                      <span>Vehicle: {train.id}</span>
                      <p>
                        {train.segment_start_id === train.segment_end_id
                          ? `At ${train.segment_start_name}`
                          : `${train.segment_start_name} to ${train.segment_end_name}`}
                      </p>
                      <p>
                        {focusedLineId === "central" &&
                        (train.current_location.trim().toLowerCase().startsWith("at platform") &&
                        approachingFocused)
                          ? `At ${etaTargetName} platform`
                          : focusedLineId === "central" &&
                              (!approachingFocused || centralDirectionConflict)
                          ? `Not approaching ${etaTargetName}`
                          : train.time_to_station > 0
                            ? `ETA ${Math.ceil(train.time_to_station / 60)} min to ${etaTargetName}`
                            : `Due at ${etaTargetName}`}
                        {" • "}
                        {Math.round(train.confidence * 100)}% confidence
                        {train.stale ? " • stale" : ""}
                        {!approachingFocused && focusedLineId !== "central"
                          ? " • Direction mismatch"
                          : ""}
                        {focusedLineId !== "central" && computedDirection !== train.display_direction
                          ? " • feed direction corrected"
                          : ""}
                        {focusedLineId === "central" ? ` • ${train.status}` : ""}
                      </p>
                    </article>
                  );
                })()
              ))}
            </div>
          ) : null}

          {focusedStation ? (
            <section className="history-panel" style={{ marginTop: 18, position: "static" }}>
              <div className="history-panel__header">
                <p className="eyebrow">London history</p>
                <h3>{stationDetail?.name ?? focusedStation.name}</h3>
                {stationDetail ? (
                  <>
                    <p className="history-panel__meta">
                      {stationDetail.locality} · {stationDetail.borough} · Opened{" "}
                      {stationDetail.opened}
                    </p>
                    <p className="history-panel__role">{stationDetail.line_role}</p>
                  </>
                ) : null}
              </div>

              {stationDetailLoading ? (
                <p className="mercator-panel__summary">Loading station history…</p>
              ) : null}
              {stationDetailError ? (
                <p className="mercator-error">{stationDetailError}</p>
              ) : null}

              {!stationDetailLoading && stationDetail && stationDetail.history.length > 0 ? (
                <div className="history-panel__events">
                  {stationDetail.history.map((event) => (
                    <article className="history-card" key={event.id}>
                      <div className="history-card__topline">
                        <span>{event.date_label}</span>
                        <span>{event.category}</span>
                      </div>
                      <h3>{event.title}</h3>
                      <p className="history-card__summary">{event.summary}</p>
                      <p>{event.body}</p>
                    </article>
                  ))}
                </div>
              ) : null}
            </section>
          ) : null}
        </aside>
      </div>
    </section>
  );
}
