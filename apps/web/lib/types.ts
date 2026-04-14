export type Coordinate = {
  latitude: number;
  longitude: number;
};

export type OperationalStop = {
  id: string;
  name: string;
  latitude: number;
  longitude: number;
};

export type HistoryEvent = {
  id: number;
  title: string;
  date_label: string;
  category: string;
  summary: string;
  body: string;
};

export type Station = {
  id: string;
  slug: string;
  name: string;
  latitude: number;
  longitude: number;
  sequence: number;
  borough: string;
  locality: string;
  opened: string;
  line_role: string;
};

export type StationDetail = Station & {
  line_id: string;
  history: HistoryEvent[];
};

export type Line = {
  id: string;
  name: string;
  color: string;
  summary: string;
  geometry: Coordinate[];
  operational_stations: OperationalStop[];
  operational_paths: Coordinate[][];
};

export type MovementTrain = {
  id: string;
  direction: string;
  progress: number;
  latitude: number;
  longitude: number;
  next_station_id: string;
  status: string;
};

export type Movement = {
  line_id: string;
  generated_at: string;
  mode: string;
  trains: MovementTrain[];
};

export type StationArrivalTrain = {
  id: string;
  direction: string;
  display_direction: string;
  destination_name: string;
  current_location: string;
  expected_arrival: string;
  time_to_station: number;
  latitude: number;
  longitude: number;
  segment_start_id: string;
  segment_start_name: string;
  segment_end_id: string;
  segment_end_name: string;
  segment_travel_seconds: number;
  next_station_id: string;
  status: string;
};

export type StationArrivals = {
  station_id: string;
  station_name: string;
  generated_at: string;
  mode: string;
  trains: StationArrivalTrain[];
};
