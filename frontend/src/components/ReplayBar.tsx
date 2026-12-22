import { formatDuration, formatFreq, formatUtcDateTime } from "../lib/format";
import type { CaptureInfo, ReplayStatus } from "../lib/types";

interface Props {
  replay: ReplayStatus;
  onControl: (ctl: { playing?: boolean; speed?: number; seek_s?: number }) => void;
  onStop: () => void;
}

const SPEEDS = [0.5, 1, 2, 4, 8];

/** Fixed banner shown whenever the console is showing recorded, not live, data. */
export function ReplayBar({ replay, onControl, onStop }: Props) {
  const atEnd = replay.position_s >= replay.duration_s;
  return (
    <div className="replay-bar" role="status" aria-live="polite">
      <span className="replay-tag">REPLAY</span>
      <span className="replay-meta">
        <span className="mono">{replay.name}</span>
        <span className="dim">
          {" "}
          · {replay.scenario.replace(/_/g, " ")} · recorded {formatUtcDateTime(replay.recorded_at)} ·
          source {replay.recorded_source} · not live
        </span>
      </span>
      <button
        type="button"
        onClick={() => (atEnd ? onControl({ seek_s: 0, playing: true }) : onControl({ playing: !replay.playing }))}
        aria-label={replay.playing ? "Pause" : "Play"}
      >
        {atEnd ? "↺" : replay.playing ? "❚❚" : "▶"}
      </button>
      <input
        type="range"
        min={0}
        max={replay.duration_s}
        step={0.2}
        value={replay.position_s}
        onChange={(e) => onControl({ seek_s: Number(e.target.value) })}
        aria-label="Replay position"
      />
      <span className="mono replay-clock">
        {formatDuration(replay.position_s)} / {formatDuration(replay.duration_s)}
      </span>
      <select value={replay.speed} onChange={(e) => onControl({ speed: Number(e.target.value) })} aria-label="Replay speed">
        {SPEEDS.map((s) => (
          <option key={s} value={s}>
            {s}×
          </option>
        ))}
      </select>
      <button type="button" className="replay-exit" onClick={onStop}>
        Exit replay
      </button>
    </div>
  );
}

/** Fixed banner shown while the receiver source is a recorded I/Q capture. */
export function CaptureBar({ capture }: { capture: CaptureInfo }) {
  return (
    <div className="replay-bar capture-bar" role="status">
      <span className="replay-tag">{capture.synthetic ? "SYNTHETIC CAPTURE" : "CAPTURE"}</span>
      <span className="replay-meta">
        <span className="mono">{capture.name}</span>
        <span className="dim">
          {" "}
          · {capture.n_channels} channels · {formatFreq(capture.fs)} S/s at {formatFreq(capture.centre_hz)} ·{" "}
          {capture.geometry} · {capture.calibration_offset_db === 0 ? "uncalibrated levels (dBFS)" : `levels dBFS ${capture.calibration_offset_db >= 0 ? "+" : ""}${capture.calibration_offset_db} dB`} ·
          recorded samples processed by the pipeline, not a live receiver
        </span>
      </span>
      <span className="mono replay-clock">
        {capture.ended ? "ended" : `${formatDuration(capture.position_s)} / ${formatDuration(capture.duration_s)}${capture.looping ? " ↻" : ""}`}
      </span>
    </div>
  );
}
