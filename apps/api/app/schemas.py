from pydantic import BaseModel


class Coordinate(BaseModel):
    latitude: float
    longitude: float


class OperationalStop(BaseModel):
    id: str
    name: str
    latitude: float
    longitude: float


class HistoricalEventOut(BaseModel):
    id: int
    title: str
    date_label: str
    category: str
    summary: str
    body: str


class StationSummary(BaseModel):
    id: str
    slug: str
    name: str
    latitude: float
    longitude: float
    sequence: int
    borough: str
    locality: str
    opened: str
    line_role: str


class StationDetail(StationSummary):
    line_id: str
    history: list[HistoricalEventOut]


class LineOut(BaseModel):
    id: str
    name: str
    color: str
    summary: str
    geometry: list[Coordinate]
    operational_stations: list[OperationalStop]
    operational_paths: list[list[Coordinate]]


class MovementTrain(BaseModel):
    id: str
    direction: str
    progress: float
    latitude: float
    longitude: float
    next_station_id: str
    status: str


class MovementOut(BaseModel):
    line_id: str
    generated_at: str
    mode: str
    trains: list[MovementTrain]


class StationArrivalTrain(BaseModel):
    id: str
    direction: str
    display_direction: str
    destination_name: str
    current_location: str
    expected_arrival: str
    time_to_station: int
    latitude: float
    longitude: float
    segment_start_id: str
    segment_start_name: str
    segment_end_id: str
    segment_end_name: str
    segment_travel_seconds: int
    next_station_id: str
    status: str


class StationArrivalsOut(BaseModel):
    station_id: str
    station_name: str
    generated_at: str
    mode: str
    trains: list[StationArrivalTrain]


class StationArrivalsDebugOut(BaseModel):
    station_id: str
    station_name: str
    mapped_tfl_stop_point_id: str
    candidate_stop_point_ids: list[str]
    live_mode_enabled: bool
    has_tfl_key: bool
    route_network_available: bool
    adjacent_segment_count: int
    live_fetch_ok: bool
    live_fetch_error: str | None
    live_prediction_count: int
    returned_mode: str
    returned_train_count: int
