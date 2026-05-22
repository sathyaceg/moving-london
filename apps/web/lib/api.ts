import { Line, Movement, Station, StationArrivals, StationDetail } from "./types";

const API_BASE_URL =
  process.env.NEXT_PUBLIC_API_BASE_URL ?? "http://127.0.0.1:8000/api/v1";

async function getJson<T>(path: string): Promise<T> {
  const isLiveRequest = path.includes("/movement") || path.includes("/arrivals");
  const response = await fetch(`${API_BASE_URL}${path}`, isLiveRequest
    ? { cache: "no-store" }
    : { next: { revalidate: 10 } });

  if (!response.ok) {
    throw new Error(`Request failed for ${path}`);
  }

  return response.json() as Promise<T>;
}

export function getLine(lineId = "metropolitan"): Promise<Line> {
  return getJson<Line>(`/lines/${lineId}`);
}

export function getStations(lineId = "metropolitan"): Promise<Station[]> {
  return getJson<Station[]>(`/lines/${lineId}/stations`);
}

export function getMovement(lineId = "metropolitan"): Promise<Movement> {
  return getJson<Movement>(`/lines/${lineId}/movement`);
}

export function getStation(stationId: string): Promise<StationDetail> {
  return getJson<StationDetail>(`/stations/${stationId}`);
}

export function getStationArrivals(
  stationId: string,
  lineId = "metropolitan"
): Promise<StationArrivals> {
  return getJson<StationArrivals>(
    `/stations/${stationId}/arrivals?line_id=${encodeURIComponent(lineId)}`
  );
}
