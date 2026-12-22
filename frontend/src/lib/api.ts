import type {
  AltitudeRef,
  CoverageGrid,
  DetectabilityGrid,
  EngineState,
  GridBounds,
  ReceiverConfig,
  RecordingInfo,
  RecordingStatus,
  RelayGrid,
  ReplayStatus,
  RouteExposure,
  RouteExposureRequest,
  ScenarioInfo,
  SignalLibraryEntry,
  TerrainGrid,
  TerrainInfo,
} from "./types";

import { authHeaders, notifyAuthRequired } from "./auth";

export interface Health {
  status: string;
  version: string;
  scenario: string;
  tick_hz: number;
  auth: boolean;
  role: "operator" | "viewer" | null;
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(path, {
    ...init,
    headers: { "Content-Type": "application/json", ...authHeaders(), ...(init?.headers ?? {}) },
  });
  if (res.status === 401) notifyAuthRequired();
  if (!res.ok) {
    const text = await res.text();
    throw new Error(`${res.status} ${res.statusText}: ${text}`);
  }
  return (await res.json()) as T;
}

export interface LibraryImportResult {
  mode: "replace" | "merge";
  imported: number;
  total: number;
  ids: string[];
}

export const api = {
  health: () => request<Health>("/api/health"),
  state: () => request<EngineState>("/api/state"),
  library: () => request<SignalLibraryEntry[]>("/api/library"),
  libraryExportUrl: "/api/library/export",
  importLibrary: (library: unknown, mode: "replace" | "merge") =>
    request<LibraryImportResult>("/api/library/import", {
      method: "POST",
      body: JSON.stringify({ library, mode }),
    }),
  scenarios: () => request<ScenarioInfo[]>("/api/scenarios"),
  importScenario: (scenario: unknown, load: boolean) =>
    request<ScenarioInfo>("/api/scenarios/import", {
      method: "POST",
      body: JSON.stringify({ scenario, load }),
    }),
  kmzExportUrl: (opts: { coverageTrack?: string | null; rxAltM?: number; rxAltRef?: AltitudeRef } = {}) => {
    const q = new URLSearchParams();
    if (opts.coverageTrack) q.set("coverage_track", opts.coverageTrack);
    if (opts.rxAltM !== undefined) q.set("rx_alt_m", String(opts.rxAltM));
    if (opts.rxAltRef) q.set("rx_alt_ref", opts.rxAltRef);
    const qs = q.toString();
    return `/api/export/kmz${qs ? `?${qs}` : ""}`;
  },
  scenarioExportUrl: (name: string) => `/api/scenarios/${encodeURIComponent(name)}/export`,
  loadScenario: (name: string) =>
    request<EngineState>(`/api/scenarios/${encodeURIComponent(name)}/load`, { method: "POST" }),
  setReceiver: (update: Partial<ReceiverConfig>) =>
    request<ReceiverConfig>("/api/receiver", { method: "PUT", body: JSON.stringify(update) }),
  terrain: () => request<TerrainInfo>("/api/terrain"),
  routeExposure: (req: RouteExposureRequest) =>
    request<RouteExposure>("/api/routes/exposure", { method: "POST", body: JSON.stringify(req) }),
  recording: () => request<RecordingStatus>("/api/recording"),
  startRecording: (name?: string) =>
    request<RecordingStatus>("/api/recording/start", {
      method: "POST",
      body: JSON.stringify(name ? { name } : {}),
    }),
  stopRecording: () => request<RecordingInfo>("/api/recording/stop", { method: "POST" }),
  recordings: () => request<RecordingInfo[]>("/api/recordings"),
  replay: () => request<ReplayStatus | null>("/api/replay"),
  startReplay: (name: string, speed = 1) =>
    request<ReplayStatus>("/api/replay/start", { method: "POST", body: JSON.stringify({ name, speed }) }),
  controlReplay: (ctl: { playing?: boolean; speed?: number; seek_s?: number }) =>
    request<ReplayStatus>("/api/replay/control", { method: "POST", body: JSON.stringify(ctl) }),
  stopReplay: () => request<EngineState>("/api/replay/stop", { method: "POST" }),
  relayGrid: (linkId: string, opts: { relayAltM?: number; n?: number; radiusKm?: number } = {}) => {
    const q = new URLSearchParams();
    if (opts.relayAltM !== undefined) q.set("relay_alt_m", String(opts.relayAltM));
    if (opts.n) q.set("n", String(opts.n));
    if (opts.radiusKm) q.set("radius_km", String(opts.radiusKm));
    const qs = q.toString();
    return request<RelayGrid>(`/api/links/${encodeURIComponent(linkId)}/relay-grid${qs ? `?${qs}` : ""}`);
  },
  terrainGrid: (b: GridBounds, n = 120) =>
    request<TerrainGrid>(
      `/api/terrain/grid?south=${b.south}&west=${b.west}&north=${b.north}&east=${b.east}&n=${n}`,
    ),
  trackDetectability: (
    trackId: string,
    opts: { rcsM2?: number; targetAltM?: number; targetAltRef?: AltitudeRef; radiusKm?: number; n?: number } = {},
  ) => {
    const q = new URLSearchParams();
    if (opts.rcsM2 !== undefined) q.set("rcs_m2", String(opts.rcsM2));
    if (opts.targetAltM !== undefined) q.set("target_alt_m", String(opts.targetAltM));
    if (opts.targetAltRef) q.set("target_alt_ref", opts.targetAltRef);
    if (opts.radiusKm) q.set("radius_km", String(opts.radiusKm));
    if (opts.n) q.set("n", String(opts.n));
    const qs = q.toString();
    return request<DetectabilityGrid>(
      `/api/tracks/${encodeURIComponent(trackId)}/detectability${qs ? `?${qs}` : ""}`,
    );
  },
  trackCoverage: (
    trackId: string,
    opts: { rxAltM?: number; rxAltRef?: AltitudeRef; radiusKm?: number; n?: number } = {},
  ) => {
    const q = new URLSearchParams();
    if (opts.rxAltM !== undefined) q.set("rx_alt_m", String(opts.rxAltM));
    if (opts.rxAltRef) q.set("rx_alt_ref", opts.rxAltRef);
    if (opts.radiusKm) q.set("radius_km", String(opts.radiusKm));
    if (opts.n) q.set("n", String(opts.n));
    const qs = q.toString();
    return request<CoverageGrid>(
      `/api/tracks/${encodeURIComponent(trackId)}/coverage${qs ? `?${qs}` : ""}`,
    );
  },
};
