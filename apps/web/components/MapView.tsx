"use client";

import { useEffect, useMemo, useRef, useState } from "react";

import { getLine, getStation, getStationArrivals, getStations } from "../lib/api";
import {
  Coordinate,
  Line,
  OperationalStop,
  Station,
  StationArrivals,
  StationDetail,
} from "../lib/types";
import { HistoryPanel } from "./HistoryPanel";

type ProjectedPoint = Coordinate & {
  x: number;
  y: number;
};

type ParkArea = {
  center: Coordinate;
  rx: number;
  ry: number;
};

const WIDTH = 920;
const HEIGHT = 700;
const PADDING_LEFT = 88;
const PADDING_RIGHT = 180;
const PADDING_TOP = 72;
const PADDING_BOTTOM = 92;
const ARRIVALS_POLL_MS = 6000;
const TRAIN_LANE_OFFSET_PX = 12;
const MAX_VISIBLE_TRAINS = 3;

const THAMES_PATH: Coordinate[] = [
  { latitude: 51.5088, longitude: -0.343 },
  { latitude: 51.5075, longitude: -0.292 },
  { latitude: 51.5019, longitude: -0.224 },
  { latitude: 51.5003, longitude: -0.186 },
  { latitude: 51.5057, longitude: -0.142 },
  { latitude: 51.5061, longitude: -0.096 },
  { latitude: 51.5018, longitude: -0.046 },
  { latitude: 51.4996, longitude: 0.006 },
  { latitude: 51.5008, longitude: 0.061 },
];

const PARK_AREAS: ParkArea[] = [
  { center: { latitude: 51.5126, longitude: -0.1566 }, rx: 34, ry: 18 },
  { center: { latitude: 51.5307, longitude: -0.1535 }, rx: 30, ry: 16 },
  { center: { latitude: 51.5567, longitude: -0.1657 }, rx: 38, ry: 20 },
  { center: { latitude: 51.5587, longitude: -0.2817 }, rx: 28, ry: 15 },
];

function useProjection(points: Coordinate[]) {
  return useMemo(() => {
    const latitudes = points.map((point) => point.latitude);
    const longitudes = points.map((point) => point.longitude);

    const minLat = Math.min(...latitudes);
    const maxLat = Math.max(...latitudes);
    const minLon = Math.min(...longitudes);
    const maxLon = Math.max(...longitudes);
    const innerWidth = WIDTH - PADDING_LEFT - PADDING_RIGHT;
    const innerHeight = HEIGHT - PADDING_TOP - PADDING_BOTTOM;
    const centerLat = (minLat + maxLat) / 2;
    const longitudeScale = Math.cos((centerLat * Math.PI) / 180);
    const scaledMinLon = minLon * longitudeScale;
    const scaledMaxLon = maxLon * longitudeScale;
    const dataWidth = scaledMaxLon - scaledMinLon || 1;
    const dataHeight = maxLat - minLat || 1;
    const scale = Math.min(innerWidth / dataWidth, innerHeight / dataHeight);
    const offsetX =
      PADDING_LEFT + (innerWidth - dataWidth * scale) / 2;
    const offsetY =
      PADDING_TOP + (innerHeight - dataHeight * scale) / 2;

    return (point: Coordinate): ProjectedPoint => {
      const scaledLongitude = point.longitude * longitudeScale;
      const x = offsetX + (scaledLongitude - scaledMinLon) * scale;
      const y =
        HEIGHT - offsetY - (point.latitude - minLat) * scale;

      return { ...point, x, y };
    };
  }, [points]);
}

function polylinePath(points: ProjectedPoint[]) {
  return points.map((point) => `${point.x},${point.y}`).join(" ");
}

function projectPath(points: Coordinate[], projection: (point: Coordinate) => ProjectedPoint) {
  return points.map((point) => projection(point));
}

function svgPath(points: ProjectedPoint[]) {
  return points
    .map((point, index) => `${index === 0 ? "M" : "L"} ${point.x} ${point.y}`)
    .join(" ");
}

function trainHeading(
  train: StationArrivals["trains"][number],
  operationalStopById: Map<string, OperationalStop>
) {
  const nextStop = train.next_station_id
    ? operationalStopById.get(train.next_station_id)
    : null;

  if (!nextStop) {
    return 0;
  }

  const dx = nextStop.longitude - train.longitude;
  const dy = nextStop.latitude - train.latitude;

  if (dx === 0 && dy === 0) {
    return 0;
  }

  return (Math.atan2(-dy, dx) * 180) / Math.PI;
}

function remainingSecondsForTrain(
  train: StationArrivals["trains"][number],
  nowMs: number
) {
  const expectedArrivalMs = train.expected_arrival
    ? Date.parse(train.expected_arrival)
    : Number.NaN;

  if (Number.isFinite(expectedArrivalMs)) {
    return Math.max(0, Math.round((expectedArrivalMs - nowMs) / 1000));
  }

  return Math.max(0, train.time_to_station);
}

function shouldShowLabel(station: Station, activeStationId: string | null) {
  if (station.id === activeStationId) {
    return true;
  }

  return [1, 5, 9, 11, 12, 13, 14, 15].includes(station.sequence);
}

function shouldShowOperationalLabel(scale: number, stationId: string, focusedStationId: string | null) {
  if (stationId === focusedStationId) {
    return true;
  }

  return scale >= 2.1;
}

function trainStatusLabel(
  train: StationArrivals["trains"][number],
  focusedStationName: string | null
) {
  if (focusedStationName && train.segment_end_name === focusedStationName) {
    return `Coming to ${focusedStationName}`;
  }

  if (focusedStationName && train.segment_start_name === focusedStationName) {
    return `Leaving for ${train.segment_end_name}`;
  }

  return `Towards ${train.destination_name}`;
}

export function MapView({
}: Record<string, never>) {
  const [line, setLine] = useState<Line | null>(null);
  const [stations, setStations] = useState<Station[]>([]);
  const [arrivals, setArrivals] = useState<StationArrivals | null>(null);
  const [displayedTrains, setDisplayedTrains] = useState<StationArrivals["trains"]>([]);
  const [activeStation, setActiveStation] = useState<StationDetail | null>(null);
  const [focusedStationId, setFocusedStationId] = useState<string | null>(null);
  const [focusedStationName, setFocusedStationName] = useState<string | null>(null);
  const [loadingStation, setLoadingStation] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [nowMs, setNowMs] = useState(() => Date.now());
  const previousTrainsRef = useRef<StationArrivals["trains"]>([]);
  const transitionStartRef = useRef<number>(0);
  const arrivalsTimestampRef = useRef<number>(0);
  const arrivalsStatusLabel = !focusedStationId
    ? "No station selected"
    : arrivals?.mode === "live"
      ? "Station arrivals"
      : "Station arrivals unavailable";

  const projection = useProjection([
    ...stations,
    ...(line?.operational_stations ?? []),
    ...((line?.operational_paths ?? []).flat()),
    ...(arrivals?.trains ?? []),
  ]);
  const projectedStations = useMemo(
    () =>
      stations.map((station) => ({
        ...station,
        ...projection({ latitude: station.latitude, longitude: station.longitude }),
      })),
    [projection, stations]
  );

  const projectedOperationalStops = useMemo(
    () =>
      (line?.operational_stations ?? []).map((station: OperationalStop) => ({
        ...station,
        ...projection({ latitude: station.latitude, longitude: station.longitude }),
      })),
    [line, projection]
  );

  const projectedOperationalPaths = useMemo(
    () =>
      (line?.operational_paths ?? []).map((path) => projectPath(path, projection)),
    [line, projection]
  );
  const projectedThames = useMemo(
    () => projectPath(THAMES_PATH, projection),
    [projection]
  );
  const projectedParks = useMemo(
    () =>
      PARK_AREAS.map((park) => ({
        ...park,
        ...projection(park.center),
      })),
    [projection]
  );
  const operationalStopById = useMemo(
    () =>
      new Map((line?.operational_stations ?? []).map((station) => [station.id, station])),
    [line]
  );

  const projectedTrains = useMemo(
    () => {
      const baseTrains = displayedTrains.map((train) => ({
        ...train,
        ...projection({ latitude: train.latitude, longitude: train.longitude }),
        heading: trainHeading(train, operationalStopById),
        display_time_to_station: remainingSecondsForTrain(train, nowMs),
      }));
      const segmentGroups = new Map<string, typeof baseTrains>();

      for (const train of baseTrains) {
        const key = `${train.segment_start_id}->${train.segment_end_id}`;
        const group = segmentGroups.get(key) ?? [];
        group.push(train);
        segmentGroups.set(key, group);
      }

      return baseTrains.map((train) => {
        const group = segmentGroups.get(
          `${train.segment_start_id}->${train.segment_end_id}`
        ) ?? [train];
        const orderedGroup = [...group].sort(
          (left, right) => right.display_time_to_station - left.display_time_to_station
        );
        const groupIndex = orderedGroup.findIndex((candidate) => candidate.id === train.id);
        const laneOffset =
          (groupIndex - (orderedGroup.length - 1) / 2) * TRAIN_LANE_OFFSET_PX;
        const startPoint = projection({
          latitude: operationalStopById.get(train.segment_start_id)?.latitude ?? train.latitude,
          longitude: operationalStopById.get(train.segment_start_id)?.longitude ?? train.longitude,
        });
        const endPoint = projection({
          latitude: operationalStopById.get(train.segment_end_id)?.latitude ?? train.latitude,
          longitude: operationalStopById.get(train.segment_end_id)?.longitude ?? train.longitude,
        });
        const dx = endPoint.x - startPoint.x;
        const dy = endPoint.y - startPoint.y;
        const length = Math.hypot(dx, dy) || 1;
        const offsetX = (-dy / length) * laneOffset;
        const offsetY = (dx / length) * laneOffset;

        return {
          ...train,
          x: train.x + offsetX,
          y: train.y + offsetY,
        };
      });
    },
    [displayedTrains, nowMs, operationalStopById, projection]
  );
  const operationalStopByName = useMemo(
    () =>
      new Map(
        (line?.operational_stations ?? []).map((station) => [station.name, station])
      ),
    [line]
  );
  const curatedStationById = useMemo(
    () => new Map(stations.map((station) => [station.id, station])),
    [stations]
  );
  const focusedSegments = useMemo(
    () =>
      displayedTrains
        .map((train) => {
          const start = operationalStopByName.get(train.segment_start_name);
          const end = operationalStopByName.get(train.segment_end_name);
          if (!start || !end) {
            return null;
          }

          return projectPath(
            [
              { latitude: start.latitude, longitude: start.longitude },
              { latitude: end.latitude, longitude: end.longitude },
            ],
            projection
          );
        })
        .filter((segment): segment is ProjectedPoint[] => Boolean(segment)),
    [displayedTrains, operationalStopByName, projection]
  );
  const visibleTrains = useMemo(
    () =>
      [...projectedTrains]
        .sort((left, right) => left.display_time_to_station - right.display_time_to_station)
        .slice(0, MAX_VISIBLE_TRAINS),
    [projectedTrains]
  );
  const visibleTrainIds = useMemo(
    () => new Set(visibleTrains.map((train) => train.id)),
    [visibleTrains]
  );
  const visibleSegments = useMemo(
    () =>
      focusedSegments.filter((_, index) => {
        const train = displayedTrains[index];
        return train ? visibleTrainIds.has(train.id) : false;
      }),
    [displayedTrains, focusedSegments, visibleTrainIds]
  );
  const visibleOperationalStopIds = useMemo(() => {
    const ids = new Set<string>();
    if (focusedStationId) {
      ids.add(focusedStationId);
    }
    for (const train of visibleTrains) {
      ids.add(train.segment_start_id);
      ids.add(train.segment_end_id);
      ids.add(train.next_station_id);
    }
    return ids;
  }, [focusedStationId, visibleTrains]);
  const renderedTrainCount = visibleTrains.length;

  useEffect(() => {
    const timer = window.setInterval(() => {
      setNowMs(Date.now());
    }, 1000);

    return () => window.clearInterval(timer);
  }, []);

  useEffect(() => {
    if (!arrivals) {
      return;
    }

    const nextTrains = arrivals.trains;
    const nextById = new Map(nextTrains.map((train) => [train.id, train]));
    const previousById = new Map(
      previousTrainsRef.current.map((train) => [train.id, train])
    );
    const stationById = operationalStopById;
    transitionStartRef.current = performance.now();
    arrivalsTimestampRef.current = Date.parse(arrivals.generated_at);
    let animationFrame = 0;

    const tick = (now: number) => {
      const elapsedSeconds = Math.max(
        0,
        (Date.now() - arrivalsTimestampRef.current) / 1000
      );
      const interpolated = nextTrains.map((train) => {
        const startStation = stationById.get(train.segment_start_id);
        const endStation = stationById.get(train.segment_end_id);
        const previous = previousById.get(train.id) ?? train;
        const sameSegment =
          previous.segment_start_id === train.segment_start_id &&
          previous.segment_end_id === train.segment_end_id;

        if (startStation && endStation && train.segment_start_id !== train.segment_end_id) {
          const expectedArrivalMs = train.expected_arrival
            ? Date.parse(train.expected_arrival)
            : Number.NaN;
          const remainingSeconds = Number.isFinite(expectedArrivalMs)
            ? Math.max(0, (expectedArrivalMs - Date.now()) / 1000)
            : Math.max(0, train.time_to_station - elapsedSeconds);
          const segmentTravelSeconds = Math.max(
            1,
            train.segment_travel_seconds || train.time_to_station || 1
          );
          const liveRatio = Math.max(
            0,
            Math.min(1, 1 - remainingSeconds / segmentTravelSeconds)
          );
          const latitude =
            startStation.latitude + (endStation.latitude - startStation.latitude) * liveRatio;
          const longitude =
            startStation.longitude + (endStation.longitude - startStation.longitude) * liveRatio;

          if (sameSegment) {
            return {
              ...train,
              latitude,
              longitude,
              time_to_station: Math.max(0, Math.round(remainingSeconds)),
            };
          }
        }

        const progress = Math.min(1, (now - transitionStartRef.current) / ARRIVALS_POLL_MS);
        return {
          ...train,
          latitude:
            previous.latitude + (train.latitude - previous.latitude) * progress,
          longitude:
            previous.longitude + (train.longitude - previous.longitude) * progress,
          time_to_station: Math.max(0, Math.round(train.time_to_station - elapsedSeconds)),
        };
      });

      setDisplayedTrains(interpolated);

      animationFrame = window.requestAnimationFrame(tick);
    };

    animationFrame = window.requestAnimationFrame(tick);

    return () => {
      previousTrainsRef.current = Array.from(nextById.values());
      window.cancelAnimationFrame(animationFrame);
    };
  }, [arrivals, operationalStopById]);

  useEffect(() => {
    let cancelled = false;

    async function loadInitialState() {
      try {
        const [nextLine, nextStations, nextStation] = await Promise.all([
          getLine(),
          getStations(),
          getStation("HUBZFD"),
        ]);

        if (cancelled) {
          return;
        }

        setLine(nextLine);
        setStations(nextStations);
        setActiveStation(nextStation);
      } catch (loadError) {
        setError(loadError instanceof Error ? loadError.message : "Failed to load map data");
      } finally {
        if (!cancelled) {
          setLoading(false);
        }
      }
    }

    void loadInitialState();

    return () => {
      cancelled = true;
    };
  }, []);

  useEffect(() => {
    if (!focusedStationId) {
      return;
    }

    const timer = window.setInterval(async () => {
      try {
        const nextArrivals = await getStationArrivals(focusedStationId);
        setArrivals(nextArrivals);
      } catch (refreshError) {
        setError(
          refreshError instanceof Error
            ? refreshError.message
            : "Failed to refresh station arrivals"
        );
      }
    }, ARRIVALS_POLL_MS);

    return () => window.clearInterval(timer);
  }, [focusedStationId]);

  async function loadStationArrivals(stationId: string, stationName: string) {
    const nextArrivals = await getStationArrivals(stationId);
    setFocusedStationId(stationId);
    setFocusedStationName(stationName);
    setArrivals(nextArrivals);
    setDisplayedTrains(nextArrivals.trains);
    previousTrainsRef.current = nextArrivals.trains;
  }

  async function handleStationClick(stationId: string) {
    setLoadingStation(stationId);
    try {
      const station = await getStation(stationId);
      setActiveStation(station);
      await loadStationArrivals(stationId, station.name);
    } finally {
      setLoadingStation(null);
    }
  }

  async function handleOperationalStopClick(stationId: string, stationName: string) {
    setLoadingStation(stationId);
    try {
      if (curatedStationById.has(stationId)) {
        const station = await getStation(stationId);
        setActiveStation(station);
      }
      await loadStationArrivals(stationId, stationName);
    } finally {
      setLoadingStation(null);
    }
  }

  if (loading) {
    return (
      <main className="page-shell">
        <div className="loading-card">
          <p className="eyebrow">Moving London</p>
          <h1>Loading the Metropolitan line</h1>
          <p>Preparing stations, movement, and history from the backend.</p>
        </div>
      </main>
    );
  }

  if (error || !line || !activeStation) {
    return (
      <main className="page-shell">
        <div className="loading-card">
          <p className="eyebrow">API unavailable</p>
          <h1>Map data could not be loaded</h1>
          <p>{error ?? "Start the FastAPI service and refresh the page."}</p>
        </div>
      </main>
    );
  }

  return (
    <div className="experience-shell">
      <section className="map-stage">
        <div className="map-stage__header">
          <div>
            <p className="eyebrow">Moving London</p>
            <h1>{line.name} line</h1>
          </div>
          <p className="map-stage__summary">{line.summary}</p>
        </div>
        {focusedStationId && projectedTrains.length === 0 ? (
          <div className="arrivals-banner">
            No live arrivals currently shown for{" "}
            <strong>{focusedStationName ?? focusedStationId}</strong>.
          </div>
        ) : null}
        <div className="map-card">
          <svg
            viewBox={`0 0 ${WIDTH} ${HEIGHT}`}
            className="map-svg"
            role="img"
            aria-label="Geographic view of the Metropolitan line"
          >
            <defs>
              <linearGradient id="mapBoard" x1="0%" y1="0%" x2="0%" y2="100%">
                <stop offset="0%" stopColor="#d7d4ca" />
                <stop offset="100%" stopColor="#b9b6aa" />
              </linearGradient>
              <linearGradient id="railGlow" x1="0%" y1="0%" x2="100%" y2="100%">
                <stop offset="0%" stopColor="#b24b5f" stopOpacity="0.95" />
                <stop offset="100%" stopColor="#6d2230" stopOpacity="1" />
              </linearGradient>
              <pattern id="streetGrid" width="56" height="56" patternUnits="userSpaceOnUse">
                <path
                  d="M 56 0 L 0 0 0 56"
                  fill="none"
                  stroke="rgba(72, 78, 74, 0.12)"
                  strokeWidth="1"
                />
              </pattern>
              <filter id="paperNoise">
                <feTurbulence
                  type="fractalNoise"
                  baseFrequency="0.85"
                  numOctaves="2"
                  stitchTiles="stitch"
                />
                <feColorMatrix
                  type="saturate"
                  values="0"
                />
                <feComponentTransfer>
                  <feFuncA type="table" tableValues="0 0.06" />
                </feComponentTransfer>
              </filter>
              <filter id="softShadow">
                <feDropShadow dx="0" dy="8" stdDeviation="14" floodColor="#0f1b21" floodOpacity="0.22" />
              </filter>
            </defs>

            <rect width={WIDTH} height={HEIGHT} fill="url(#mapBoard)" rx="32" />
            <rect width={WIDTH} height={HEIGHT} fill="url(#streetGrid)" rx="32" />
            <rect width={WIDTH} height={HEIGHT} fill="#bdb8ac" opacity="0.14" rx="32" filter="url(#paperNoise)" />

            {projectedParks.map((park, index) => (
              <ellipse
                key={`park-${index}`}
                cx={park.x}
                cy={park.y}
                rx={park.rx}
                ry={park.ry}
                fill="rgba(136, 163, 118, 0.28)"
                stroke="rgba(90, 126, 76, 0.18)"
                strokeWidth="1.2"
              />
            ))}

            <path
              d={svgPath(projectedThames)}
              fill="none"
              stroke="rgba(113, 155, 180, 0.24)"
              strokeWidth="20"
              strokeLinecap="round"
              strokeLinejoin="round"
            />
            <path
              d={svgPath(projectedThames)}
              fill="none"
              stroke="#8bb5c8"
              strokeWidth="11"
              strokeLinecap="round"
              strokeLinejoin="round"
            />
            {projectedOperationalPaths.map((path, index) => (
              <polyline
                key={`path-shadow-${index}`}
                points={polylinePath(path)}
                fill="none"
                stroke={focusedStationId ? "rgba(72, 61, 58, 0.08)" : "rgba(72, 61, 58, 0.2)"}
                strokeWidth="14"
                strokeLinecap="round"
                strokeLinejoin="round"
              />
            ))}
            {projectedOperationalPaths.map((path, index) => (
              <polyline
                key={`path-main-${index}`}
                points={polylinePath(path)}
                fill="none"
                stroke="url(#railGlow)"
                strokeOpacity={focusedStationId ? 0.22 : 1}
                strokeWidth={focusedStationId ? "4" : "7"}
                strokeLinecap="round"
                strokeLinejoin="round"
              />
            ))}
            {visibleSegments.map((segment, index) => (
              <polyline
                key={`focused-segment-${index}`}
                points={polylinePath(segment)}
                fill="none"
                stroke="rgba(255, 210, 111, 0.92)"
                strokeWidth="14"
                strokeLinecap="round"
                strokeLinejoin="round"
              />
            ))}
            {visibleSegments.map((segment, index) => (
              <polyline
                key={`focused-segment-core-${index}`}
                points={polylinePath(segment)}
                fill="none"
                stroke="#fff6da"
                strokeWidth="5"
                strokeLinecap="round"
                strokeLinejoin="round"
              />
            ))}

            {projectedOperationalStops.map((station) => (
              <g key={`operational-${station.id}`}>
                <circle
                  cx={station.x}
                  cy={station.y}
                  r="14"
                  fill="transparent"
                  onClick={() => handleOperationalStopClick(station.id, station.name)}
                  style={{ cursor: "pointer" }}
                />
                {focusedStationId === station.id ? (
                  <circle
                    cx={station.x}
                    cy={station.y}
                    r="12"
                    fill="none"
                    stroke="rgba(110, 35, 49, 0.28)"
                    strokeWidth="4"
                  />
                ) : null}
                <circle
                  cx={station.x}
                  cy={station.y}
                  r={focusedStationId === station.id ? "7" : "4"}
                  fill={
                    focusedStationId === station.id
                      ? "rgba(110, 35, 49, 0.82)"
                      : visibleOperationalStopIds.has(station.id)
                        ? "rgba(254, 246, 235, 0.84)"
                        : focusedStationId
                          ? "rgba(254, 246, 235, 0.25)"
                          : "rgba(254, 246, 235, 0.7)"
                  }
                  stroke="rgba(66, 58, 53, 0.55)"
                  strokeWidth="1.5"
                  onClick={() => handleOperationalStopClick(station.id, station.name)}
                  style={{ cursor: "pointer" }}
                />
                <text
                  x={station.x + 8}
                  y={station.y + 4}
                  className="operational-label"
                >
                  {(
                    focusedStationId
                      ? visibleOperationalStopIds.has(station.id)
                      : shouldShowOperationalLabel(2.2, station.id, focusedStationId)
                  )
                    ? station.name
                    : ""}
                </text>
              </g>
            ))}

            {projectedStations.map((station) => (
              <g key={station.id}>
                <circle
                  cx={station.x}
                  cy={station.y}
                  r={18}
                  fill="transparent"
                  onClick={() => handleStationClick(station.id)}
                  style={{ cursor: "pointer" }}
                />
                <circle
                  cx={station.x}
                  cy={station.y}
                  r={activeStation?.id === station.id ? 10 : 7}
                  fill={activeStation?.id === station.id ? "#fff9f0" : "#f7ede1"}
                  stroke="#6f2330"
                  strokeWidth="3.5"
                  onClick={() => handleStationClick(station.id)}
                  style={{ cursor: "pointer" }}
                />
                {shouldShowLabel(station, activeStation?.id ?? null) ? (
                  <text
                    x={station.x + 14}
                    y={station.y - 12}
                    className="map-label"
                  >
                    {station.name}
                  </text>
                ) : null}
              </g>
            ))}

            {visibleTrains.map((train) => (
              <g
                key={train.id}
                transform={`translate(${train.x} ${train.y}) rotate(${train.heading})`}
                filter="url(#softShadow)"
              >
                <circle
                  cx="0"
                  cy="0"
                  r="28"
                  fill="rgba(255, 210, 111, 0.28)"
                />
                <ellipse
                  cx="0"
                  cy="0"
                  rx="29"
                  ry="16"
                  fill="rgba(109, 34, 48, 0.16)"
                />
                <rect
                  x="-19"
                  y="-10"
                  width="38"
                  height="20"
                  rx="10"
                  fill="#f6eadb"
                  stroke="#5f1d2a"
                  strokeWidth="2.2"
                />
                <path
                  d="M 11 -10 L 19 -5.5 L 19 5.5 L 11 10 Z"
                  fill="#d45f54"
                  stroke="#5f1d2a"
                  strokeWidth="2.2"
                />
                <rect x="-13.5" y="-4.6" width="8" height="9.2" rx="1.8" fill="#91b7c5" />
                <rect x="-3.2" y="-4.6" width="8" height="9.2" rx="1.8" fill="#91b7c5" />
                <path d="M -15 11 L 15 11" stroke="#413333" strokeWidth="2.2" strokeLinecap="round" />
                <path d="M -11 14 L -5 14" stroke="#413333" strokeWidth="2" strokeLinecap="round" />
                <path d="M 5 14 L 11 14" stroke="#413333" strokeWidth="2" strokeLinecap="round" />
              </g>
            ))}

            {visibleTrains.map((train) => (
              <g key={`${train.id}-label`}>
                <text
                  x={train.x + 14}
                  y={train.y - 18}
                  className="train-label"
                >
                  {trainStatusLabel(train, focusedStationName)}
                </text>
              </g>
            ))}

            <g className="map-compass">
              <circle cx="842" cy="86" r="24" fill="rgba(255, 250, 242, 0.76)" stroke="rgba(66, 58, 53, 0.25)" />
              <path d="M 842 66 L 848 88 L 842 82 L 836 88 Z" fill="#6d2230" />
              <text x="842" y="108" textAnchor="middle" className="map-compass__label">
                N
              </text>
            </g>
          </svg>

        <div className="map-card__footer">
            <div>
              <span className="legend-dot" />
              {arrivalsStatusLabel}
            </div>
            <div>Visible trains: <strong>{renderedTrainCount}</strong></div>
            <div>
              <span className="legend-stop" />
              Full operational stops
            </div>
            <div>
              Focus: <strong>{loadingStation ? "Loading..." : (focusedStationName ?? "Select a station")}</strong>
            </div>
            <div>
              Direction: <strong>{visibleTrains[0]?.display_direction ?? "n/a"}</strong>
            </div>
            <div>
              Selected station:{" "}
              <strong>{loadingStation ? "Loading..." : activeStation?.name}</strong>
            </div>
          </div>
        </div>

        <div className="station-selector">
          {stations.map((station) => (
            <button
              key={station.id}
              type="button"
              className={
                station.id === activeStation.id
                  ? "station-chip station-chip--active"
                  : "station-chip"
              }
              onClick={() => handleStationClick(station.id)}
            >
              <span className="station-chip__name">{station.name}</span>
              <span className="station-chip__meta">{station.locality}</span>
            </button>
          ))}
        </div>

        <section className="arrivals-panel" aria-live="polite">
          <div className="arrivals-panel__header">
            <div>
              <p className="eyebrow">Focused Station</p>
              <h3>{focusedStationName ?? "No station selected"}</h3>
            </div>
            <div className="arrivals-panel__meta">
              <span>{arrivalsStatusLabel}</span>
              <strong>{renderedTrainCount} visible trains</strong>
            </div>
          </div>

          {focusedStationId ? (
            visibleTrains.length > 0 ? (
              <div className="arrivals-list">
                {visibleTrains.map((train) => (
                  <article key={`arrival-${train.id}`} className="arrival-card">
                    <div className="arrival-card__topline">
                      <strong>{trainStatusLabel(train, focusedStationName)}</strong>
                      <span>{train.display_direction}</span>
                    </div>
                    <p className="arrival-card__location">
                      {train.segment_start_name} to {train.segment_end_name}
                    </p>
                    <div className="arrival-card__meta">
                      <span>{train.destination_name}</span>
                      <span>
                        {train.display_time_to_station > 0
                          ? `${Math.ceil(train.display_time_to_station / 60)} min`
                          : "Due"}
                      </span>
                    </div>
                  </article>
                ))}
              </div>
            ) : (
              <div className="arrivals-panel__empty">
                No trains currently visible for <strong>{focusedStationName ?? focusedStationId}</strong>.
              </div>
            )
          ) : (
            <div className="arrivals-panel__empty">
              Select a station on the map to inspect arrivals on segments touching that station.
            </div>
          )}
        </section>
      </section>

      <HistoryPanel station={activeStation} />
    </div>
  );
}
