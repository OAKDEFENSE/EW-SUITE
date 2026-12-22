// Mirrors backend/ew_core/models.py. Keep the two in step.

export type ThreatLevel = "none" | "low" | "medium" | "high" | "critical";

export type EmitterClass =
  | "surveillance_radar"
  | "navigation_radar"
  | "fire_control_radar"
  | "voice_comms"
  | "data_link"
  | "uas_control"
  | "uas_video"
  | "jammer"
  | "unknown";

export type TrackStatus = "tentative" | "confirmed" | "lost";

export type AlertKind = "new_track" | "threat" | "track_lost" | "geo_fix" | "link" | "system";

export interface PulseParams {
  pri_us: number;
  pw_us: number;
}

export type ClockSource = "simulation" | "system" | "gnss" | "ptp";

export interface NodeInfo {
  node_id: string;
  clock_source: ClockSource;
  clock_uncertainty_s: number | null;
}

export interface Position {
  lat: number;
  lon: number;
  alt_m: number;
}

export interface Ownship {
  position: Position;
  heading_deg: number;
  speed_mps: number;
}

export type GeoMethod = "bearings_only" | "multi_node" | "tdoa";

export interface GeoFix {
  position: Position;
  error_radius_m: number;
  n_bearings: number;
  method: GeoMethod;
  node_ids: string[];
}

/** One bearing a remote sensor node reports on a signal it sees. */
export interface NodeBearing {
  freq_hz: number;
  bandwidth_hz: number;
  bearing_deg: number;
  power_dbm: number;
  ambiguous: boolean;
  toa_s: number | null;
}

export interface RemoteNodeStatus {
  node_id: string;
  position: Position;
  last_report: number;
  age_s: number;
  bearings: NodeBearing[];
  clock_source: ClockSource;
  simulated: boolean;
}

export interface Classification {
  library_id: string | null;
  name: string;
  emitter_class: EmitterClass;
  threat: ThreatLevel;
  confidence: number;
}

export interface EmitterTrack {
  id: string;
  status: TrackStatus;
  freq_hz: number;
  bandwidth_hz: number;
  power_dbm: number;
  bearing_deg: number | null;
  pulse: PulseParams | null;
  classification: Classification;
  hits: number;
  first_seen: number;
  last_seen: number;
  geo: GeoFix | null;
  peak_power_dbm: number | null;
  est_eirp_dbm: number | null;
  los: boolean | null;
  ambiguous_bearings: number;
  node_ids: string[];
}

export interface Alert {
  id: number;
  time: number;
  severity: ThreatLevel;
  kind: AlertKind;
  track_id: string | null;
  message: string;
  node_id: string | null;
}

export interface SpectrumFrame {
  time: number;
  start_hz: number;
  stop_hz: number;
  power_dbm: number[];
  noise_floor_dbm: number;
}

export interface ReceiverConfig {
  start_hz: number;
  stop_hz: number;
  n_bins: number;
  detection_threshold_db: number;
}

export interface ScenarioInfo {
  name: string;
  title: string;
  description: string;
}

export interface SignalLibraryEntry {
  id: string;
  name: string;
  emitter_class: EmitterClass;
  threat: ThreatLevel;
  freq_min_hz: number;
  freq_max_hz: number;
  pulsed: boolean;
  pri_min_us: number | null;
  pri_max_us: number | null;
  pw_min_us: number | null;
  pw_max_us: number | null;
  bw_min_hz: number | null;
  bw_max_hz: number | null;
  notes: string;
}

export type BlueNodeKind = "ownship" | "ground" | "uas" | "relay" | "ship";

export interface BlueNode {
  id: string;
  name: string;
  kind: BlueNodeKind;
  position: Position | null;
  alt_ref: AltitudeRef;
  antenna_gain_dbi: number;
  noise_figure_db: number;
}

export interface BlueLink {
  id: string;
  name: string;
  tx: string;
  rx: string;
  freq_hz: number;
  bandwidth_hz: number;
  tx_power_dbm: number;
  tx_gain_dbi: number;
  required_snr_db: number;
}

export interface BlueNetwork {
  nodes: BlueNode[];
  links: BlueLink[];
}

export type LinkState = "ok" | "marginal" | "failed";

export interface LinkInterferer {
  track_id: string;
  name: string;
  freq_hz: number;
  jam_dbm: number;
  los: boolean;
}

export interface LinkStatus {
  link_id: string;
  name: string;
  tx: string;
  rx: string;
  tx_position: Position;
  rx_position: Position;
  distance_m: number;
  los: boolean;
  signal_dbm: number;
  noise_dbm: number;
  jam_dbm: number | null;
  snr_db: number;
  sinr_db: number;
  margin_db: number;
  state: LinkState;
  interferers: LinkInterferer[];
  unlocated_interferers: string[];
}

/** Rows run north to south, columns west to east. */
export interface RelayGrid {
  link_id: string;
  bounds: GridBounds;
  n: number;
  margin_db: number[][];
  relay_alt_m: number;
  relay_alt_ref: AltitudeRef;
  best: Position | null;
  best_margin_db: number | null;
  direct_margin_db: number;
}

/** Where a frame came from. Every frame is labelled so replay is never mistaken for live. */
export type DataSource = "simulation" | "live" | "replay" | "capture";

/** A recorded multichannel I/Q capture being processed as the receiver source. */
export interface CaptureInfo {
  name: string;
  fs: number;
  centre_hz: number;
  n_channels: number;
  duration_s: number;
  position_s: number;
  looping: boolean;
  ended: boolean;
  geometry: string;
  calibration_offset_db: number;
  synthetic: boolean;
}

export interface ReplayStatus {
  name: string;
  recorded_source: DataSource;
  recorded_at: number;
  scenario: string;
  position_s: number;
  duration_s: number;
  speed: number;
  playing: boolean;
  frame: number;
  frames: number;
}

export interface RecordingStatus {
  recording: boolean;
  name: string | null;
  frames: number;
  bytes: number;
  started: number | null;
}

export interface RecordingInfo {
  name: string;
  scenario: string;
  source: DataSource;
  created: number;
  frames: number;
  duration_s: number;
  bytes: number;
  complete: boolean;
}

export type DfMethod = "music" | "bartlett" | "interferometer";

/** How bearings are made: the array the DF channel samples and the estimator run on it. */
export interface DfSetup {
  array: string;
  n_elements: number;
  method: DfMethod;
  snapshots: number;
  design_freq_hz: number;
}

export interface EngineState {
  time: number;
  scenario: string;
  node: NodeInfo;
  receiver: ReceiverConfig;
  ownship: Ownship;
  spectrum: SpectrumFrame;
  tracks: EmitterTrack[];
  alerts: Alert[];
  blue: BlueNetwork;
  links: LinkStatus[];
  source: DataSource;
  replay: ReplayStatus | null;
  df: DfSetup | null;
  capture: CaptureInfo | null;
  nodes: RemoteNodeStatus[];
}

/** What the ESM picture does not know about a radar's receiver, stated explicitly. */
export interface RadarAssumptions {
  rx_gain_dbi: number;
  noise_figure_db: number;
  bandwidth_hz: number;
  n_pulses: number;
  required_snr_db: number;
}

/** Echo SNR margin (dB) for a target of rcs_m2 per cell. Rows north to south, columns west to east. */
export interface DetectabilityGrid {
  track_id: string | null;
  bounds: GridBounds;
  n: number;
  margin_db: number[][];
  detectable_fraction: number;
  radar: Position;
  eirp_dbm: number;
  freq_hz: number;
  rcs_m2: number;
  target_alt_m: number;
  target_alt_ref: AltitudeRef;
  assumptions: RadarAssumptions;
}

export interface RouteExposureRequest {
  waypoints: [number, number][];
  alt_m?: number;
  alt_ref?: AltitudeRef;
  speed_kt?: number;
  step_m?: number;
  threshold_dbm?: number | null;
  track_ids?: string[] | null;
  rcs_m2?: number | null;
  radar?: Partial<RadarAssumptions>;
}

export interface RouteSegment {
  start_m: number;
  end_m: number;
  peak_dbm: number;
}

export interface EmitterExposure {
  track_id: string;
  name: string;
  emitter_class: EmitterClass;
  threat: ThreatLevel;
  exposed_fraction: number;
  exposed_m: number;
  exposed_s: number;
  first_exposed_m: number | null;
  peak_dbm: number | null;
  segments: RouteSegment[];
}

export interface RouteSample {
  lat: number;
  lon: number;
  along_m: number;
  time_s: number;
  max_dbm: number | null;
  exposed_by: string[];
}

/** One-way illumination proxy: where the route lies inside located emitters' footprints. */
export interface RouteExposure {
  basis: "illumination" | "detection";
  rcs_m2: number | null;
  radar: RadarAssumptions | null;
  length_m: number;
  duration_s: number;
  threshold_dbm: number;
  alt_m: number;
  alt_ref: AltitudeRef;
  exposed_fraction: number;
  exposed_s: number;
  score: number;
  emitters: EmitterExposure[];
  samples: RouteSample[];
  scored_tracks: number;
  skipped_tracks: string[];
}

export interface TerrainInfo {
  model: string;
  description: string;
}

export interface GridBounds {
  south: number;
  west: number;
  north: number;
  east: number;
}

/** Rows run north to south, columns west to east. */
export interface TerrainGrid {
  bounds: GridBounds;
  n_lat: number;
  n_lon: number;
  elevation_m: number[][];
}

export type AltitudeRef = "agl" | "msl";

/** Rows run north to south, columns west to east. */
export interface CoverageGrid {
  bounds: GridBounds;
  n: number;
  power_dbm: number[][];
  threshold_dbm: number;
  covered_fraction: number;
  tx: Position;
  eirp_dbm: number;
  freq_hz: number;
  rx_alt_m: number;
  rx_alt_ref: AltitudeRef;
}

export type StreamMessage =
  | { type: "hello"; version: string; tick_hz: number }
  | { type: "state"; data: EngineState; new_alerts: Alert[] };

export const THREAT_RANK: Record<ThreatLevel, number> = {
  none: 0,
  low: 1,
  medium: 2,
  high: 3,
  critical: 4,
};
