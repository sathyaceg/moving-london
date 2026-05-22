import type { OperationalStop, StationArrivalTrain } from "./types";

export type FusionTrain = StationArrivalTrain & {
  render_latitude: number;
  render_longitude: number;
  confidence: number;
  stale: boolean;
  age_seconds: number;
};

type Observation = {
  latitude: number;
  longitude: number;
  captured_at_ms: number;
  segment_key: string | null;
};

type TrackState = {
  latest: StationArrivalTrain;
  history: Observation[];
  last_seen_ms: number;
  last_snapshot_ms: number;
  missing_since_ms: number | null;
  render_latitude: number;
  render_longitude: number;
  render_at_ms: number;
};

export type MotionFusionOptions = {
  history_size: number;
  velocity_weight_base: number;
  max_meters_per_second: number;
  max_jump_meters: number;
  reanchor_deviation_meters: number;
  station_capture_seconds: number;
  station_holdback_meters: number;
  stale_grace_ms: number;
  stale_decay_ms: number;
};

const DEFAULT_OPTIONS: MotionFusionOptions = {
  history_size: 5,
  velocity_weight_base: 0.65,
  max_meters_per_second: 32,
  max_jump_meters: 1200,
  reanchor_deviation_meters: 900,
  station_capture_seconds: 30,
  station_holdback_meters: 140,
  stale_grace_ms: 10_000,
  stale_decay_ms: 8_000,
};

function clamp(value: number, min: number, max: number) {
  return Math.max(min, Math.min(max, value));
}

function lonLatDistanceMeters(
  startLongitude: number,
  startLatitude: number,
  endLongitude: number,
  endLatitude: number
) {
  const averageLatRadians = ((startLatitude + endLatitude) / 2) * (Math.PI / 180);
  const latitudeMeters = (endLatitude - startLatitude) * 111_320;
  const longitudeMeters =
    (endLongitude - startLongitude) * 111_320 * Math.cos(averageLatRadians);
  return Math.sqrt(latitudeMeters * latitudeMeters + longitudeMeters * longitudeMeters);
}

function lerpCoordinate(
  fromLongitude: number,
  fromLatitude: number,
  toLongitude: number,
  toLatitude: number,
  amount: number
) {
  return {
    longitude: fromLongitude + (toLongitude - fromLongitude) * amount,
    latitude: fromLatitude + (toLatitude - fromLatitude) * amount,
  };
}

export class MotionFusion {
  private options: MotionFusionOptions;
  private tracks: Map<string, TrackState>;

  constructor(options?: Partial<MotionFusionOptions>) {
    this.options = { ...DEFAULT_OPTIONS, ...(options ?? {}) };
    this.tracks = new Map();
  }

  clear() {
    this.tracks.clear();
  }

  ingest(trains: StationArrivalTrain[], nowMs: number) {
    const seen = new Set<string>();

    for (const train of trains) {
      seen.add(train.id);
      const segmentKey =
        train.segment_start_id !== train.segment_end_id
          ? `${train.segment_start_id}->${train.segment_end_id}`
          : null;
      const observation: Observation = {
        latitude: train.latitude,
        longitude: train.longitude,
        captured_at_ms: nowMs,
        segment_key: segmentKey,
      };
      const existing = this.tracks.get(train.id);
      if (!existing) {
        this.tracks.set(train.id, {
          latest: train,
          history: [observation],
          last_seen_ms: nowMs,
          last_snapshot_ms: nowMs,
          missing_since_ms: null,
          render_latitude: train.latitude,
          render_longitude: train.longitude,
          render_at_ms: nowMs,
        });
        continue;
      }

      existing.latest = train;
      existing.last_seen_ms = nowMs;
      existing.last_snapshot_ms = nowMs;
      existing.missing_since_ms = null;
      existing.history = [...existing.history, observation].slice(-this.options.history_size);
      this.tracks.set(train.id, existing);
    }

    for (const [id, track] of this.tracks.entries()) {
      if (seen.has(id)) {
        continue;
      }
      if (track.missing_since_ms === null) {
        track.missing_since_ms = nowMs;
      }
      const staleFor = nowMs - track.missing_since_ms;
      if (staleFor > this.options.stale_grace_ms + this.options.stale_decay_ms + 2_000) {
        this.tracks.delete(id);
      } else {
        this.tracks.set(id, track);
      }
    }
  }

  render(nowMs: number, stopsById: Map<string, OperationalStop>): FusionTrain[] {
    const output: FusionTrain[] = [];

    for (const track of this.tracks.values()) {
      const latest = track.latest;
      const stale = track.missing_since_ms !== null;
      if (stale && track.missing_since_ms !== null) {
        const staleMs = nowMs - track.missing_since_ms;
        if (staleMs > this.options.stale_grace_ms + this.options.stale_decay_ms) {
          continue;
        }
      }

      const etaProjected = this.projectEtaCoordinate(latest, nowMs, track.last_snapshot_ms, stopsById);
      const velocityProjected = this.projectVelocityCoordinate(track, nowMs);

      const segmentConsistent = this.isSegmentConsistent(track);
      const historyStrength = clamp((track.history.length - 1) / (this.options.history_size - 1), 0, 1);
      const freshness = clamp(1 - (nowMs - track.last_seen_ms) / 12_000, 0, 1);
      let velocityConfidence = historyStrength * freshness * (segmentConsistent ? 1 : 0.45);
      if (stale && track.missing_since_ms !== null) {
        const staleAge = nowMs - track.missing_since_ms;
        const decay = clamp(1 - staleAge / this.options.stale_decay_ms, 0, 1);
        velocityConfidence *= decay;
      }
      const etaConfidence = stale ? 0.65 : 1;
      const weightVelocity = this.options.velocity_weight_base * velocityConfidence;
      const weightEta = etaConfidence;
      const normalizer = Math.max(0.001, weightVelocity + weightEta);
      let blendedLongitude =
        (velocityProjected.longitude * weightVelocity + etaProjected.longitude * weightEta) /
        normalizer;
      let blendedLatitude =
        (velocityProjected.latitude * weightVelocity + etaProjected.latitude * weightEta) /
        normalizer;

      const deviation = lonLatDistanceMeters(
        blendedLongitude,
        blendedLatitude,
        etaProjected.longitude,
        etaProjected.latitude
      );
      if (deviation > this.options.reanchor_deviation_meters) {
        blendedLongitude = etaProjected.longitude;
        blendedLatitude = etaProjected.latitude;
      }

      const guarded = this.applyStepGuardrails(track, nowMs, blendedLongitude, blendedLatitude);
      track.render_longitude = guarded.longitude;
      track.render_latitude = guarded.latitude;
      track.render_at_ms = nowMs;

      output.push({
        ...latest,
        render_longitude: guarded.longitude,
        render_latitude: guarded.latitude,
        confidence: clamp((velocityConfidence + etaConfidence) / 2, 0, 1),
        stale,
        age_seconds: Math.max(0, (nowMs - track.last_seen_ms) / 1000),
      });
    }

    return output.sort((a, b) => a.time_to_station - b.time_to_station);
  }

  private projectEtaCoordinate(
    train: StationArrivalTrain,
    nowMs: number,
    snapshotMs: number,
    stopsById: Map<string, OperationalStop>
  ) {
    const start = stopsById.get(train.segment_start_id);
    const end = stopsById.get(train.segment_end_id);
    if (!start || !end || train.segment_start_id === train.segment_end_id) {
      return { latitude: train.latitude, longitude: train.longitude };
    }
    const elapsedSeconds = Math.max(0, (nowMs - snapshotMs) / 1000);
    const expectedArrivalMs = train.expected_arrival ? Date.parse(train.expected_arrival) : NaN;
    const remainingSeconds = Number.isFinite(expectedArrivalMs)
      ? Math.max(0, (expectedArrivalMs - nowMs) / 1000)
      : Math.max(0, train.time_to_station - elapsedSeconds);
    const travelSeconds = Math.max(
      train.segment_travel_seconds ?? 0,
      train.time_to_station ?? 0,
      1
    );
    let progress = clamp(1 - remainingSeconds / travelSeconds, 0, 1);
    if (remainingSeconds > this.options.station_capture_seconds) {
      const segmentMeters = lonLatDistanceMeters(
        start.longitude,
        start.latitude,
        end.longitude,
        end.latitude
      );
      if (segmentMeters > this.options.station_holdback_meters) {
        const maxProgressBeforeCapture = clamp(
          1 - this.options.station_holdback_meters / segmentMeters,
          0,
          0.999
        );
        progress = Math.min(progress, maxProgressBeforeCapture);
      }
    }
    return {
      latitude: start.latitude + (end.latitude - start.latitude) * progress,
      longitude: start.longitude + (end.longitude - start.longitude) * progress,
    };
  }

  private projectVelocityCoordinate(track: TrackState, nowMs: number) {
    if (track.history.length < 2) {
      return { latitude: track.latest.latitude, longitude: track.latest.longitude };
    }
    const latest = track.history[track.history.length - 1];
    const previous = track.history[track.history.length - 2];
    const dtSeconds = Math.max(0.001, (latest.captured_at_ms - previous.captured_at_ms) / 1000);
    const velocityLatPerSecond = (latest.latitude - previous.latitude) / dtSeconds;
    const velocityLonPerSecond = (latest.longitude - previous.longitude) / dtSeconds;
    const elapsedSeconds = Math.max(0, (nowMs - latest.captured_at_ms) / 1000);
    let decay = 1;
    if (track.missing_since_ms !== null) {
      const staleAge = nowMs - track.missing_since_ms;
      decay = clamp(1 - staleAge / this.options.stale_decay_ms, 0, 1);
    }
    return {
      latitude: latest.latitude + velocityLatPerSecond * elapsedSeconds * decay,
      longitude: latest.longitude + velocityLonPerSecond * elapsedSeconds * decay,
    };
  }

  private isSegmentConsistent(track: TrackState) {
    if (track.history.length < 2) {
      return true;
    }
    const latest = track.history[track.history.length - 1];
    const previous = track.history[track.history.length - 2];
    return latest.segment_key === previous.segment_key;
  }

  private applyStepGuardrails(
    track: TrackState,
    nowMs: number,
    targetLongitude: number,
    targetLatitude: number
  ) {
    const deltaSeconds = Math.max(0.016, (nowMs - track.render_at_ms) / 1000);
    const maxStepMeters = this.options.max_meters_per_second * deltaSeconds;
    const distanceMeters = lonLatDistanceMeters(
      track.render_longitude,
      track.render_latitude,
      targetLongitude,
      targetLatitude
    );
    if (distanceMeters <= maxStepMeters) {
      return { longitude: targetLongitude, latitude: targetLatitude };
    }
    const clampedDistance = Math.min(this.options.max_jump_meters, maxStepMeters);
    const ratio = clampedDistance / Math.max(0.001, distanceMeters);
    return lerpCoordinate(
      track.render_longitude,
      track.render_latitude,
      targetLongitude,
      targetLatitude,
      ratio
    );
  }
}
