import L from "leaflet";
import { useEffect, useRef, useState } from "react";
import { api } from "../lib/api";
import { destination } from "../lib/geo";
import { formatBearing, formatDistance, formatFreq } from "../lib/format";
import { coverageColor, detectColor, gridToDataUrl, marginColor, terrainColor } from "../lib/raster";
import type { DetectabilityGrid, RemoteNodeStatus, RouteExposure } from "../lib/types";
import type {
  BlueNetwork,
  CoverageGrid,
  EmitterTrack,
  GridBounds,
  LinkStatus,
  Ownship,
  RelayGrid,
  TerrainGrid,
} from "../lib/types";
import { THREAT_COLOR } from "./SpectrumPanel";

export type RxAltitudeOption = "ownship" | "agl50" | "agl500";

export const RX_ALTITUDE_LABEL: Record<RxAltitudeOption, string> = {
  ownship: "at ownship altitude",
  agl50: "50 m AGL",
  agl500: "500 m AGL",
};

interface Props {
  ownship: Ownship | null;
  tracks: EmitterTrack[];
  selectedTrackId: string | null;
  onSelect: (id: string | null) => void;
  coverage: CoverageGrid | null;
  coverageEnabled: boolean;
  coverageAvailable: boolean;
  coverageBusy: boolean;
  onToggleCoverage: () => void;
  rxAltitude: RxAltitudeOption;
  onRxAltitude: (o: RxAltitudeOption) => void;
  detect: DetectabilityGrid | null;
  detectEnabled: boolean;
  detectBusy: boolean;
  onToggleDetect: () => void;
  rcsM2: number;
  onRcs: (v: number) => void;
  blue: BlueNetwork | null;
  links: LinkStatus[];
  relay: RelayGrid | null;
  nodes: RemoteNodeStatus[];
}

const LINK_COLOR: Record<LinkStatus["state"], string> = {
  ok: "#4fb286",
  marginal: "#e0b84d",
  failed: "#f06449",
};

const NODE_GLYPH: Record<string, string> = {
  ground: "■",
  uas: "✈",
  relay: "◆",
  ship: "⬟",
  ownship: "",
};

function toLeafletBounds(b: GridBounds): L.LatLngBoundsExpression {
  return [
    [b.south, b.west],
    [b.north, b.east],
  ];
}

const BEARING_LINE_M = 150_000;
const TRAIL_LEN = 600;

interface TrackLayers {
  line: L.Polyline;
  fix: L.CircleMarker;
  ellipse: L.Circle;
}

const TILE_URL = import.meta.env.VITE_TILE_URL ?? "https://tile.openstreetmap.org/{z}/{x}/{y}.png";
const TILE_ATTR = import.meta.env.VITE_TILE_ATTRIBUTION ?? "&copy; OpenStreetMap contributors";

export function TacticalMap({
  ownship,
  tracks,
  selectedTrackId,
  onSelect,
  coverage,
  coverageEnabled,
  coverageAvailable,
  coverageBusy,
  onToggleCoverage,
  rxAltitude,
  onRxAltitude,
  detect,
  detectEnabled,
  detectBusy,
  onToggleDetect,
  rcsM2,
  onRcs,
  blue,
  links,
  relay,
  nodes,
}: Props) {
  const divRef = useRef<HTMLDivElement>(null);
  const mapRef = useRef<L.Map | null>(null);
  const terrainLayer = useRef<L.ImageOverlay | null>(null);
  const coverageLayer = useRef<L.ImageOverlay | null>(null);
  const relayLayer = useRef<L.ImageOverlay | null>(null);
  const detectLayer = useRef<L.ImageOverlay | null>(null);
  const [routeRcs, setRouteRcs] = useState<number | null>(null);
  const relayBest = useRef<L.CircleMarker | null>(null);
  const blueNodes = useRef<Map<string, L.Marker>>(new Map());
  const remoteNodes = useRef<Map<string, L.Marker>>(new Map());
  const remoteLines = useRef<L.LayerGroup | null>(null);
  const linkLines = useRef<Map<string, L.Polyline>>(new Map());
  const [showTerrain, setShowTerrain] = useState(false);
  const [terrainGrid, setTerrainGrid] = useState<TerrainGrid | null>(null);
  const [terrainError, setTerrainError] = useState<string | null>(null);
  const ownRef = useRef<L.Marker | null>(null);
  const trailRef = useRef<L.Polyline | null>(null);
  const trailPts = useRef<L.LatLngExpression[]>([]);
  const layersRef = useRef<Map<string, TrackLayers>>(new Map());
  const centred = useRef(false);
  const onSelectRef = useRef(onSelect);
  onSelectRef.current = onSelect;
  // Planned-route exposure tool: click waypoints, the route is scored against located emitters.
  const [routeMode, setRouteMode] = useState(false);
  const [routePts, setRoutePts] = useState<[number, number][]>([]);
  const [routeAlt, setRouteAlt] = useState(300);
  const [exposure, setExposure] = useState<RouteExposure | null>(null);
  const [exposureError, setExposureError] = useState<string | null>(null);
  const routeModeRef = useRef(routeMode);
  routeModeRef.current = routeMode;
  const routeLayer = useRef<L.LayerGroup | null>(null);

  useEffect(() => {
    if (!divRef.current || mapRef.current) return;
    const map = L.map(divRef.current, {
      center: [55.7, -0.8],
      zoom: 8,
      zoomControl: true,
      attributionControl: true,
    });
    L.tileLayer(TILE_URL, { attribution: TILE_ATTR, maxZoom: 18, className: "tiles" }).addTo(map);
    L.control.scale({ imperial: false }).addTo(map);
    map.on("click", (e: L.LeafletMouseEvent) => {
      if (routeModeRef.current) {
        setRoutePts((pts) => [...pts, [e.latlng.lat, e.latlng.lng]]);
        return;
      }
      onSelectRef.current(null);
    });
    routeLayer.current = L.layerGroup().addTo(map);
    remoteLines.current = L.layerGroup().addTo(map);
    trailRef.current = L.polyline([], { color: "#9ad7ff", weight: 1.5, opacity: 0.6 }).addTo(map);
    mapRef.current = map;
    return () => {
      map.remove();
      mapRef.current = null;
    };
  }, []);

  // Score the route whenever it changes and every 15 s while the picture moves.
  useEffect(() => {
    if (routePts.length < 2) {
      setExposure(null);
      return;
    }
    let cancelled = false;
    const load = () =>
      api
        .routeExposure({ waypoints: routePts, alt_m: routeAlt, alt_ref: "agl", step_m: 500, rcs_m2: routeRcs })
        .then((r) => {
          if (!cancelled) {
            setExposure(r);
            setExposureError(null);
          }
        })
        .catch((e) => !cancelled && setExposureError(String(e)));
    load();
    const timer = window.setInterval(load, 15_000);
    return () => {
      cancelled = true;
      window.clearInterval(timer);
    };
  }, [routePts, routeAlt, routeRcs]);

  // Draw the route: waypoint dots plus each sampled leg coloured by exposure.
  useEffect(() => {
    const group = routeLayer.current;
    if (!group) return;
    group.clearLayers();
    if (routePts.length === 0) return;
    for (const [lat, lon] of routePts) {
      L.circleMarker([lat, lon], { radius: 4, color: "#ffd27f", weight: 2, fillOpacity: 0.9 }).addTo(group);
    }
    if (exposure && exposure.samples.length > 1) {
      const s = exposure.samples;
      for (let i = 1; i < s.length; i++) {
        const exposed = s[i].exposed_by.length > 0 || s[i - 1].exposed_by.length > 0;
        L.polyline(
          [
            [s[i - 1].lat, s[i - 1].lon],
            [s[i].lat, s[i].lon],
          ],
          { color: exposed ? THREAT_COLOR.high : THREAT_COLOR.low, weight: 4, opacity: 0.9 },
        ).addTo(group);
      }
    } else {
      L.polyline(routePts, { color: "#ffd27f", weight: 2, dashArray: "4 6" }).addTo(group);
    }
  }, [routePts, exposure]);

  // Remote sensor nodes: a marker each, and their bearing lines on the selected track.
  useEffect(() => {
    const map = mapRef.current;
    const lines = remoteLines.current;
    if (!map || !lines) return;
    const live = new Set<string>();
    for (const n of nodes) {
      live.add(n.node_id);
      const pos: L.LatLngExpression = [n.position.lat, n.position.lon];
      let marker = remoteNodes.current.get(n.node_id);
      const label = `${n.node_id}${n.simulated ? " (simulated)" : ""} · ${n.bearings.length} bearings · ${n.age_s.toFixed(0)} s ago`;
      if (!marker) {
        const icon = L.divIcon({
          className: "blue-node-icon",
          html: `<div class="remote-node" title="${label}">⬡<span>${n.node_id}</span></div>`,
          iconSize: [70, 20],
          iconAnchor: [8, 10],
        });
        marker = L.marker(pos, { icon, interactive: true, zIndexOffset: 450 }).addTo(map);
        marker.bindTooltip(label, { direction: "top" });
        remoteNodes.current.set(n.node_id, marker);
      } else {
        marker.setLatLng(pos);
        marker.setTooltipContent(label);
      }
    }
    for (const [id, marker] of remoteNodes.current) {
      if (live.has(id)) continue;
      map.removeLayer(marker);
      remoteNodes.current.delete(id);
    }
    lines.clearLayers();
    const sel = tracks.find((t) => t.id === selectedTrackId);
    if (!sel) return;
    for (const n of nodes) {
      const tol = Math.max(sel.bandwidth_hz, 2e6);
      const b = n.bearings
        .filter((x) => !x.ambiguous && Math.abs(x.freq_hz - sel.freq_hz) <= tol)
        .sort((a, c) => Math.abs(a.freq_hz - sel.freq_hz) - Math.abs(c.freq_hz - sel.freq_hz))[0];
      if (!b) continue;
      const end = destination(n.position.lat, n.position.lon, b.bearing_deg, 150_000);
      L.polyline([[n.position.lat, n.position.lon], end], {
        color: THREAT_COLOR[sel.classification.threat],
        weight: 1.5,
        opacity: 0.8,
        dashArray: "2 6",
      }).addTo(lines);
    }
  }, [nodes, tracks, selectedTrackId]);

  // Terrain raster: fetched for the visible bounds, refreshed when the view settles.
  useEffect(() => {
    const map = mapRef.current;
    if (!map || !showTerrain) {
      if (terrainLayer.current && map) map.removeLayer(terrainLayer.current);
      terrainLayer.current = null;
      setTerrainGrid(null);
      return;
    }
    let cancelled = false;
    let timer: number | null = null;
    const fetchGrid = () => {
      const b = map.getBounds().pad(0.2);
      api
        .terrainGrid(
          { south: b.getSouth(), west: b.getWest(), north: b.getNorth(), east: b.getEast() },
          140,
        )
        .then((g) => {
          if (!cancelled) {
            setTerrainGrid(g);
            setTerrainError(null);
          }
        })
        .catch((e) => !cancelled && setTerrainError(String(e)));
    };
    const onMove = () => {
      if (timer !== null) window.clearTimeout(timer);
      timer = window.setTimeout(fetchGrid, 400);
    };
    fetchGrid();
    map.on("moveend", onMove);
    return () => {
      cancelled = true;
      if (timer !== null) window.clearTimeout(timer);
      map.off("moveend", onMove);
    };
  }, [showTerrain]);

  useEffect(() => {
    const map = mapRef.current;
    if (!map) return;
    if (terrainLayer.current) {
      map.removeLayer(terrainLayer.current);
      terrainLayer.current = null;
    }
    if (!terrainGrid) return;
    const url = gridToDataUrl(terrainGrid.elevation_m, terrainColor);
    if (!url) return;
    terrainLayer.current = L.imageOverlay(url, toLeafletBounds(terrainGrid.bounds), {
      opacity: 1,
      interactive: false,
      className: "terrain-overlay",
    }).addTo(map);
    terrainLayer.current.bringToBack();
  }, [terrainGrid]);

  // Coverage raster for the selected emitter.
  useEffect(() => {
    const map = mapRef.current;
    if (!map) return;
    if (coverageLayer.current) {
      map.removeLayer(coverageLayer.current);
      coverageLayer.current = null;
    }
    if (!coverage || !coverageEnabled) return;
    const url = gridToDataUrl(coverage.power_dbm, (v) => coverageColor(v, coverage.threshold_dbm));
    if (!url) return;
    coverageLayer.current = L.imageOverlay(url, toLeafletBounds(coverage.bounds), {
      opacity: 0.85,
      interactive: false,
      className: "coverage-overlay",
    }).addTo(map);
  }, [coverage, coverageEnabled]);

  // Detectability raster: echo SNR margin for the chosen cross-section.
  useEffect(() => {
    const map = mapRef.current;
    if (!map) return;
    if (detectLayer.current) {
      map.removeLayer(detectLayer.current);
      detectLayer.current = null;
    }
    if (!detect || !detectEnabled) return;
    const url = gridToDataUrl(detect.margin_db, detectColor);
    if (!url) return;
    detectLayer.current = L.imageOverlay(url, toLeafletBounds(detect.bounds), {
      opacity: 0.8,
      interactive: false,
      className: "coverage-overlay",
    }).addTo(map);
  }, [detect, detectEnabled]);

  // Relay-site raster.
  useEffect(() => {
    const map = mapRef.current;
    if (!map) return;
    if (relayLayer.current) {
      map.removeLayer(relayLayer.current);
      relayLayer.current = null;
    }
    if (relayBest.current) {
      map.removeLayer(relayBest.current);
      relayBest.current = null;
    }
    if (!relay) return;
    const url = gridToDataUrl(relay.margin_db, marginColor);
    if (!url) return;
    relayLayer.current = L.imageOverlay(url, toLeafletBounds(relay.bounds), {
      opacity: 0.8,
      interactive: false,
      className: "relay-overlay",
    }).addTo(map);
    if (relay.best) {
      relayBest.current = L.circleMarker([relay.best.lat, relay.best.lon], {
        radius: 7,
        color: "#ffffff",
        fillColor: "#4fb286",
        fillOpacity: 0.9,
        weight: 2,
      })
        .bindTooltip(
          `Best relay site · margin ${relay.best_margin_db?.toFixed(0)} dB (direct ${relay.direct_margin_db.toFixed(0)} dB)`,
          { direction: "top" },
        )
        .addTo(map);
    }
  }, [relay]);

  // Blue nodes and link lines.
  useEffect(() => {
    const map = mapRef.current;
    if (!map || !ownship) return;
    const liveNodes = new Set<string>();
    for (const node of blue?.nodes ?? []) {
      if (node.kind === "ownship" || !node.position) continue;
      liveNodes.add(node.id);
      const pos: L.LatLngExpression = [node.position.lat, node.position.lon];
      let marker = blueNodes.current.get(node.id);
      if (!marker) {
        const icon = L.divIcon({
          className: "blue-node-icon",
          html: `<div class="blue-node blue-${node.kind}" title="${node.name}">${NODE_GLYPH[node.kind] ?? "●"}<span>${node.id}</span></div>`,
          iconSize: [60, 20],
          iconAnchor: [8, 10],
        });
        marker = L.marker(pos, { icon, interactive: true, zIndexOffset: 500 }).addTo(map);
        marker.bindTooltip(node.name, { direction: "top" });
        blueNodes.current.set(node.id, marker);
      } else {
        marker.setLatLng(pos);
      }
    }
    for (const [id, marker] of blueNodes.current) {
      if (liveNodes.has(id)) continue;
      map.removeLayer(marker);
      blueNodes.current.delete(id);
    }

    const liveLinks = new Set<string>();
    for (const l of links) {
      liveLinks.add(l.link_id);
      const latlngs: L.LatLngExpression[] = [
        [l.tx_position.lat, l.tx_position.lon],
        [l.rx_position.lat, l.rx_position.lon],
      ];
      const style: L.PolylineOptions = {
        color: LINK_COLOR[l.state],
        weight: l.state === "failed" ? 3 : 2,
        opacity: 0.9,
        dashArray: l.jam_dbm !== null ? "2 6" : undefined,
      };
      let line = linkLines.current.get(l.link_id);
      if (!line) {
        line = L.polyline(latlngs, { ...style, className: "blue-link" }).addTo(map);
        linkLines.current.set(l.link_id, line);
      } else {
        line.setLatLngs(latlngs);
        line.setStyle(style);
      }
      line.bindTooltip(
        `<b>${l.name}</b> · ${l.state.toUpperCase()}<br/>margin ${l.margin_db >= 0 ? "+" : ""}${l.margin_db.toFixed(0)} dB · SINR ${l.sinr_db.toFixed(0)} dB` +
          (l.jam_dbm !== null ? `<br/>interference ${l.jam_dbm.toFixed(0)} dBm` : ""),
        { sticky: true },
      );
    }
    for (const [id, line] of linkLines.current) {
      if (liveLinks.has(id)) continue;
      map.removeLayer(line);
      linkLines.current.delete(id);
    }
  }, [blue, links, ownship]);

  // Ownship
  useEffect(() => {
    const map = mapRef.current;
    if (!map || !ownship) return;
    const pos: L.LatLngExpression = [ownship.position.lat, ownship.position.lon];
    const icon = L.divIcon({
      className: "ownship-icon",
      html: `<div class="ownship" style="transform: rotate(${ownship.heading_deg}deg)">▲</div>`,
      iconSize: [24, 24],
      iconAnchor: [12, 12],
    });
    if (!ownRef.current) {
      ownRef.current = L.marker(pos, { icon, zIndexOffset: 1000, interactive: false }).addTo(map);
    } else {
      ownRef.current.setLatLng(pos);
      ownRef.current.setIcon(icon);
    }
    trailPts.current.push(pos);
    if (trailPts.current.length > TRAIL_LEN) trailPts.current.shift();
    trailRef.current?.setLatLngs(trailPts.current);
    if (!centred.current) {
      map.setView(pos, 8);
      centred.current = true;
    }
  }, [ownship]);

  // Tracks
  useEffect(() => {
    const map = mapRef.current;
    if (!map || !ownship) return;
    const live = new Set<string>();
    for (const t of tracks) {
      live.add(t.id);
      const color = THREAT_COLOR[t.classification.threat];
      const sel = t.id === selectedTrackId;
      const lost = t.status === "lost";
      let layers = layersRef.current.get(t.id);
      if (!layers) {
        const line = L.polyline([], { color, weight: 1.5, opacity: 0.8, dashArray: "6 6" });
        const fix = L.circleMarker([0, 0], { radius: 6, color, fillColor: color, fillOpacity: 0.9, weight: 1.5 });
        const ellipse = L.circle([0, 0], { radius: 1000, color, weight: 1, fillOpacity: 0.08, interactive: false });
        for (const l of [line, fix]) {
          l.on("click", (e) => {
            L.DomEvent.stopPropagation(e);
            onSelectRef.current(t.id);
          });
        }
        layers = { line, fix, ellipse };
        layersRef.current.set(t.id, layers);
      }
      const tip = `<b>${t.id}</b> ${t.classification.name}<br/>${formatFreq(t.freq_hz)} · brg ${formatBearing(t.bearing_deg)}` +
        (t.geo ? `<br/>fix ±${formatDistance(t.geo.error_radius_m)}` : "");

      if (t.bearing_deg !== null && !lost) {
        const far = destination(ownship.position.lat, ownship.position.lon, t.bearing_deg, BEARING_LINE_M);
        layers.line.setLatLngs([[ownship.position.lat, ownship.position.lon], far]);
        layers.line.setStyle({ color, weight: sel ? 3 : 1.5, opacity: sel ? 1 : 0.7 });
        layers.line.bindTooltip(tip, { sticky: true });
        if (!map.hasLayer(layers.line)) layers.line.addTo(map);
      } else if (map.hasLayer(layers.line)) {
        map.removeLayer(layers.line);
      }

      if (t.geo) {
        const p: L.LatLngExpression = [t.geo.position.lat, t.geo.position.lon];
        layers.fix.setLatLng(p);
        layers.fix.setStyle({ color: sel ? "#ffffff" : color, fillColor: color, radius: sel ? 8 : 6, opacity: lost ? 0.4 : 1, fillOpacity: lost ? 0.3 : 0.9 });
        layers.fix.bindTooltip(tip, { direction: "top" });
        layers.ellipse.setLatLng(p);
        layers.ellipse.setRadius(t.geo.error_radius_m);
        layers.ellipse.setStyle({ color, opacity: lost ? 0.2 : 0.6 });
        if (!map.hasLayer(layers.ellipse)) layers.ellipse.addTo(map);
        if (!map.hasLayer(layers.fix)) layers.fix.addTo(map);
      } else {
        if (map.hasLayer(layers.fix)) map.removeLayer(layers.fix);
        if (map.hasLayer(layers.ellipse)) map.removeLayer(layers.ellipse);
      }
    }
    for (const [id, layers] of layersRef.current) {
      if (live.has(id)) continue;
      map.removeLayer(layers.line);
      map.removeLayer(layers.fix);
      map.removeLayer(layers.ellipse);
      layersRef.current.delete(id);
    }
  }, [tracks, ownship, selectedTrackId]);

  return (
    <div className="tactical-map">
      <div className="panel-head">
        <h2>Tactical picture</h2>
        <div className="map-controls">
          <a
            className="button-link"
            href={api.kmzExportUrl({
              coverageTrack: coverageEnabled && coverageAvailable ? selectedTrackId : null,
              ...(rxAltitude === "ownship" ? {} : { rxAltM: rxAltitude === "agl50" ? 50 : 500, rxAltRef: "agl" }),
            })}
            download
            title="Download the current picture as KMZ for Google Earth or ATAK (includes the coverage overlay when shown)"
          >
            KMZ
          </a>
          <button
            type="button"
            className={showTerrain ? "active" : ""}
            onClick={() => setShowTerrain((v) => !v)}
            title="Shade terrain elevation"
          >
            Terrain
          </button>
          <button
            type="button"
            className={coverageEnabled ? "active" : ""}
            disabled={!coverageAvailable && !coverageEnabled}
            onClick={onToggleCoverage}
            title={
              coverageAvailable
                ? "Where the selected emitter is detectable"
                : "Select a geolocated track to show its coverage"
            }
          >
            {coverageBusy ? "Coverage…" : "Coverage"}
          </button>
          <button
            type="button"
            className={detectEnabled ? "active" : ""}
            disabled={!coverageAvailable && !detectEnabled}
            onClick={onToggleDetect}
            title={
              coverageAvailable
                ? "Where the selected radar is estimated to detect a target of the chosen cross-section"
                : "Select a geolocated radar to estimate its detection footprint"
            }
          >
            {detectBusy ? "Detect…" : "Detect"}
          </button>
          <select value={rcsM2} onChange={(e) => onRcs(Number(e.target.value))} disabled={!detectEnabled} title="Target radar cross-section">
            {[0.01, 0.1, 1, 10, 100].map((v) => (
              <option key={v} value={v}>
                {v} m²
              </option>
            ))}
          </select>
          <select
            value={rxAltitude}
            onChange={(e) => onRxAltitude(e.target.value as RxAltitudeOption)}
            disabled={!coverageEnabled && !detectEnabled}
            title="Receiver or target altitude for the coverage and detectability maps"
          >
            {(Object.keys(RX_ALTITUDE_LABEL) as RxAltitudeOption[]).map((k) => (
              <option key={k} value={k}>
                {RX_ALTITUDE_LABEL[k]}
              </option>
            ))}
          </select>
          <button
            type="button"
            className={routeMode ? "active" : ""}
            onClick={() => setRouteMode((v) => !v)}
            title="Click the map to add waypoints; the route is scored against located radars"
          >
            Route
          </button>
          {routePts.length > 0 && (
            <>
              <select
                value={routeRcs ?? "illum"}
                onChange={(e) => setRouteRcs(e.target.value === "illum" ? null : Number(e.target.value))}
                title="Score the route by one-way illumination or by estimated detection of a target cross-section"
              >
                <option value="illum">illumination</option>
                {[0.01, 0.1, 1, 10, 100].map((v) => (
                  <option key={v} value={v}>
                    detect {v} m²
                  </option>
                ))}
              </select>
              <select value={routeAlt} onChange={(e) => setRouteAlt(Number(e.target.value))} title="Route altitude above ground">
                {[100, 300, 1000, 3000].map((a) => (
                  <option key={a} value={a}>
                    {a} m AGL
                  </option>
                ))}
              </select>
              <button type="button" onClick={() => setRoutePts([])} title="Remove the planned route">
                Clear
              </button>
            </>
          )}
        </div>
        <span className="legend">
          <i style={{ background: THREAT_COLOR.high }} /> high <i style={{ background: THREAT_COLOR.medium }} /> medium{" "}
          <i style={{ background: THREAT_COLOR.low }} /> low <i style={{ background: THREAT_COLOR.none }} /> benign
        </span>
      </div>
      <div className="map-wrap">
        <div ref={divRef} className="map" />
        {coverageEnabled && coverage && (
          <div className="coverage-legend">
            <div className="coverage-ramp" />
            <div className="coverage-ticks">
              <span>{coverage.threshold_dbm.toFixed(0)} dBm</span>
              <span>+25</span>
              <span>+50</span>
            </div>
            <div className="dim small">
              {formatFreq(coverage.freq_hz)} · EIRP {coverage.eirp_dbm.toFixed(0)} dBm · rx{" "}
              {coverage.rx_alt_ref === "msl" ? `${coverage.rx_alt_m.toFixed(0)} m MSL` : `${coverage.rx_alt_m.toFixed(0)} m AGL`}
              {" · "}
              {(coverage.covered_fraction * 100).toFixed(0)}% of area
            </div>
          </div>
        )}
        {detectEnabled && detect && (
          <div className="coverage-legend detect-legend">
            <div className="detect-ramp" />
            <div className="coverage-ticks">
              <span>margin 0</span>
              <span>+10</span>
              <span>+20 dB</span>
            </div>
            <div className="dim small">
              {detect.track_id} detects {detect.rcs_m2} m² at{" "}
              {detect.target_alt_ref === "msl" ? `${detect.target_alt_m.toFixed(0)} m MSL` : `${detect.target_alt_m.toFixed(0)} m AGL`} over{" "}
              {(detect.detectable_fraction * 100).toFixed(0)}% of area · assumes rx {detect.assumptions.rx_gain_dbi} dBi, NF{" "}
              {detect.assumptions.noise_figure_db} dB, {formatFreq(detect.assumptions.bandwidth_hz)} bw, {detect.assumptions.n_pulses} pulses, SNR{" "}
              {detect.assumptions.required_snr_db} dB
            </div>
          </div>
        )}
        {relay && (
          <div className="coverage-legend relay-legend">
            <div className="relay-ramp" />
            <div className="coverage-ticks">
              <span>failed</span>
              <span>marginal</span>
              <span>+20 dB</span>
            </div>
            <div className="dim small">
              Relay sites for {relay.link_id} at {relay.relay_alt_m.toFixed(0)} m {relay.relay_alt_ref.toUpperCase()} · best{" "}
              {relay.best_margin_db?.toFixed(0) ?? "—"} dB vs direct {relay.direct_margin_db.toFixed(0)} dB
            </div>
          </div>
        )}
        {routePts.length > 0 && (
          <div className="coverage-legend route-legend">
            {exposure ? (
              <>
                <div>
                  <b>Route</b> {formatDistance(exposure.length_m)} · {(exposure.duration_s / 60).toFixed(0)} min ·{" "}
                  <span className={exposure.exposed_fraction > 0 ? "warn" : ""}>
                    {(exposure.exposed_fraction * 100).toFixed(0)}% exposed
                  </span>{" "}
                  ({(exposure.exposed_s / 60).toFixed(1)} min)
                </div>
                <div className="dim small">
                  {exposure.emitters.length === 0
                    ? "No geolocated radar with an EIRP estimate to score against"
                    : exposure.emitters
                        .map((e) => `${e.track_id} ${e.threat} ${(e.exposed_fraction * 100).toFixed(0)}%`)
                        .join(" · ")}
                  {exposure.skipped_tracks.length > 0 && ` · no fix: ${exposure.skipped_tracks.join(", ")}`}
                </div>
                <div className="dim small">
                  {exposure.basis === "detection" && exposure.radar
                    ? `Estimated detection of ${exposure.rcs_m2} m² at ${exposure.alt_m.toFixed(0)} m AGL, assuming rx gain ${exposure.radar.rx_gain_dbi} dBi, NF ${exposure.radar.noise_figure_db} dB, ${exposure.radar.n_pulses} pulses, SNR ${exposure.radar.required_snr_db} dB.`
                    : `Illumination above ${exposure.threshold_dbm.toFixed(0)} dBm at ${exposure.alt_m.toFixed(0)} m AGL. One-way footprint, not a detection calculation.`}
                </div>
              </>
            ) : (
              <div className="dim small">{routePts.length < 2 ? "Click a second waypoint to score the route." : "Scoring…"}</div>
            )}
            {exposureError && <div className="warn small">{exposureError}</div>}
          </div>
        )}
        {terrainError && <div className="map-error">{terrainError}</div>}
      </div>
    </div>
  );
}
