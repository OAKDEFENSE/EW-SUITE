import type { ConnectionState } from "../lib/stream";
import { formatBearing, formatClock, formatFreq, formatUtc } from "../lib/format";
import type { Health } from "../lib/api";
import type { EngineState, RecordingStatus, ScenarioInfo } from "../lib/types";
import { frameRate, highestThreat } from "../state/store";

interface Props {
  connection: ConnectionState;
  engine: EngineState | null;
  frameTimes: number[];
  scenarios: ScenarioInfo[];
  onLoadScenario: (name: string) => void;
  libraryCount: number;
  onOpenLibrary: () => void;
  recording: RecordingStatus | null;
  onToggleRecording: () => void;
  onOpenRecordings: () => void;
  onOpenScenarios: () => void;
  health: Health | null;
  onSignOut: () => void;
}

const SOURCE_LABEL = { simulation: "SIM", live: "LIVE", replay: "REPLAY", capture: "CAPTURE" } as const;

export function StatusBar({
  connection,
  engine,
  frameTimes,
  scenarios,
  onLoadScenario,
  libraryCount,
  onOpenLibrary,
  recording,
  onToggleRecording,
  onOpenRecordings,
  onOpenScenarios,
  health,
  onSignOut,
}: Props) {
  const tracks = engine?.tracks ?? [];
  const confirmed = tracks.filter((t) => t.status === "confirmed").length;
  const tentative = tracks.filter((t) => t.status === "tentative").length;
  const threat = highestThreat(tracks);
  const rate = frameRate(frameTimes);
  const source = engine?.source ?? "simulation";
  const replaying = source === "replay";

  return (
    <header className="statusbar">
      <div className="brand">
        <span className="brand-mark">EW</span>
        <span className="brand-name">Console</span>
      </div>
      <div
        className={`conn conn-${connection} source-${source}`}
        title={
          source === "replay"
            ? "Showing a recording, not live data"
            : source === "capture"
              ? "Recorded I/Q samples processed through the pipeline, not a live receiver"
              : source === "simulation"
              ? "Data from the built-in RF simulation, not a receiver"
              : "Data from a live receiver"
        }
      >
        <span className="dot" />
        {connection === "open" ? `${SOURCE_LABEL[source]} ${rate.toFixed(1)} Hz` : connection.toUpperCase()}
      </div>
      <div className="status-item" title="Sensor node identity and timestamp source">
        <label>Node</label>
        <span className="mono">
          {engine
            ? `${engine.node.node_id} · ${formatClock(engine.node.clock_source, engine.node.clock_uncertainty_s)}`
            : "—"}
        </span>
      </div>
      <div className="status-item" title="Direction-finding channel: array and estimator producing the bearings">
        <label>DF</label>
        <span className="mono">
          {engine?.df ? `${engine.df.method.toUpperCase()} ${engine.df.array} ×${engine.df.snapshots}` : "—"}
        </span>
      </div>
      <div className="status-item">
        <label>UTC</label>
        <span className="mono">{engine ? formatUtc(engine.time) : "--:--:--Z"}</span>
      </div>
      <div className="status-item">
        <label>Ownship</label>
        <span className="mono">
          {engine
            ? `${engine.ownship.position.lat.toFixed(3)} ${engine.ownship.position.lon.toFixed(3)} HDG ${formatBearing(engine.ownship.heading_deg)} ${(engine.ownship.speed_mps * 1.94384).toFixed(0)} kt`
            : "—"}
        </span>
      </div>
      <div className="status-item">
        <label>Band</label>
        <span className="mono">
          {engine ? `${formatFreq(engine.receiver.start_hz, 2)} – ${formatFreq(engine.receiver.stop_hz, 2)}` : "—"}
        </span>
      </div>
      <div className="status-item" title="Other sensor nodes reporting bearings (fresh within two minutes)">
        <label>Nodes</label>
        <span className="mono">
          {engine ? engine.nodes.length : "—"}
          {engine && engine.nodes.some((n) => n.simulated) && <span className="dim"> sim</span>}
        </span>
      </div>
      <div className="status-item">
        <label>Tracks</label>
        <span className="mono">
          {confirmed} <span className="dim">+{tentative}</span>
        </span>
      </div>
      <div className={`status-item threat-pill threat-${threat}`}>
        <label>Threat</label>
        <span>{threat.toUpperCase()}</span>
      </div>
      <div className="status-item recording">
        <label>Record</label>
        <span className="rec-controls">
          <button
            type="button"
            className={`rec-button${recording?.recording ? " active" : ""}`}
            onClick={onToggleRecording}
            disabled={replaying}
            title={
              replaying
                ? "Recording is unavailable during replay"
                : recording?.recording
                  ? `Stop recording ${recording.name ?? ""}`
                  : "Record the stream to a file on the server"
            }
          >
            {recording?.recording ? `■ ${recording.frames}` : "● REC"}
          </button>
          <button type="button" className="link mono" onClick={onOpenRecordings} title="List and replay recordings">
            files ▸
          </button>
        </span>
      </div>
      {health?.auth && (
        <div className="status-item role" title="Your role on this core">
          <label>Role</label>
          <span className="mono">
            {health.role ?? "—"}{" "}
            <button type="button" className="link dim" onClick={onSignOut} title="Forget the token">
              sign out
            </button>
          </span>
        </div>
      )}
      <div className="status-item library">
        <label>Library</label>
        <button type="button" className="link mono" onClick={onOpenLibrary} title="View, import or export the signal library">
          {libraryCount} sigs ▸
        </button>
      </div>
      <div className="status-item scenario">
        <label>Scenario</label>
        <select
          value={engine?.scenario ?? ""}
          onChange={(e) => onLoadScenario(e.target.value)}
          disabled={!scenarios.length}
        >
          {scenarios.map((s) => (
            <option key={s.name} value={s.name} title={s.description}>
              {s.title}
            </option>
          ))}
        </select>
        <button type="button" className="link mono" onClick={onOpenScenarios} title="Import or export scenario files">
          files ▸
        </button>
      </div>
    </header>
  );
}
