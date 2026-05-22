from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import UTC, datetime
import json
from math import floor
from math import cos
from math import radians
from math import sqrt
import os
from pathlib import Path
from time import time
import re
from concurrent.futures import ThreadPoolExecutor, as_completed

from fastapi import Depends, FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
import httpx
from dotenv import load_dotenv
from sqlalchemy import select
from sqlalchemy.orm import Session

from .db import Base, engine, get_session
from .models import HistoricalEvent, Line, Station
from .schemas import (
    Coordinate,
    HistoricalEventOut,
    LineOut,
    MovementOut,
    MovementTrain,
    OperationalStop,
    StationArrivalsOut,
    StationArrivalPredictionDebug,
    StationArrivalTrain,
    StationArrivalsDebugOut,
    StationDetail,
    StationSummary,
)
from .seed_data import HISTORY, LINE, STATIONS, build_geometry

load_dotenv(Path(__file__).resolve().parents[1] / ".env")
DATA_PATH = Path(__file__).resolve().parents[1] / "data"

TFL_APP_KEY = os.getenv("TFL_APP_KEY")
TFL_USE_LIVE = os.getenv("TFL_USE_LIVE", "false").lower() in {"1", "true", "yes"}
TFL_API_BASE = os.getenv("TFL_API_BASE", "https://api.tfl.gov.uk")
MOVEMENT_CACHE_TTL_SECONDS = int(os.getenv("MOVEMENT_CACHE_TTL_SECONDS", "8"))
ROUTE_CACHE_TTL_SECONDS = int(os.getenv("ROUTE_CACHE_TTL_SECONDS", "3600"))
LIVE_SEGMENT_TRAVEL_SECONDS = int(os.getenv("LIVE_SEGMENT_TRAVEL_SECONDS", "180"))
MAX_LIVE_TRAINS = int(os.getenv("MAX_LIVE_TRAINS", "24"))
STATION_APPROACH_WINDOW_SECONDS = int(
    os.getenv("STATION_APPROACH_WINDOW_SECONDS", "420")
)
MAX_STATION_TRAINS = int(os.getenv("MAX_STATION_TRAINS", "3"))
STATION_ARRIVALS_LIVE_CACHE_TTL_SECONDS = int(
    os.getenv("STATION_ARRIVALS_LIVE_CACHE_TTL_SECONDS", "15")
)
AT_STATION_HOLD_MAX_SECONDS = int(os.getenv("AT_STATION_HOLD_MAX_SECONDS", "75"))

_movement_cache: dict[str, MovementOut] = {}
_movement_cache_time: dict[str, float] = {}
_route_cache: dict[str, dict[str, object]] = {}
_route_cache_time: dict[str, float] = {}
_station_arrivals_live_cache: dict[str, StationArrivalsOut] = {}
_station_arrivals_live_cache_time: dict[str, float] = {}
_stop_point_map_cache: dict[str, dict[str, object]] = {}

LINE_CATALOG: dict[str, dict[str, object]] = {
    "metropolitan": {
        "id": "metropolitan",
        "name": LINE["name"],
        "color": LINE["color"],
        "summary": LINE["summary"],
    },
    "central": {
        "id": "central",
        "name": "Central line",
        "color": "#DC241F",
        "summary": (
            "The Central line crosses London east to west, linking major shopping, "
            "business and residential districts with one of the highest-frequency "
            "Tube services."
        ),
    },
}


def route_snapshot_path(line_id: str) -> Path:
    return DATA_PATH / f"{line_id}_route_snapshot.json"


def stop_point_map_path(line_id: str) -> Path:
    return DATA_PATH / f"{line_id}_stop_point_map.json"


@asynccontextmanager
async def lifespan(_: FastAPI):
    Base.metadata.create_all(bind=engine)
    seed_database()
    yield


app = FastAPI(title="Moving London API", version="0.1.0", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["GET"],
    allow_headers=["*"],
)


def session_dependency():
    with get_session() as session:
        yield session


def seed_database() -> None:
    with get_session() as session:
        existing_line = session.get(Line, LINE["id"])
        if existing_line:
            return

        line = Line(**LINE)
        session.add(line)

        for station_payload in STATIONS:
            station = Station(line_id=LINE["id"], **station_payload)
            session.add(station)

        session.flush()

        for history_payload in HISTORY:
            event = HistoricalEvent(line_id=LINE["id"], **history_payload)
            session.add(event)

        session.commit()


def serialise_station(station: Station) -> StationSummary:
    return StationSummary(
        id=station.id,
        slug=station.slug,
        name=station.name,
        latitude=station.latitude,
        longitude=station.longitude,
        sequence=station.sequence,
        borough=station.borough,
        locality=station.locality,
        opened=station.opened,
        line_role=station.line_role,
    )


def coordinate_between(start: Station, end: Station, ratio: float) -> tuple[float, float]:
    latitude = start.latitude + (end.latitude - start.latitude) * ratio
    longitude = start.longitude + (end.longitude - start.longitude) * ratio
    return latitude, longitude


def coordinate_between_points(
    start_latitude: float,
    start_longitude: float,
    end_latitude: float,
    end_longitude: float,
    ratio: float,
) -> tuple[float, float]:
    latitude = start_latitude + (end_latitude - start_latitude) * ratio
    longitude = start_longitude + (end_longitude - start_longitude) * ratio
    return latitude, longitude


def estimate_segment_travel_seconds(
    start_latitude: float,
    start_longitude: float,
    end_latitude: float,
    end_longitude: float,
) -> int:
    average_latitude_radians = radians((start_latitude + end_latitude) / 2)
    latitude_meters = (end_latitude - start_latitude) * 111_320
    longitude_meters = (
        (end_longitude - start_longitude) * 111_320 * cos(average_latitude_radians)
    )
    distance_meters = sqrt(latitude_meters**2 + longitude_meters**2)
    estimated_seconds = distance_meters / 11.0
    return max(45, min(210, int(round(estimated_seconds))))


def movement_snapshot(line_id: str, stations: list[Station]) -> MovementOut:
    timestamp = datetime.now(UTC)
    minute_position = (timestamp.minute * 60 + timestamp.second) / 480
    train_offsets = [0.0, 2.4, 4.8]
    trains: list[MovementTrain] = []

    for index, offset in enumerate(train_offsets):
        progress = (minute_position + offset) % (len(stations) - 1)
        segment_index = min(floor(progress), len(stations) - 2)
        segment_progress = progress - segment_index
        start = stations[segment_index]
        end = stations[segment_index + 1]
        latitude, longitude = coordinate_between(start, end, segment_progress)
        trains.append(
            MovementTrain(
                id=f"met-{index + 1}",
                direction="outbound" if index % 2 == 0 else "inbound",
                progress=round(progress, 3),
                latitude=round(latitude, 6),
                longitude=round(longitude, 6),
                next_station_id=end.id,
                status="simulated",
            )
        )

    return MovementOut(
        line_id=line_id,
        generated_at=timestamp.isoformat(),
        mode="simulated",
        trains=trains,
    )


def live_mode_enabled() -> bool:
    return TFL_USE_LIVE and bool(TFL_APP_KEY)


def tfl_query_params() -> dict[str, str]:
    params: dict[str, str] = {}
    if TFL_APP_KEY:
        params["app_key"] = TFL_APP_KEY
    return params


def infer_direction(destination_name: str, next_station_sequence: int, station_count: int) -> str:
    lowered = destination_name.lower()
    if any(
        terminus in lowered
        for terminus in ("aldgate", "liverpool street", "moorgate", "baker street")
    ):
        return "inbound"
    if next_station_sequence <= max(3, station_count // 4):
        return "inbound"
    return "outbound"


def clamp_ratio(value: float) -> float:
    return max(0.0, min(1.0, value))


def derive_display_direction(platform_name: str | None, fallback_direction: str) -> str:
    lowered = (platform_name or "").lower()
    for label in ("northbound", "southbound", "eastbound", "westbound"):
        if label in lowered:
            return label
    return fallback_direction


def normalise_station_name(name: str) -> str:
    stripped = (
        name.replace("Underground Station", "")
        .replace("Station", "")
        .replace("&", "and")
        .replace("St.", "St")
        .replace("  ", " ")
        .strip()
    )
    return re.sub(r"[^a-z0-9]+", " ", stripped.lower()).strip()


def load_stop_point_map(line_id: str) -> dict[str, object]:
    cached = _stop_point_map_cache.get(line_id)
    if cached is not None:
        return cached

    path = stop_point_map_path(line_id)
    if not path.exists():
        _stop_point_map_cache[line_id] = {"stations": {}}
        return _stop_point_map_cache[line_id]

    _stop_point_map_cache[line_id] = json.loads(path.read_text())
    return _stop_point_map_cache[line_id]


def stop_point_station_entries(line_id: str) -> dict[str, dict[str, object]]:
    payload = load_stop_point_map(line_id)
    stations = payload.get("stations", {})
    if not isinstance(stations, dict):
        return {}
    return stations


def resolve_arrivals_stop_id(line_id: str, local_station_id: str) -> str:
    entry = stop_point_station_entries(line_id).get(local_station_id)
    if not entry:
        return local_station_id
    return str(entry.get("tfl_stop_point_id") or local_station_id)


def stop_point_candidates(line_id: str, local_station_id: str) -> list[str]:
    entry = stop_point_station_entries(line_id).get(local_station_id)
    if not entry:
        return [local_station_id]

    candidates = list(entry.get("candidate_stop_point_ids", []))
    canonical = str(entry.get("tfl_stop_point_id") or local_station_id)
    if canonical not in candidates:
        candidates.insert(0, canonical)
    return candidates


def resolve_local_station_id(line_id: str, candidate_station_id: str | None) -> str | None:
    if candidate_station_id is None:
        return None

    entries = stop_point_station_entries(line_id)
    if candidate_station_id in entries:
        return candidate_station_id

    for local_station_id, entry in entries.items():
        candidate_ids = set(entry.get("candidate_stop_point_ids", []))
        candidate_ids.add(str(entry.get("tfl_stop_point_id") or ""))
        candidate_ids.add(str(entry.get("station_naptan") or ""))
        candidate_ids.add(str(entry.get("hub_naptan_code") or ""))
        candidate_ids.discard("")
        if candidate_station_id in candidate_ids:
            return local_station_id

    return candidate_station_id


def resolve_route_station_id(
    line_id: str,
    candidate_station_id: str | None,
    candidate_station_name: str | None,
    stations_by_name: dict[str, dict[str, object]],
) -> str | None:
    resolved_id = resolve_local_station_id(line_id, candidate_station_id)
    known_station_ids = {
        str(station["id"]) for station in stations_by_name.values()
    }
    if resolved_id and resolved_id in known_station_ids:
        return resolved_id

    if candidate_station_name:
        station = stations_by_name.get(normalise_station_name(candidate_station_name))
        if station:
            return str(station["id"])

    return resolved_id


def resolve_destination_station_id(
    line_id: str,
    destination_naptan_id: str | None,
    destination_name: str | None,
    stations_by_id: dict[str, dict[str, object]],
    stations_by_name: dict[str, dict[str, object]],
) -> str | None:
    if destination_naptan_id:
        resolved_id = resolve_local_station_id(line_id, destination_naptan_id)
        if resolved_id and resolved_id in stations_by_id:
            return str(resolved_id)

    if not destination_name:
        return None

    raw_name = destination_name.strip()
    if not raw_name:
        return None

    name_candidates = [raw_name]
    via_stripped = re.sub(r"\bvia\b.*$", "", raw_name, flags=re.IGNORECASE).strip()
    if via_stripped and via_stripped not in name_candidates:
        name_candidates.append(via_stripped)

    for name_candidate in name_candidates:
        direct = stations_by_name.get(normalise_station_name(name_candidate))
        if direct:
            return str(direct["id"])

        normalized_candidate = normalise_station_name(name_candidate)
        if not normalized_candidate:
            continue

        for station_key in sorted(stations_by_name.keys(), key=len, reverse=True):
            if re.search(
                rf"(?<![a-z0-9]){re.escape(station_key)}(?![a-z0-9])",
                normalized_candidate,
            ):
                return str(stations_by_name[station_key]["id"])

    return None


def fetch_route_network(line_id: str) -> dict[str, object] | None:
    cached = _route_cache.get(line_id)
    cache_time = _route_cache_time.get(line_id, 0.0)
    if cached and time() - cache_time < ROUTE_CACHE_TTL_SECONDS:
        return cached

    payload: dict[str, object] | None = None
    try:
        with httpx.Client(timeout=8.0) as client:
            response = client.get(
                f"{TFL_API_BASE}/Line/{line_id}/Route/Sequence/all",
                params={**tfl_query_params(), "serviceTypes": "Regular"},
            )
            response.raise_for_status()
            payload = response.json()
    except httpx.HTTPError:
        snapshot_path = route_snapshot_path(line_id)
        if snapshot_path.exists():
            payload = json.loads(snapshot_path.read_text())
        else:
            return cached

    stations_by_id: dict[str, dict[str, object]] = {}
    stations_by_name: dict[str, dict[str, object]] = {}
    for station in payload.get("stations", []):
        local_station_id = resolve_local_station_id(line_id, str(station["id"]))
        station_record = {
            "id": local_station_id,
            "name": station["name"].replace(" Underground Station", ""),
            "latitude": station.get("lat", station.get("latitude")),
            "longitude": station.get("lon", station.get("longitude")),
        }
        stations_by_id[station_record["id"]] = station_record
        stations_by_name[normalise_station_name(str(station_record["name"]))] = station_record

    sequences: list[dict[str, object]] = []
    for sequence in payload.get("stopPointSequences", []):
        if "stop_ids" in sequence:
            stop_ids = [
                resolve_local_station_id(line_id, str(stop_id))
                for stop_id in sequence.get("stop_ids", [])
            ]
        else:
            stop_ids = [
                resolve_route_station_id(
                    line_id,
                    str(stop.get("id")),
                    str(stop.get("name")) if stop.get("name") else None,
                    stations_by_name,
                )
                for stop in sequence.get("stopPoint", [])
            ]
        stop_ids = [stop_id for stop_id in stop_ids if stop_id]
        sequences.append(
            {
                "branch_id": sequence.get("branchId", sequence.get("branch_id")),
                "direction": sequence.get("direction"),
                "stop_ids": stop_ids,
            }
        )

    network = {
        "stations_by_id": stations_by_id,
        "stations_by_name": stations_by_name,
        "stop_ids": list(stations_by_id.keys()),
        "sequences": sequences,
        "line_strings": payload.get("lineStrings", []),
    }
    _route_cache[line_id] = network
    _route_cache_time[line_id] = time()
    return network


def fetch_arrivals_for_stop(line_id: str, stop_id: str) -> list[dict[str, object]]:
    with httpx.Client(timeout=6.0) as client:
        response = client.get(
            f"{TFL_API_BASE}/Line/{line_id}/Arrivals/{stop_id}",
            params=tfl_query_params(),
        )
        response.raise_for_status()
        return response.json()


def station_adjacent_segments(
    station_id: str,
    stations_by_id: dict[str, dict[str, object]],
    sequences: list[dict[str, object]],
) -> list[tuple[dict[str, object], dict[str, object]]]:
    segments: list[tuple[dict[str, object], dict[str, object]]] = []
    seen: set[tuple[str, str]] = set()

    for sequence in sequences:
        stop_ids = sequence["stop_ids"]
        if station_id not in stop_ids:
            continue

        station_index = stop_ids.index(station_id)
        neighbor_indexes = [station_index - 1, station_index + 1]
        for neighbor_index in neighbor_indexes:
            if neighbor_index < 0 or neighbor_index >= len(stop_ids):
                continue

            neighbor_id = stop_ids[neighbor_index]
            start = stations_by_id.get(neighbor_id)
            end = stations_by_id.get(station_id)
            if not start or not end:
                continue

            key = tuple(sorted((str(start["id"]), str(end["id"]))))
            if key in seen:
                continue

            seen.add(key)
            segments.append((start, end))

    return segments


def segment_contains_station(
    segment: tuple[dict[str, object], dict[str, object]] | None, station_id: str
) -> bool:
    if segment is None:
        return False
    return str(segment[0]["id"]) == station_id or str(segment[1]["id"]) == station_id


def adjacent_segment_between(
    start_station_id: str,
    end_station_id: str,
    stations_by_id: dict[str, dict[str, object]],
    sequences: list[dict[str, object]],
) -> tuple[dict[str, object], dict[str, object]] | None:
    for sequence in sequences:
        stop_ids = [str(stop_id) for stop_id in sequence["stop_ids"]]
        for index in range(len(stop_ids) - 1):
            first = stop_ids[index]
            second = stop_ids[index + 1]
            if first == start_station_id and second == end_station_id:
                start = stations_by_id.get(first)
                end = stations_by_id.get(second)
                if start and end:
                    return start, end
            if first == end_station_id and second == start_station_id:
                start = stations_by_id.get(start_station_id)
                end = stations_by_id.get(end_station_id)
                if start and end:
                    return start, end
    return None


def build_station_graph(
    sequences: list[dict[str, object]],
) -> dict[str, set[str]]:
    graph: dict[str, set[str]] = {}
    for sequence in sequences:
        stop_ids = [str(stop_id) for stop_id in sequence["stop_ids"]]
        for stop_id in stop_ids:
            graph.setdefault(stop_id, set())
        for index in range(len(stop_ids) - 1):
            start_id = stop_ids[index]
            end_id = stop_ids[index + 1]
            graph[start_id].add(end_id)
            graph[end_id].add(start_id)
    return graph


def graph_distance_between(
    graph: dict[str, set[str]], start_station_id: str, end_station_id: str
) -> int | None:
    if start_station_id == end_station_id:
        return 0
    if start_station_id not in graph or end_station_id not in graph:
        return None

    frontier: list[tuple[str, int]] = [(start_station_id, 0)]
    visited = {start_station_id}
    while frontier:
        current_station_id, distance = frontier.pop(0)
        for neighbor_id in graph.get(current_station_id, set()):
            if neighbor_id in visited:
                continue
            if neighbor_id == end_station_id:
                return distance + 1
            visited.add(neighbor_id)
            frontier.append((neighbor_id, distance + 1))
    return None


def segment_graph_distance(
    graph: dict[str, set[str]],
    station_id: str,
    segment: tuple[dict[str, object], dict[str, object]] | None,
) -> int | None:
    if segment is None:
        return None
    start_distance = graph_distance_between(graph, station_id, str(segment[0]["id"]))
    end_distance = graph_distance_between(graph, station_id, str(segment[1]["id"]))
    distances = [
        distance for distance in (start_distance, end_distance) if distance is not None
    ]
    if not distances:
        return None
    return min(distances)


def simulated_station_arrivals(
    station_id: str,
    station_name: str,
    stations_by_id: dict[str, dict[str, object]],
    sequences: list[dict[str, object]],
) -> StationArrivalsOut:
    generated_at = datetime.now(UTC).isoformat()
    adjacent_segments = station_adjacent_segments(station_id, stations_by_id, sequences)
    trains: list[StationArrivalTrain] = []
    base_progress = ((datetime.now(UTC).minute * 60) + datetime.now(UTC).second) / 240

    for index, (start_station, end_station) in enumerate(adjacent_segments[:4], start=1):
        segment_travel_seconds = estimate_segment_travel_seconds(
            float(start_station["latitude"]),
            float(start_station["longitude"]),
            float(end_station["latitude"]),
            float(end_station["longitude"]),
        )
        ratio = (base_progress + index * 0.18) % 1
        latitude, longitude = coordinate_between_points(
            float(start_station["latitude"]),
            float(start_station["longitude"]),
            float(end_station["latitude"]),
            float(end_station["longitude"]),
            ratio,
        )
        trains.append(
            StationArrivalTrain(
                id=f"sim-{station_id.lower()}-{index}",
                direction="simulated",
                display_direction="towards station",
                destination_name=station_name,
                current_location=f"Between {start_station['name']} and {end_station['name']}",
                expected_arrival="",
                time_to_station=max(20, int((1 - ratio) * LIVE_SEGMENT_TRAVEL_SECONDS)),
                latitude=round(latitude, 6),
                longitude=round(longitude, 6),
                segment_start_id=str(start_station["id"]),
                segment_start_name=str(start_station["name"]),
                segment_end_id=str(end_station["id"]),
                segment_end_name=str(end_station["name"]),
                segment_travel_seconds=segment_travel_seconds,
                next_station_id=station_id,
                status="simulated",
            )
        )

    return StationArrivalsOut(
        station_id=station_id,
        station_name=station_name,
        generated_at=generated_at,
        mode="simulated",
        trains=trains,
    )


def evaluate_live_station_predictions(
    line_id: str,
    station_id: str,
    predictions: list[dict[str, object]],
    stations_by_id: dict[str, dict[str, object]],
    stations_by_name: dict[str, dict[str, object]],
    sequences: list[dict[str, object]],
) -> tuple[list[StationArrivalTrain], list[StationArrivalPredictionDebug], list[StationArrivalPredictionDebug]]:
    graph = build_station_graph(sequences)
    ordered_predictions = sorted(
        predictions,
        key=lambda prediction: int(prediction.get("timeToStation", 10**9)),
    )

    accepted_candidates: list[
        tuple[tuple[int, int], StationArrivalTrain, StationArrivalPredictionDebug]
    ] = []
    rejected_predictions: list[StationArrivalPredictionDebug] = []
    seen_vehicle_ids: set[str] = set()

    for prediction in ordered_predictions:
        vehicle_id = str(prediction.get("vehicleId")) if prediction.get("vehicleId") else None
        time_to_station_raw = prediction.get("timeToStation")
        current_location = str(prediction.get("currentLocation") or "")
        destination_id = resolve_destination_station_id(
            line_id=line_id,
            destination_naptan_id=(
                str(prediction.get("destinationNaptanId"))
                if prediction.get("destinationNaptanId")
                else None
            ),
            destination_name=(
                str(prediction.get("destinationName"))
                if prediction.get("destinationName")
                else None
            ),
            stations_by_id=stations_by_id,
            stations_by_name=stations_by_name,
        )
        next_station_id: str | None = None
        segment: tuple[dict[str, object], dict[str, object]] | None = None
        used_fallback_segment = False
        rejection_reason: str | None = None

        if not vehicle_id:
            rejection_reason = "missing_vehicle_id"
        elif time_to_station_raw is None:
            rejection_reason = "missing_time_to_station"
        elif int(time_to_station_raw) > STATION_APPROACH_WINDOW_SECONDS:
            rejection_reason = "outside_station_window"
        elif vehicle_id in seen_vehicle_ids:
            rejection_reason = "duplicate_vehicle_id"
        else:
            next_station_id = resolve_local_station_id(line_id, str(prediction.get("naptanId")))
            next_station = stations_by_id.get(str(next_station_id))
            if not next_station:
                rejection_reason = "unknown_next_station"
            else:
                segment = parse_current_location(
                    current_location,
                    str(next_station["name"]),
                    stations_by_name,
                )
                parsed_at_station_id: str | None = None
                location_prefix = current_location.strip().lower()
                if (
                    segment is not None
                    and str(segment[0]["id"]) == str(segment[1]["id"])
                    and (
                        location_prefix.startswith("at ")
                        or location_prefix.startswith("left ")
                    )
                ):
                    parsed_at_station_id = str(segment[0]["id"])
                    if parsed_at_station_id != str(next_station_id):
                        deterministic_adjacent = adjacent_segment_between(
                            parsed_at_station_id,
                            str(next_station_id),
                            stations_by_id,
                            sequences,
                        )
                        if deterministic_adjacent is None:
                            rejection_reason = "at_station_not_adjacent_to_next_station"
                            segment = None
                        else:
                            segment = deterministic_adjacent
                if segment is not None and not segment_contains_station(
                    segment, str(next_station_id)
                ):
                    segment = None
                if segment is None and rejection_reason is None:
                    segment = fallback_segment_from_sequences(
                        next_station_id=str(next_station_id),
                        destination_id=destination_id,
                        direction=str(
                            prediction.get("platformName")
                            or prediction.get("direction")
                            or "outbound"
                        ),
                        stations_by_id=stations_by_id,
                        sequences=sequences,
                    )
                    used_fallback_segment = segment is not None
                if segment is not None:
                    segment, replaced_degenerate = resolve_non_degenerate_segment(
                        segment,
                        time_to_station=int(time_to_station_raw),
                        next_station_id=next_station_id,
                        destination_id=destination_id,
                        direction=str(
                            prediction.get("platformName")
                            or prediction.get("direction")
                            or "outbound"
                        ),
                        stations_by_id=stations_by_id,
                        sequences=sequences,
                    )
                    used_fallback_segment = used_fallback_segment or replaced_degenerate
                if segment is None and rejection_reason is None:
                    rejection_reason = "unresolved_segment"

        graph_distance: int | None = None
        if rejection_reason is None and segment is not None:
            graph_distance = segment_graph_distance(graph, station_id, segment)
            if graph_distance is None:
                rejection_reason = "segment_not_in_station_graph"

        segment_start_id = str(segment[0]["id"]) if segment is not None else None
        segment_start_name = str(segment[0]["name"]) if segment is not None else None
        segment_end_id = str(segment[1]["id"]) if segment is not None else None
        segment_end_name = str(segment[1]["name"]) if segment is not None else None

        if rejection_reason is not None:
            rejected_predictions.append(
                StationArrivalPredictionDebug(
                    vehicle_id=vehicle_id,
                    time_to_station=int(time_to_station_raw)
                    if time_to_station_raw is not None
                    else None,
                    current_location=current_location,
                    next_station_id=next_station_id,
                    segment_start_id=segment_start_id,
                    segment_start_name=segment_start_name,
                    segment_end_id=segment_end_id,
                    segment_end_name=segment_end_name,
                    graph_distance=graph_distance,
                    rejection_reason=rejection_reason,
                    used_fallback_segment=used_fallback_segment,
                )
            )
            continue

        seen_vehicle_ids.add(vehicle_id)
        start_station, end_station = segment
        segment_travel_seconds = estimate_segment_travel_seconds(
            float(start_station["latitude"]),
            float(start_station["longitude"]),
            float(end_station["latitude"]),
            float(end_station["longitude"]),
        )
        ratio = clamp_ratio(1 - (int(time_to_station_raw) / segment_travel_seconds))
        latitude, longitude = coordinate_between_points(
            float(start_station["latitude"]),
            float(start_station["longitude"]),
            float(end_station["latitude"]),
            float(end_station["longitude"]),
            ratio,
        )

        accepted_candidates.append(
            (
                (graph_distance or 0, int(time_to_station_raw)),
                StationArrivalTrain(
                    id=vehicle_id,
                    direction=str(prediction.get("direction") or "unknown"),
                    display_direction=derive_display_direction(
                        prediction.get("platformName"),
                        str(prediction.get("direction") or "unknown"),
                    ),
                    destination_name=(
                        str(prediction.get("destinationName")).strip()
                        if prediction.get("destinationName")
                        and str(prediction.get("destinationName")).strip()
                        else str(end_station["name"])
                    ),
                    current_location=current_location or "Unknown",
                    expected_arrival=str(prediction.get("expectedArrival") or ""),
                    time_to_station=int(time_to_station_raw),
                    latitude=round(latitude, 6),
                    longitude=round(longitude, 6),
                    segment_start_id=str(start_station["id"]),
                    segment_start_name=str(start_station["name"]),
                    segment_end_id=str(end_station["id"]),
                    segment_end_name=str(end_station["name"]),
                    segment_travel_seconds=segment_travel_seconds,
                    next_station_id=str(next_station_id),
                    status="live",
                ),
                StationArrivalPredictionDebug(
                    vehicle_id=vehicle_id,
                    time_to_station=int(time_to_station_raw),
                    current_location=current_location,
                    next_station_id=next_station_id,
                    segment_start_id=str(start_station["id"]),
                    segment_start_name=str(start_station["name"]),
                    segment_end_id=str(end_station["id"]),
                    segment_end_name=str(end_station["name"]),
                    graph_distance=graph_distance,
                    rejection_reason=None,
                    used_fallback_segment=used_fallback_segment,
                ),
            )
        )

    accepted_candidates.sort(key=lambda item: item[0])
    accepted_predictions: list[StationArrivalPredictionDebug] = []
    trains: list[StationArrivalTrain] = []
    for index, (_, train, debug_entry) in enumerate(accepted_candidates):
        if index < MAX_STATION_TRAINS:
            trains.append(train)
            accepted_predictions.append(debug_entry)
            continue
        rejected_predictions.append(
            StationArrivalPredictionDebug(
                vehicle_id=debug_entry.vehicle_id,
                time_to_station=debug_entry.time_to_station,
                current_location=debug_entry.current_location,
                next_station_id=debug_entry.next_station_id,
                segment_start_id=debug_entry.segment_start_id,
                segment_start_name=debug_entry.segment_start_name,
                segment_end_id=debug_entry.segment_end_id,
                segment_end_name=debug_entry.segment_end_name,
                graph_distance=debug_entry.graph_distance,
                rejection_reason="beyond_visible_limit",
                used_fallback_segment=debug_entry.used_fallback_segment,
            )
        )

    return trains, accepted_predictions, rejected_predictions


def build_station_arrivals(line_id: str, station_id: str, station_name: str) -> StationArrivalsOut:
    generated_at = datetime.now(UTC).isoformat()

    network = fetch_route_network(line_id)
    if network is None:
        return StationArrivalsOut(
            station_id=station_id,
            station_name=station_name,
            generated_at=generated_at,
            mode="simulated",
            trains=[],
        )

    stations_by_id = network["stations_by_id"]
    stations_by_name = network["stations_by_name"]
    sequences = network["sequences"]
    adjacent_segments = station_adjacent_segments(station_id, stations_by_id, sequences)

    if not live_mode_enabled():
        return simulated_station_arrivals(
            station_id, station_name, stations_by_id, sequences
        )

    cache_key = f"{line_id}:{station_id}"
    arrivals_stop_id = resolve_arrivals_stop_id(line_id, station_id)
    cached_live = _station_arrivals_live_cache.get(cache_key)
    cached_live_time = _station_arrivals_live_cache_time.get(cache_key)
    has_fresh_cached_live = bool(
        cached_live
        and cached_live_time
        and time() - cached_live_time < STATION_ARRIVALS_LIVE_CACHE_TTL_SECONDS
    )

    try:
        predictions = fetch_arrivals_for_stop(line_id, arrivals_stop_id)
    except httpx.HTTPError:
        if has_fresh_cached_live and cached_live is not None:
            return cached_live
        return simulated_station_arrivals(
            station_id, station_name, stations_by_id, sequences
        )

    trains, _, _ = evaluate_live_station_predictions(
        line_id=line_id,
        station_id=station_id,
        predictions=predictions,
        stations_by_id=stations_by_id,
        stations_by_name=stations_by_name,
        sequences=sequences,
    )

    if not trains:
        if has_fresh_cached_live and cached_live is not None:
            return cached_live
        return simulated_station_arrivals(
            station_id, station_name, stations_by_id, sequences
        )

    live_arrivals = StationArrivalsOut(
        station_id=station_id,
        station_name=station_name,
        generated_at=generated_at,
        mode="live",
        trains=trains,
    )
    _station_arrivals_live_cache[cache_key] = live_arrivals
    _station_arrivals_live_cache_time[cache_key] = time()
    return live_arrivals


def build_station_arrivals_debug(
    line_id: str, station_id: str, station_name: str
) -> StationArrivalsDebugOut:
    network = fetch_route_network(line_id)
    route_network_available = network is not None
    adjacent_segment_count = 0
    if network is not None:
        adjacent_segment_count = len(
            station_adjacent_segments(
                station_id, network["stations_by_id"], network["sequences"]
            )
        )

    mapped_tfl_stop_point_id = resolve_arrivals_stop_id(line_id, station_id)
    live_fetch_ok = False
    live_fetch_error: str | None = None
    live_prediction_count = 0
    accepted_predictions: list[StationArrivalPredictionDebug] = []
    rejected_predictions: list[StationArrivalPredictionDebug] = []
    returned_mode = "simulated"
    returned_train_count = 0

    if live_mode_enabled():
        try:
            predictions = fetch_arrivals_for_stop(line_id, mapped_tfl_stop_point_id)
            live_fetch_ok = True
            live_prediction_count = len(predictions)
            if network is not None:
                _, accepted_predictions, rejected_predictions = (
                    evaluate_live_station_predictions(
                        line_id=line_id,
                        station_id=station_id,
                        predictions=predictions,
                        stations_by_id=network["stations_by_id"],
                        stations_by_name=network["stations_by_name"],
                        sequences=network["sequences"],
                    )
                )
        except httpx.HTTPError as exc:
            live_fetch_error = f"{type(exc).__name__}: {exc}"

    arrivals = build_station_arrivals(line_id, station_id, station_name)
    returned_mode = arrivals.mode
    returned_train_count = len(arrivals.trains)
    return StationArrivalsDebugOut(
        station_id=station_id,
        station_name=station_name,
        mapped_tfl_stop_point_id=mapped_tfl_stop_point_id,
        candidate_stop_point_ids=stop_point_candidates(line_id, station_id),
        live_mode_enabled=live_mode_enabled(),
        has_tfl_key=bool(TFL_APP_KEY),
        route_network_available=route_network_available,
        adjacent_segment_count=adjacent_segment_count,
        live_fetch_ok=live_fetch_ok,
        live_fetch_error=live_fetch_error,
        live_prediction_count=live_prediction_count,
        returned_mode=returned_mode,
        returned_train_count=returned_train_count,
        accepted_predictions=accepted_predictions,
        rejected_predictions=rejected_predictions,
    )


def parse_current_location(
    current_location: str, next_station_name: str, stations_by_name: dict[str, dict[str, object]]
) -> tuple[dict[str, object], dict[str, object]] | None:
    def resolve_station_fragment(fragment: str) -> dict[str, object] | None:
        cleaned = re.sub(r"\([^)]*\)", " ", fragment)
        cleaned = re.sub(
            r"\b(platform|plat|siding|sidings|depot|track|line)\b.*$",
            "",
            cleaned,
            flags=re.IGNORECASE,
        )
        cleaned = cleaned.replace("towards", " ").replace("for", " ")
        direct = stations_by_name.get(normalise_station_name(cleaned))
        if direct:
            return direct

        normalized_fragment = normalise_station_name(cleaned)
        if not normalized_fragment:
            return None

        for station_key in sorted(stations_by_name.keys(), key=len, reverse=True):
            if re.search(
                rf"(?<![a-z0-9]){re.escape(station_key)}(?![a-z0-9])",
                normalized_fragment,
            ):
                return stations_by_name[station_key]
        return None

    def orient_segment(
        start: dict[str, object], end: dict[str, object]
    ) -> tuple[dict[str, object], dict[str, object]]:
        next_normalised = normalise_station_name(next_station_name)
        if normalise_station_name(str(start["name"])) == next_normalised:
            return end, start
        if normalise_station_name(str(end["name"])) == next_normalised:
            return start, end
        return start, end

    if not current_location:
        return None

    location_text = current_location.strip()
    if location_text.lower().startswith("at "):
        station_name = location_text[3:].strip()
        station = resolve_station_fragment(station_name)
        if station:
            return station, station
        return None

    if location_text.lower().startswith("left "):
        station_name = location_text[5:].strip()
        station = resolve_station_fragment(station_name)
        if station:
            return station, station
        return None

    between_match = re.match(
        r"^between\s+(.+?)\s+and\s+(.+?)(?:\s*[-,;].*)?$",
        location_text,
        flags=re.IGNORECASE,
    )
    if between_match:
        start = resolve_station_fragment(between_match.group(1).strip())
        end = resolve_station_fragment(between_match.group(2).strip())
        if start and end:
            return orient_segment(start, end)

    normalized_location = normalise_station_name(location_text)
    mentioned_station_keys: list[str] = []
    for station_key in sorted(stations_by_name.keys(), key=len, reverse=True):
        if re.search(
            rf"(?<![a-z0-9]){re.escape(station_key)}(?![a-z0-9])",
            normalized_location,
        ):
            if station_key not in mentioned_station_keys:
                mentioned_station_keys.append(station_key)

    if len(mentioned_station_keys) >= 2:
        start = stations_by_name[mentioned_station_keys[0]]
        end = stations_by_name[mentioned_station_keys[1]]
        return orient_segment(start, end)
    if len(mentioned_station_keys) == 1 and any(
        token in normalized_location for token in ("at ", "approaching", "near ")
    ):
        station = stations_by_name[mentioned_station_keys[0]]
        return station, station

    return None


def fallback_segment_from_sequences(
    next_station_id: str,
    destination_id: str | None,
    direction: str,
    stations_by_id: dict[str, dict[str, object]],
    sequences: list[dict[str, object]],
) -> tuple[dict[str, object], dict[str, object]] | None:
    def direction_bound(direction_text: str) -> str | None:
        lowered = direction_text.lower()
        for bound in ("eastbound", "westbound", "northbound", "southbound"):
            if bound in lowered:
                return bound
        return None

    def segment_bound(start: dict[str, object], end: dict[str, object]) -> str:
        delta_lon = float(end["longitude"]) - float(start["longitude"])
        delta_lat = float(end["latitude"]) - float(start["latitude"])
        if abs(delta_lon) >= abs(delta_lat):
            return "eastbound" if delta_lon >= 0 else "westbound"
        return "northbound" if delta_lat >= 0 else "southbound"

    best_sequence: dict[str, object] | None = None
    for sequence in sequences:
        stop_ids = sequence["stop_ids"]
        if next_station_id not in stop_ids:
            continue
        if destination_id and destination_id in stop_ids:
            best_sequence = sequence
            break
        if best_sequence is None:
            best_sequence = sequence

    if not best_sequence:
        return None

    stop_ids = best_sequence["stop_ids"]
    stop_index = stop_ids.index(next_station_id)

    # Prefer explicit cardinal platform direction when destination station cannot be resolved.
    if destination_id is None:
        bound_hint = direction_bound(direction)
        if bound_hint:
            candidate_segments: list[tuple[dict[str, object], dict[str, object]]] = []
            if stop_index - 1 >= 0:
                previous_station = stations_by_id.get(stop_ids[stop_index - 1])
                next_station = stations_by_id.get(stop_ids[stop_index])
                if previous_station and next_station:
                    candidate_segments.append((previous_station, next_station))
            if stop_index + 1 < len(stop_ids):
                next_neighbor = stations_by_id.get(stop_ids[stop_index + 1])
                next_station = stations_by_id.get(stop_ids[stop_index])
                if next_neighbor and next_station:
                    candidate_segments.append((next_neighbor, next_station))
            for candidate_start, candidate_end in candidate_segments:
                if segment_bound(candidate_start, candidate_end) == bound_hint:
                    return candidate_start, candidate_end

    if destination_id and destination_id in stop_ids:
        destination_index = stop_ids.index(destination_id)
        moving_towards_higher_index = destination_index > stop_index
    else:
        moving_towards_higher_index = direction == "outbound"

    if moving_towards_higher_index:
        previous_index = max(stop_index - 1, 0)
        start_id = stop_ids[previous_index]
        end_id = stop_ids[stop_index]
    else:
        next_index = min(stop_index + 1, len(stop_ids) - 1)
        start_id = stop_ids[next_index]
        end_id = stop_ids[stop_index]

    start = stations_by_id.get(start_id)
    end = stations_by_id.get(end_id)
    if not start or not end:
        return None
    return start, end


def resolve_non_degenerate_segment(
    segment: tuple[dict[str, object], dict[str, object]] | None,
    *,
    time_to_station: int,
    next_station_id: str | None,
    destination_id: str | None,
    direction: str,
    stations_by_id: dict[str, dict[str, object]],
    sequences: list[dict[str, object]],
) -> tuple[tuple[dict[str, object], dict[str, object]] | None, bool]:
    if (
        segment is not None
        and str(segment[0]["id"]) == str(segment[1]["id"])
        and time_to_station > AT_STATION_HOLD_MAX_SECONDS
        and next_station_id
    ):
        fallback = fallback_segment_from_sequences(
            next_station_id=str(next_station_id),
            destination_id=destination_id,
            direction=direction,
            stations_by_id=stations_by_id,
            sequences=sequences,
        )
        if fallback and str(fallback[0]["id"]) != str(fallback[1]["id"]):
            return fallback, True
    return segment, False


def fetch_live_movement(line_id: str, _: list[Station]) -> MovementOut | None:
    network = fetch_route_network(line_id)
    if network is None:
        return None

    stations_by_id = network["stations_by_id"]
    stations_by_name = network["stations_by_name"]
    stop_ids = list(
        dict.fromkeys(
            resolve_arrivals_stop_id(line_id, str(stop_id)) for stop_id in network["stop_ids"]
        )
    )
    sequences = network["sequences"]
    candidates: dict[str, dict[str, object]] = {}

    try:
        with ThreadPoolExecutor(max_workers=8) as executor:
            futures = {
                executor.submit(fetch_arrivals_for_stop, line_id, stop_id): stop_id
                for stop_id in stop_ids
            }
            for future in as_completed(futures):
                predictions = future.result()
                for prediction in predictions:
                    vehicle_id = prediction.get("vehicleId")
                    time_to_station = prediction.get("timeToStation")
                    destination_name = prediction.get("destinationName") or ""
                    next_station_id = resolve_local_station_id(
                        line_id,
                        str(prediction.get("naptanId"))
                    )
                    if not vehicle_id or time_to_station is None:
                        continue

                    existing = candidates.get(vehicle_id)
                    if existing and int(existing["time_to_station"]) <= int(time_to_station):
                        continue

                    candidates[vehicle_id] = {
                        "station_id": next_station_id,
                        "time_to_station": int(time_to_station),
                        "destination_name": destination_name,
                        "destination_id": resolve_destination_station_id(
                            line_id=line_id,
                            destination_naptan_id=(
                                str(prediction.get("destinationNaptanId"))
                                if prediction.get("destinationNaptanId")
                                else None
                            ),
                            destination_name=(
                                str(prediction.get("destinationName"))
                                if prediction.get("destinationName")
                                else None
                            ),
                            stations_by_id=stations_by_id,
                            stations_by_name=stations_by_name,
                        ),
                        "direction": prediction.get("direction") or "outbound",
                        "platform_name": prediction.get("platformName") or "",
                        "current_location": prediction.get("currentLocation") or "",
                    }
    except (httpx.HTTPError, RuntimeError):
        return None

    if not candidates:
        return None

    trains: list[MovementTrain] = []
    for vehicle_id, candidate in list(candidates.items())[:MAX_LIVE_TRAINS]:
        next_station = stations_by_id.get(str(candidate["station_id"]))
        if not next_station:
            continue

        segment = parse_current_location(
            str(candidate["current_location"]),
            str(next_station["name"]),
            stations_by_name,
        )
        if (
            segment is not None
            and str(segment[0]["id"]) == str(segment[1]["id"])
            and (
                str(candidate["current_location"]).strip().lower().startswith("at ")
                or str(candidate["current_location"]).strip().lower().startswith("left ")
            )
            and str(segment[0]["id"]) != str(candidate["station_id"])
        ):
            deterministic_adjacent = adjacent_segment_between(
                str(segment[0]["id"]),
                str(candidate["station_id"]),
                stations_by_id,
                sequences,
            )
            if deterministic_adjacent is None:
                segment = None
            else:
                segment = deterministic_adjacent
        if segment is not None and not segment_contains_station(
            segment, str(candidate["station_id"])
        ):
            segment = None
        if segment is None:
            segment = fallback_segment_from_sequences(
                next_station_id=str(candidate["station_id"]),
                destination_id=str(candidate["destination_id"]) if candidate.get("destination_id") else None,
                direction=str(
                    candidate.get("platform_name")
                    or candidate.get("direction")
                    or "outbound"
                ),
                stations_by_id=stations_by_id,
                sequences=sequences,
            )
        segment, _ = resolve_non_degenerate_segment(
            segment,
            time_to_station=int(candidate["time_to_station"]),
            next_station_id=str(candidate["station_id"]),
            destination_id=str(candidate["destination_id"]) if candidate.get("destination_id") else None,
            direction=str(
                candidate.get("platform_name")
                or candidate.get("direction")
                or "outbound"
            ),
            stations_by_id=stations_by_id,
            sequences=sequences,
        )
        if segment is None:
            start_station = next_station
            end_station = next_station
        else:
            start_station, end_station = segment

        ratio = clamp_ratio(1 - (int(candidate["time_to_station"]) / LIVE_SEGMENT_TRAVEL_SECONDS))
        latitude, longitude = coordinate_between_points(
            float(start_station["latitude"]),
            float(start_station["longitude"]),
            float(end_station["latitude"]),
            float(end_station["longitude"]),
            ratio,
        )

        trains.append(
            MovementTrain(
                id=str(vehicle_id),
                direction=str(candidate["direction"]),
                progress=round(ratio, 3),
                latitude=round(latitude, 6),
                longitude=round(longitude, 6),
                next_station_id=str(next_station["id"]),
                status="live",
            )
        )

    if not trains:
        return None

    return MovementOut(
        line_id=line_id,
        generated_at=datetime.now(UTC).isoformat(),
        mode="live",
        trains=trains,
    )


def get_cached_or_live_movement(line_id: str, stations: list[Station]) -> MovementOut:
    cached = _movement_cache.get(line_id)
    cache_time = _movement_cache_time.get(line_id, 0.0)
    if cached and time() - cache_time < MOVEMENT_CACHE_TTL_SECONDS:
        return cached

    if live_mode_enabled():
        live_movement = fetch_live_movement(line_id, stations)
        if live_movement is not None:
            _movement_cache[line_id] = live_movement
            _movement_cache_time[line_id] = time()
            return live_movement

    simulated = movement_snapshot(line_id, stations)
    _movement_cache[line_id] = simulated
    _movement_cache_time[line_id] = time()
    return simulated


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/api/v1/lines/{line_id}", response_model=LineOut)
def get_line(line_id: str, session: Session = Depends(session_dependency)) -> LineOut:
    line = session.get(Line, line_id)
    line_meta = LINE_CATALOG.get(line_id)
    if not line and not line_meta:
        raise HTTPException(status_code=404, detail="Line not found")

    network = fetch_route_network(line_id)
    operational_stations: list[OperationalStop] = []
    operational_paths: list[list[Coordinate]] = []
    if network is not None:
        operational_stations = [
            OperationalStop(
                id=str(station["id"]),
                name=str(station["name"]),
                latitude=float(station["latitude"]),
                longitude=float(station["longitude"]),
            )
            for station in network["stations_by_id"].values()
        ]
        for line_string in network.get("line_strings", []):
            parsed_segments = json.loads(line_string)
            for segment in parsed_segments:
                operational_paths.append(
                    [
                        Coordinate(latitude=float(point[1]), longitude=float(point[0]))
                        for point in segment
                    ]
                )

    line_name = line.name if line else str(line_meta["name"])
    line_color = line.color if line else str(line_meta["color"])
    line_summary = line.summary if line else str(line_meta["summary"])
    line_geometry = (
        [Coordinate(**coordinate) for coordinate in build_geometry()]
        if line_id == LINE["id"]
        else []
    )

    return LineOut(
        id=line_id,
        name=line_name,
        color=line_color,
        summary=line_summary,
        geometry=line_geometry,
        operational_stations=operational_stations,
        operational_paths=operational_paths,
    )


@app.get("/api/v1/lines/{line_id}/stations", response_model=list[StationSummary])
def get_line_stations(
    line_id: str, session: Session = Depends(session_dependency)
) -> list[StationSummary]:
    stations = session.scalars(
        select(Station).where(Station.line_id == line_id).order_by(Station.sequence.asc())
    ).all()
    if stations:
        return [serialise_station(station) for station in stations]

    line_meta = LINE_CATALOG.get(line_id)
    network = fetch_route_network(line_id)
    if not line_meta or not network:
        raise HTTPException(status_code=404, detail="Line not found")

    sorted_stations = sorted(
        network["stations_by_id"].values(), key=lambda station: str(station["name"])
    )
    return [
        StationSummary(
            id=str(station["id"]),
            slug=normalise_station_name(str(station["name"])).replace(" ", "-"),
            name=str(station["name"]),
            latitude=float(station["latitude"]),
            longitude=float(station["longitude"]),
            sequence=index + 1,
            borough="Unknown",
            locality="London",
            opened="Unknown",
            line_role="Operational station",
        )
        for index, station in enumerate(sorted_stations)
    ]


@app.get("/api/v1/stations/{station_id}", response_model=StationDetail)
def get_station(
    station_id: str, session: Session = Depends(session_dependency)
) -> StationDetail:
    station = session.get(Station, station_id)
    if not station:
        raise HTTPException(status_code=404, detail="Station not found")

    history = session.scalars(
        select(HistoricalEvent)
        .where(HistoricalEvent.station_id == station_id)
        .order_by(HistoricalEvent.id.asc())
    ).all()

    return StationDetail(
        **serialise_station(station).model_dump(),
        line_id=station.line_id,
        history=[HistoricalEventOut.model_validate(event, from_attributes=True) for event in history],
    )


@app.get("/api/v1/stations/{station_id}/history", response_model=list[HistoricalEventOut])
def get_station_history(
    station_id: str, session: Session = Depends(session_dependency)
) -> list[HistoricalEventOut]:
    station = session.get(Station, station_id)
    if not station:
        raise HTTPException(status_code=404, detail="Station not found")

    history = session.scalars(
        select(HistoricalEvent)
        .where(HistoricalEvent.station_id == station_id)
        .order_by(HistoricalEvent.id.asc())
    ).all()
    return [HistoricalEventOut.model_validate(event, from_attributes=True) for event in history]


@app.get("/api/v1/stations/{station_id}/arrivals", response_model=StationArrivalsOut)
def get_station_arrivals(
    station_id: str,
    line_id: str = Query(default="metropolitan"),
    session: Session = Depends(session_dependency),
) -> StationArrivalsOut:
    station = session.get(Station, station_id)
    if station and station.line_id == line_id:
        return build_station_arrivals(line_id, station.id, station.name)

    network = fetch_route_network(line_id)
    if network and station_id in network["stations_by_id"]:
        network_station = network["stations_by_id"][station_id]
        return build_station_arrivals(
            line_id, str(network_station["id"]), str(network_station["name"])
        )

    raise HTTPException(status_code=404, detail="Station not found")


@app.get(
    "/api/v1/debug/stations/{station_id}/arrivals",
    response_model=StationArrivalsDebugOut,
)
def get_station_arrivals_debug(
    station_id: str,
    line_id: str = Query(default="metropolitan"),
    session: Session = Depends(session_dependency),
) -> StationArrivalsDebugOut:
    station = session.get(Station, station_id)
    if station and station.line_id == line_id:
        return build_station_arrivals_debug(line_id, station.id, station.name)

    network = fetch_route_network(line_id)
    if network and station_id in network["stations_by_id"]:
        network_station = network["stations_by_id"][station_id]
        return build_station_arrivals_debug(
            line_id, str(network_station["id"]), str(network_station["name"])
        )

    raise HTTPException(status_code=404, detail="Station not found")


@app.get("/api/v1/lines/{line_id}/movement", response_model=MovementOut)
def get_line_movement(
    line_id: str, session: Session = Depends(session_dependency)
) -> MovementOut:
    stations = session.scalars(
        select(Station).where(Station.line_id == line_id).order_by(Station.sequence.asc())
    ).all()
    if not stations:
        raise HTTPException(status_code=404, detail="Line not found")
    return get_cached_or_live_movement(line_id, stations)
