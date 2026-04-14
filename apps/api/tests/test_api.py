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


def test_station_arrivals_skip_far_future_predictions_and_unresolved_segments(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fake_live_mode_enabled() -> bool:
        return True

    def fake_fetch_arrivals_for_stop(_: str) -> list[dict[str, object]]:
        return [
            {
                "vehicleId": "near-valid",
                "timeToStation": 120,
                "naptanId": "940GZZLUFYR",
                "destinationNaptanId": "940GZZLUALD",
                "destinationName": "Aldgate Underground Station",
                "direction": "outbound",
                "platformName": "Southbound - Platform 4",
                "currentLocation": "Between Wembley Park and Finchley Road",
                "expectedArrival": "2026-04-12T16:05:19Z",
            },
            {
                "vehicleId": "too-far",
                "timeToStation": 1200,
                "naptanId": "940GZZLUFYR",
                "destinationNaptanId": "940GZZLUALD",
                "destinationName": "Aldgate Underground Station",
                "direction": "outbound",
                "platformName": "Southbound - Platform 4",
                "currentLocation": "Between Wembley Park and Finchley Road",
                "expectedArrival": "2026-04-12T16:20:19Z",
            },
            {
                "vehicleId": "bad-segment",
                "timeToStation": 180,
                "naptanId": "940GZZLUFYR",
                "destinationNaptanId": "940GZZLUALD",
                "destinationName": "Aldgate Underground Station",
                "direction": "outbound",
                "platformName": "Southbound - Platform 4",
                "currentLocation": "Between Baker Street and Great Portland Street",
                "expectedArrival": "2026-04-12T16:06:19Z",
            },
        ]

    monkeypatch.setattr(main, "live_mode_enabled", fake_live_mode_enabled)
    monkeypatch.setattr(main, "fetch_arrivals_for_stop", fake_fetch_arrivals_for_stop)

    response = client.get("/api/v1/stations/940GZZLUFYR/arrivals")
    payload = response.json()

    assert response.status_code == 200
    assert payload["mode"] == "live"
    assert [train["id"] for train in payload["trains"]] == ["near-valid"]
    assert payload["trains"][0]["segment_travel_seconds"] >= 45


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
