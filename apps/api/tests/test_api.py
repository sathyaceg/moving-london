from pathlib import Path
import sys

import pytest
from fastapi.testclient import TestClient

sys.path.append(str(Path(__file__).resolve().parents[1]))

import app.main as main
from app.main import app


@pytest.fixture
def client() -> TestClient:
    with TestClient(app) as test_client:
        yield test_client


def test_healthcheck(client: TestClient) -> None:
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_line_endpoint(client: TestClient) -> None:
    response = client.get("/api/v1/lines/metropolitan")
    payload = response.json()

    assert response.status_code == 200
    assert payload["id"] == "metropolitan"
    assert len(payload["geometry"]) >= 10


def test_station_detail_contains_history(client: TestClient) -> None:
    response = client.get("/api/v1/stations/HUBZFD")
    payload = response.json()

    assert response.status_code == 200
    assert payload["name"] == "Farringdon"
    assert payload["history"]


def test_movement_endpoint_returns_mode(client: TestClient) -> None:
    response = client.get("/api/v1/lines/metropolitan/movement")
    payload = response.json()

    assert response.status_code == 200
    assert payload["mode"] in {"simulated", "live"}
    assert payload["trains"]


def test_station_arrivals_endpoint(client: TestClient) -> None:
    response = client.get("/api/v1/stations/HUBZFD/arrivals")
    payload = response.json()

    assert response.status_code == 200
    assert payload["station_id"] == "HUBZFD"
    assert payload["mode"] in {"simulated", "live"}


def test_station_arrivals_returns_trains_for_any_station(client: TestClient) -> None:
    response = client.get("/api/v1/stations/940GZZLUFYR/arrivals")
    payload = response.json()

    assert response.status_code == 200
    assert payload["station_id"] == "940GZZLUFYR"
    assert payload["trains"]


def test_stop_point_mapping_resolves_hub_station_to_tfl_stop_id() -> None:
    assert main.resolve_arrivals_stop_id("HUBHOH") == "940GZZLUHOH"
    assert main.resolve_local_station_id("940GZZLUHOH") == "HUBHOH"


def test_station_arrivals_use_mapped_tfl_stop_id_for_live_fetch(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    called_stop_ids: list[str] = []

    def fake_live_mode_enabled() -> bool:
        return True

    def fake_fetch_arrivals_for_stop(stop_id: str) -> list[dict[str, object]]:
        called_stop_ids.append(stop_id)
        return []

    monkeypatch.setattr(main, "live_mode_enabled", fake_live_mode_enabled)
    monkeypatch.setattr(main, "fetch_arrivals_for_stop", fake_fetch_arrivals_for_stop)

    response = client.get("/api/v1/stations/HUBHOH/arrivals")
    payload = response.json()

    assert response.status_code == 200
    assert called_stop_ids == ["940GZZLUHOH"]
    assert payload["station_id"] == "HUBHOH"
    assert payload["trains"]


def test_station_arrivals_debug_endpoint_exposes_mapping_and_fetch_state(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fake_live_mode_enabled() -> bool:
        return True

    def fake_fetch_arrivals_for_stop(_: str) -> list[dict[str, object]]:
        return []

    monkeypatch.setattr(main, "live_mode_enabled", fake_live_mode_enabled)
    monkeypatch.setattr(main, "fetch_arrivals_for_stop", fake_fetch_arrivals_for_stop)

    response = client.get("/api/v1/debug/stations/HUBHOH/arrivals")
    payload = response.json()

    assert response.status_code == 200
    assert payload["station_id"] == "HUBHOH"
    assert payload["mapped_tfl_stop_point_id"] == "940GZZLUHOH"
    assert payload["live_mode_enabled"] is True
    assert payload["live_fetch_ok"] is True
    assert payload["live_prediction_count"] == 0
    assert payload["returned_train_count"] >= 1
    assert payload["accepted_predictions"] == []
    assert payload["rejected_predictions"] == []


def test_station_arrivals_keep_k_closest_live_trains_for_focused_station(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fake_live_mode_enabled() -> bool:
        return True

    def fake_fetch_arrivals_for_stop(_: str) -> list[dict[str, object]]:
        return [
            {
                "vehicleId": "touching-segment",
                "timeToStation": 120,
                "naptanId": "940GZZLUGPS",
                "destinationNaptanId": "940GZZLUALD",
                "destinationName": "Aldgate Underground Station",
                "direction": "outbound",
                "platformName": "Southbound - Platform 4",
                "currentLocation": "Between Baker Street and Great Portland Street",
                "expectedArrival": "2026-04-12T16:05:19Z",
            },
            {
                "vehicleId": "nearby-segment",
                "timeToStation": 150,
                "naptanId": "940GZZLUGPS",
                "destinationNaptanId": "940GZZLUALD",
                "destinationName": "Aldgate Underground Station",
                "direction": "outbound",
                "platformName": "Southbound - Platform 4",
                "currentLocation": "Between Finchley Road and Baker Street",
                "expectedArrival": "2026-04-12T16:05:49Z",
            },
            {
                "vehicleId": "too-far-future",
                "timeToStation": 1200,
                "naptanId": "940GZZLUGPS",
                "destinationNaptanId": "940GZZLUALD",
                "destinationName": "Aldgate Underground Station",
                "direction": "outbound",
                "platformName": "Southbound - Platform 4",
                "currentLocation": "Between Moorgate and Barbican",
                "expectedArrival": "2026-04-12T16:20:19Z",
            },
        ]

    monkeypatch.setattr(main, "live_mode_enabled", fake_live_mode_enabled)
    monkeypatch.setattr(main, "fetch_arrivals_for_stop", fake_fetch_arrivals_for_stop)

    response = client.get("/api/v1/stations/940GZZLUGPS/arrivals")
    payload = response.json()

    assert response.status_code == 200
    assert payload["mode"] == "live"
    assert [train["id"] for train in payload["trains"]] == [
        "touching-segment",
        "nearby-segment",
    ]
    assert payload["trains"][1]["segment_start_name"] == "Finchley Road"
    assert payload["trains"][0]["segment_travel_seconds"] >= 45


def test_station_arrivals_avoids_pinning_train_at_station_when_eta_is_large(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fake_live_mode_enabled() -> bool:
        return True

    def fake_fetch_arrivals_for_stop(_: str) -> list[dict[str, object]]:
        return [
            {
                "vehicleId": "at-station-but-far",
                "timeToStation": 420,
                "naptanId": "940GZZLUGPS",
                "destinationNaptanId": "940GZZLUALD",
                "destinationName": "Aldgate Underground Station",
                "direction": "outbound",
                "platformName": "Southbound - Platform 4",
                "currentLocation": "At Baker Street",
                "expectedArrival": "2026-04-12T16:10:19Z",
            }
        ]

    monkeypatch.setattr(main, "live_mode_enabled", fake_live_mode_enabled)
    monkeypatch.setattr(main, "fetch_arrivals_for_stop", fake_fetch_arrivals_for_stop)

    response = client.get("/api/v1/stations/940GZZLUGPS/arrivals")
    payload = response.json()

    assert response.status_code == 200
    assert payload["mode"] == "live"
    assert payload["trains"]
    assert payload["trains"][0]["segment_start_id"] != payload["trains"][0]["segment_end_id"]


def test_station_arrivals_debug_exposes_rejection_reasons(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fake_live_mode_enabled() -> bool:
        return True

    def fake_fetch_arrivals_for_stop(_: str) -> list[dict[str, object]]:
        return [
            {
                "vehicleId": "kept-train",
                "timeToStation": 90,
                "naptanId": "940GZZLUGPS",
                "destinationNaptanId": "940GZZLUALD",
                "destinationName": "Aldgate Underground Station",
                "direction": "outbound",
                "platformName": "Southbound - Platform 4",
                "currentLocation": "Between Baker Street and Great Portland Street",
                "expectedArrival": "2026-04-12T16:04:19Z",
            },
            {
                "vehicleId": "missing-segment",
                "timeToStation": 120,
                "naptanId": "NOT_A_REAL_STOP",
                "destinationNaptanId": "940GZZLUALD",
                "destinationName": "Aldgate Underground Station",
                "direction": "outbound",
                "platformName": "Southbound - Platform 4",
                "currentLocation": "Somewhere mysterious",
                "expectedArrival": "2026-04-12T16:05:19Z",
            },
            {
                "vehicleId": "late-train",
                "timeToStation": 999,
                "naptanId": "940GZZLUGPS",
                "destinationNaptanId": "940GZZLUALD",
                "destinationName": "Aldgate Underground Station",
                "direction": "outbound",
                "platformName": "Southbound - Platform 4",
                "currentLocation": "Between Moorgate and Barbican",
                "expectedArrival": "2026-04-12T16:19:19Z",
            },
        ]

    monkeypatch.setattr(main, "live_mode_enabled", fake_live_mode_enabled)
    monkeypatch.setattr(main, "fetch_arrivals_for_stop", fake_fetch_arrivals_for_stop)

    response = client.get("/api/v1/debug/stations/940GZZLUGPS/arrivals")
    payload = response.json()

    assert response.status_code == 200
    assert payload["returned_mode"] == "live"
    assert payload["returned_train_count"] == 1
    assert payload["accepted_predictions"][0]["vehicle_id"] == "kept-train"
    rejection_reasons = {item["vehicle_id"]: item["rejection_reason"] for item in payload["rejected_predictions"]}
    assert rejection_reasons["missing-segment"] == "unknown_next_station"
    assert rejection_reasons["late-train"] == "outside_station_window"


def test_station_arrivals_keeps_recent_live_snapshot_when_live_temporarily_empty(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fake_live_mode_enabled() -> bool:
        return True

    responses = [
        [
            {
                "vehicleId": "stable-live-train",
                "timeToStation": 120,
                "naptanId": "940GZZLUGPS",
                "destinationNaptanId": "940GZZLUALD",
                "destinationName": "Aldgate Underground Station",
                "direction": "outbound",
                "platformName": "Southbound - Platform 4",
                "currentLocation": "Between Baker Street and Great Portland Street",
                "expectedArrival": "2026-04-12T16:05:19Z",
            }
        ],
        [],
    ]

    def fake_fetch_arrivals_for_stop(_: str) -> list[dict[str, object]]:
        return responses.pop(0)

    monkeypatch.setattr(main, "live_mode_enabled", fake_live_mode_enabled)
    monkeypatch.setattr(main, "fetch_arrivals_for_stop", fake_fetch_arrivals_for_stop)

    first = client.get("/api/v1/stations/940GZZLUGPS/arrivals").json()
    second = client.get("/api/v1/stations/940GZZLUGPS/arrivals").json()

    assert first["mode"] == "live"
    assert [train["id"] for train in first["trains"]] == ["stable-live-train"]
    assert second["mode"] == "live"
    assert [train["id"] for train in second["trains"]] == ["stable-live-train"]


def test_parse_current_location_handles_platform_suffix_for_at_station() -> None:
    stations_by_name = {
        "baker street": {"id": "HUBBST", "name": "Baker Street"},
        "finchley road": {"id": "HUBFYR", "name": "Finchley Road"},
    }

    segment = main.parse_current_location(
        "At Baker Street Platform 4",
        "Great Portland Street",
        stations_by_name,
    )

    assert segment is not None
    assert str(segment[0]["id"]) == "HUBBST"
    assert str(segment[1]["id"]) == "HUBBST"


def test_parse_current_location_handles_between_with_trailing_context() -> None:
    stations_by_name = {
        "baker street": {"id": "HUBBST", "name": "Baker Street"},
        "finchley road": {"id": "HUBFYR", "name": "Finchley Road"},
    }

    segment = main.parse_current_location(
        "Between Finchley Road and Baker Street - Southbound",
        "Baker Street",
        stations_by_name,
    )

    assert segment is not None
    assert str(segment[0]["id"]) == "HUBFYR"
    assert str(segment[1]["id"]) == "HUBBST"


def test_parse_current_location_handles_free_text_station_mentions() -> None:
    stations_by_name = {
        "baker street": {"id": "HUBBST", "name": "Baker Street"},
        "finchley road": {"id": "HUBFYR", "name": "Finchley Road"},
    }

    segment = main.parse_current_location(
        "Departed Finchley Road for Baker Street",
        "Baker Street",
        stations_by_name,
    )

    assert segment is not None
    assert str(segment[0]["id"]) == "HUBFYR"
    assert str(segment[1]["id"]) == "HUBBST"


def test_fetch_route_network_normalises_live_tfl_ids_to_local_ids(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class FakeResponse:
        def raise_for_status(self) -> None:
            return None

        def json(self) -> dict[str, object]:
            return {
                "stations": [
                    {
                        "id": "940GZZLUHOH",
                        "name": "Harrow-on-the-Hill Underground Station",
                        "lat": 51.579197,
                        "lon": -0.337226,
                    },
                    {
                        "id": "940GZZLUNKP",
                        "name": "Northwick Park Underground Station",
                        "lat": 51.578481,
                        "lon": -0.318056,
                    },
                ],
                "stopPointSequences": [
                    {
                        "branchId": 11,
                        "direction": "outbound",
                        "stopPoint": [
                            {"id": "940GZZLUHOH"},
                            {"id": "940GZZLUNKP"},
                        ],
                    }
                ],
                "lineStrings": [],
            }

    class FakeClient:
        def __init__(self, *_: object, **__: object) -> None:
            pass

        def __enter__(self) -> "FakeClient":
            return self

        def __exit__(self, *_: object) -> None:
            return None

        def get(self, *_: object, **__: object) -> FakeResponse:
            return FakeResponse()

    main._route_cache.clear()
    main._route_cache_time.clear()
    monkeypatch.setattr(main.httpx, "Client", FakeClient)

    network = main.fetch_route_network()

    assert network is not None
    assert "HUBHOH" in network["stations_by_id"]
    assert network["sequences"][0]["stop_ids"][0] == "HUBHOH"


def test_fetch_route_network_resolves_sequence_ids_by_name_when_tfl_ids_mixed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class FakeResponse:
        def raise_for_status(self) -> None:
            return None

        def json(self) -> dict[str, object]:
            return {
                "stations": [
                    {
                        "id": "HUBAMR",
                        "name": "Amersham",
                        "lat": 51.674207,
                        "lon": -0.60759,
                    },
                    {
                        "id": "HUBCFO",
                        "name": "Chalfont & Latimer",
                        "lat": 51.668109,
                        "lon": -0.560519,
                    },
                ],
                "stopPointSequences": [
                    {
                        "branchId": 8,
                        "direction": "outbound",
                        "stopPoint": [
                            {"id": "940GZZLUAMS", "name": "Amersham Underground Station"},
                            {"id": "940GZZLUCAL", "name": "Chalfont & Latimer Underground Station"},
                        ],
                    }
                ],
                "lineStrings": [],
            }

    class FakeClient:
        def __init__(self, *_: object, **__: object) -> None:
            pass

        def __enter__(self) -> "FakeClient":
            return self

        def __exit__(self, *_: object) -> None:
            return None

        def get(self, *_: object, **__: object) -> FakeResponse:
            return FakeResponse()

    main._route_cache.clear()
    main._route_cache_time.clear()
    monkeypatch.setattr(main.httpx, "Client", FakeClient)

    network = main.fetch_route_network()

    assert network is not None
    assert network["sequences"][0]["stop_ids"] == ["HUBAMR", "HUBCFO"]
    adjacent = main.station_adjacent_segments(
        "HUBAMR", network["stations_by_id"], network["sequences"]
    )
    assert len(adjacent) == 1
