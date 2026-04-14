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

from fastapi import Depends, FastAPI, HTTPException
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
    StationArrivalTrain,
    StationArrivalsDebugOut,
    StationDetail,
    StationSummary,
)
from .seed_data import HISTORY, LINE, STATIONS, build_geometry

load_dotenv(Path(__file__).resolve().parents[1] / ".env")
ROUTE_SNAPSHOT_PATH = Path(__file__).resolve().parents[1] / "data" / "metropolitan_route_snapshot.json"
STOP_POINT_MAP_PATH = Path(__file__).resolve().parents[1] / "data" / "metropolitan_stop_point_map.json"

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
MAX_STATION_TRAINS = int(os.getenv("MAX_STATION_TRAINS", "5"))

_movement_cache: dict[str, MovementOut] = {}
_movement_cache_time: dict[str, float] = {}
_route_cache: dict[str, dict[str, object]] = {}
_route_cache_time: dict[str, float] = {}
_stop_point_map_cache: dict[str, object] | None = None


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


def movement_snapshot(stations: list[Station]) -> MovementOut:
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
        line_id=LINE["id"],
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


def load_stop_point_map() -> dict[str, object]:
    global _stop_point_map_cache

    if _stop_point_map_cache is not None:
        return _stop_point_map_cache

    if not STOP_POINT_MAP_PATH.exists():
        _stop_point_map_cache = {"stations": {}}
        return _stop_point_map_cache

    _stop_point_map_cache = json.loads(STOP_POINT_MAP_PATH.read_text())
    return _stop_point_map_cache


def stop_point_station_entries() -> dict[str, dict[str, object]]:
    payload = load_stop_point_map()
    stations = payload.get("stations", {})
    if not isinstance(stations, dict):
        return {}
    return stations


def resolve_arrivals_stop_id(local_station_id: str) -> str:
    entry = stop_point_station_entries().get(local_station_id)
    if not entry:
        return local_station_id
    return str(entry.get("tfl_stop_point_id") or local_station_id)


def stop_point_candidates(local_station_id: str) -> list[str]:
    entry = stop_point_station_entries().get(local_station_id)
    if not entry:
        return [local_station_id]

    candidates = list(entry.get("candidate_stop_point_ids", []))
    canonical = str(entry.get("tfl_stop_point_id") or local_station_id)
    if canonical not in candidates:
        candidates.insert(0, canonical)
    return candidates


def resolve_local_station_id(candidate_station_id: str | None) -> str | None:
    if candidate_station_id is None:
        return None

    entries = stop_point_station_entries()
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
    candidate_station_id: str | None,
    candidate_station_name: str | None,
    stations_by_name: dict[str, dict[str, object]],
) -> str | None:
    resolved_id = resolve_local_station_id(candidate_station_id)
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


def fetch_route_network() -> dict[str, object] | None:
    cached = _route_cache.get(LINE["id"])
    cache_time = _route_cache_time.get(LINE["id"], 0.0)
    if cached and time() - cache_time < ROUTE_CACHE_TTL_SECONDS:
        return cached

    payload: dict[str, object] | None = None
    try:
        with httpx.Client(timeout=8.0) as client:
            response = client.get(
                f"{TFL_API_BASE}/Line/{LINE['id']}/Route/Sequence/all",
                params={**tfl_query_params(), "serviceTypes": "Regular"},
            )
            response.raise_for_status()
            payload = response.json()
    except httpx.HTTPError:
        if ROUTE_SNAPSHOT_PATH.exists():
            payload = json.loads(ROUTE_SNAPSHOT_PATH.read_text())
        else:
            return cached

    stations_by_id: dict[str, dict[str, object]] = {}
    stations_by_name: dict[str, dict[str, object]] = {}
    for station in payload.get("stations", []):
        local_station_id = resolve_local_station_id(str(station["id"]))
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
                resolve_local_station_id(str(stop_id)) for stop_id in sequence.get("stop_ids", [])
            ]
        else:
            stop_ids = [
                resolve_route_station_id(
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
    _route_cache[LINE["id"]] = network
    _route_cache_time[LINE["id"]] = time()
    return network


def fetch_arrivals_for_stop(stop_id: str) -> list[dict[str, object]]:
    with httpx.Client(timeout=6.0) as client:
        response = client.get(
            f"{TFL_API_BASE}/Line/{LINE['id']}/Arrivals/{stop_id}",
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


def build_station_arrivals(station_id: str, station_name: str) -> StationArrivalsOut:
    generated_at = datetime.now(UTC).isoformat()

    network = fetch_route_network()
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

    arrivals_stop_id = resolve_arrivals_stop_id(station_id)

    try:
        predictions = fetch_arrivals_for_stop(arrivals_stop_id)
    except httpx.HTTPError:
        return simulated_station_arrivals(
            station_id, station_name, stations_by_id, sequences
        )

    ordered_predictions = sorted(
        predictions,
        key=lambda prediction: int(prediction.get("timeToStation", 10**9)),
    )

    trains: list[StationArrivalTrain] = []
    seen_vehicle_ids: set[str] = set()
    for prediction in ordered_predictions:
        vehicle_id = prediction.get("vehicleId")
        time_to_station = prediction.get("timeToStation")
        if not vehicle_id or time_to_station is None:
            continue
        if int(time_to_station) > STATION_APPROACH_WINDOW_SECONDS:
            continue
        if str(vehicle_id) in seen_vehicle_ids:
            continue
        seen_vehicle_ids.add(str(vehicle_id))

        next_station_id = resolve_local_station_id(str(prediction.get("naptanId")))
        next_station = stations_by_id.get(str(next_station_id))
        if not next_station:
            continue

        segment = parse_current_location(
            str(prediction.get("currentLocation") or ""),
            str(next_station["name"]),
            stations_by_name,
        )
        parsed_current_location = bool(str(prediction.get("currentLocation") or "").strip())
        if segment is not None and not segment_contains_station(segment, station_id):
            continue
        if segment is None and not parsed_current_location:
            segment = fallback_segment_from_sequences(
                next_station_id=str(next_station_id),
                destination_id=resolve_local_station_id(
                    str(prediction.get("destinationNaptanId"))
                )
                if prediction.get("destinationNaptanId")
                else None,
                direction=str(prediction.get("direction") or "outbound"),
                stations_by_id=stations_by_id,
                sequences=sequences,
            )
        if not segment_contains_station(segment, station_id):
            segment = None

        if segment is None:
            continue

        start_station, end_station = segment
        segment_travel_seconds = estimate_segment_travel_seconds(
            float(start_station["latitude"]),
            float(start_station["longitude"]),
            float(end_station["latitude"]),
            float(end_station["longitude"]),
        )
        ratio = clamp_ratio(1 - (int(time_to_station) / segment_travel_seconds))
        latitude, longitude = coordinate_between_points(
            float(start_station["latitude"]),
            float(start_station["longitude"]),
            float(end_station["latitude"]),
            float(end_station["longitude"]),
            ratio,
        )

        trains.append(
            StationArrivalTrain(
                id=str(vehicle_id),
                direction=str(prediction.get("direction") or "unknown"),
                display_direction=derive_display_direction(
                    prediction.get("platformName"),
                    str(prediction.get("direction") or "unknown"),
                ),
                destination_name=str(prediction.get("destinationName") or "Unknown"),
                current_location=str(prediction.get("currentLocation") or "Unknown"),
                expected_arrival=str(prediction.get("expectedArrival") or ""),
                time_to_station=int(time_to_station),
                latitude=round(latitude, 6),
                longitude=round(longitude, 6),
                segment_start_id=str(start_station["id"]),
                segment_start_name=str(start_station["name"]),
                segment_end_id=str(end_station["id"]),
                segment_end_name=str(end_station["name"]),
                segment_travel_seconds=segment_travel_seconds,
                next_station_id=str(next_station_id),
                status="live",
            )
        )

        if len(trains) >= MAX_STATION_TRAINS:
            break

    if not trains:
        return simulated_station_arrivals(
            station_id, station_name, stations_by_id, sequences
        )

    return StationArrivalsOut(
        station_id=station_id,
        station_name=station_name,
        generated_at=generated_at,
        mode="live",
        trains=trains,
    )


def build_station_arrivals_debug(
    station_id: str, station_name: str
) -> StationArrivalsDebugOut:
    network = fetch_route_network()
    route_network_available = network is not None
    adjacent_segment_count = 0
    if network is not None:
        adjacent_segment_count = len(
            station_adjacent_segments(
                station_id, network["stations_by_id"], network["sequences"]
            )
        )

    mapped_tfl_stop_point_id = resolve_arrivals_stop_id(station_id)
    live_fetch_ok = False
    live_fetch_error: str | None = None
    live_prediction_count = 0

    if live_mode_enabled():
        try:
            predictions = fetch_arrivals_for_stop(mapped_tfl_stop_point_id)
            live_fetch_ok = True
            live_prediction_count = len(predictions)
        except httpx.HTTPError as exc:
            live_fetch_error = f"{type(exc).__name__}: {exc}"

    arrivals = build_station_arrivals(station_id, station_name)
    return StationArrivalsDebugOut(
        station_id=station_id,
        station_name=station_name,
        mapped_tfl_stop_point_id=mapped_tfl_stop_point_id,
        candidate_stop_point_ids=stop_point_candidates(station_id),
        live_mode_enabled=live_mode_enabled(),
        has_tfl_key=bool(TFL_APP_KEY),
        route_network_available=route_network_available,
        adjacent_segment_count=adjacent_segment_count,
        live_fetch_ok=live_fetch_ok,
        live_fetch_error=live_fetch_error,
        live_prediction_count=live_prediction_count,
        returned_mode=arrivals.mode,
        returned_train_count=len(arrivals.trains),
    )


def parse_current_location(
    current_location: str, next_station_name: str, stations_by_name: dict[str, dict[str, object]]
) -> tuple[dict[str, object], dict[str, object]] | None:
    if not current_location:
        return None

    if current_location.startswith("At "):
        station_name = current_location.removeprefix("At ").strip()
        station = stations_by_name.get(normalise_station_name(station_name))
        if station:
            return station, station
        return None

    if current_location.startswith("Between "):
        pair = current_location.removeprefix("Between ").split(" and ")
        if len(pair) != 2:
            return None

        start_name, end_name = pair[0].strip(), pair[1].strip()
        start = stations_by_name.get(normalise_station_name(start_name))
        end = stations_by_name.get(normalise_station_name(end_name))
        next_normalised = normalise_station_name(next_station_name)

        if start and normalise_station_name(start_name) == next_normalised and end:
            return end, start
        if end and normalise_station_name(end_name) == next_normalised and start:
            return start, end
        if start and end:
            return start, end

    return None


def fallback_segment_from_sequences(
    next_station_id: str,
    destination_id: str | None,
    direction: str,
    stations_by_id: dict[str, dict[str, object]],
    sequences: list[dict[str, object]],
) -> tuple[dict[str, object], dict[str, object]] | None:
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


def fetch_live_movement(_: list[Station]) -> MovementOut | None:
    network = fetch_route_network()
    if network is None:
        return None

    stations_by_id = network["stations_by_id"]
    stations_by_name = network["stations_by_name"]
    stop_ids = list(
        dict.fromkeys(
            resolve_arrivals_stop_id(str(stop_id)) for stop_id in network["stop_ids"]
        )
    )
    sequences = network["sequences"]
    candidates: dict[str, dict[str, object]] = {}

    try:
        with ThreadPoolExecutor(max_workers=8) as executor:
            futures = {
                executor.submit(fetch_arrivals_for_stop, stop_id): stop_id for stop_id in stop_ids
            }
            for future in as_completed(futures):
                predictions = future.result()
                for prediction in predictions:
                    vehicle_id = prediction.get("vehicleId")
                    time_to_station = prediction.get("timeToStation")
                    destination_name = prediction.get("destinationName") or ""
                    next_station_id = resolve_local_station_id(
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
                        "destination_id": resolve_local_station_id(
                            str(prediction.get("destinationNaptanId"))
                        )
                        if prediction.get("destinationNaptanId")
                        else None,
                        "direction": prediction.get("direction") or "outbound",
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
        if segment is None:
            segment = fallback_segment_from_sequences(
                next_station_id=str(candidate["station_id"]),
                destination_id=str(candidate["destination_id"]) if candidate.get("destination_id") else None,
                direction=str(candidate["direction"]),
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
        line_id=LINE["id"],
        generated_at=datetime.now(UTC).isoformat(),
        mode="live",
        trains=trains,
    )


def get_cached_or_live_movement(stations: list[Station]) -> MovementOut:
    cached = _movement_cache.get(LINE["id"])
    cache_time = _movement_cache_time.get(LINE["id"], 0.0)
    if cached and time() - cache_time < MOVEMENT_CACHE_TTL_SECONDS:
        return cached

    if live_mode_enabled():
        live_movement = fetch_live_movement(stations)
        if live_movement is not None:
            _movement_cache[LINE["id"]] = live_movement
            _movement_cache_time[LINE["id"]] = time()
            return live_movement

    simulated = movement_snapshot(stations)
    _movement_cache[LINE["id"]] = simulated
    _movement_cache_time[LINE["id"]] = time()
    return simulated


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/api/v1/lines/{line_id}", response_model=LineOut)
def get_line(line_id: str, session: Session = Depends(session_dependency)) -> LineOut:
    line = session.get(Line, line_id)
    if not line:
        raise HTTPException(status_code=404, detail="Line not found")

    network = fetch_route_network()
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

    return LineOut(
        id=line.id,
        name=line.name,
        color=line.color,
        summary=line.summary,
        geometry=[Coordinate(**coordinate) for coordinate in build_geometry()],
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
    if not stations:
        raise HTTPException(status_code=404, detail="Line not found")

    return [serialise_station(station) for station in stations]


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
    station_id: str, session: Session = Depends(session_dependency)
) -> StationArrivalsOut:
    station = session.get(Station, station_id)
    if station:
        return build_station_arrivals(station.id, station.name)

    network = fetch_route_network()
    if network and station_id in network["stations_by_id"]:
        network_station = network["stations_by_id"][station_id]
        return build_station_arrivals(str(network_station["id"]), str(network_station["name"]))

    raise HTTPException(status_code=404, detail="Station not found")


@app.get(
    "/api/v1/debug/stations/{station_id}/arrivals",
    response_model=StationArrivalsDebugOut,
)
def get_station_arrivals_debug(
    station_id: str, session: Session = Depends(session_dependency)
) -> StationArrivalsDebugOut:
    station = session.get(Station, station_id)
    if station:
        return build_station_arrivals_debug(station.id, station.name)

    network = fetch_route_network()
    if network and station_id in network["stations_by_id"]:
        network_station = network["stations_by_id"][station_id]
        return build_station_arrivals_debug(
            str(network_station["id"]), str(network_station["name"])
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
    return get_cached_or_live_movement(stations)
