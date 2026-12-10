import { useCallback, useEffect, useState } from "react";
import { api } from "../lib/api";
import { formatBytes, formatDuration, formatUtcDateTime } from "../lib/format";
import type { RecordingInfo } from "../lib/types";

interface Props {
  onClose: () => void;
  onReplay: (name: string) => Promise<void>;
  replayActive: boolean;
  recordingActive: boolean;
}

export function RecordingsPanel({ onClose, onReplay, replayActive, recordingActive }: Props) {
  const [items, setItems] = useState<RecordingInfo[] | null>(null);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(() => {
    api
      .recordings()
      .then((r) => {
        setItems(r);
        setError(null);
      })
      .catch((e) => setError(String(e instanceof Error ? e.message : e)));
  }, []);

  useEffect(load, [load]);

  return (
    <div className="modal-backdrop" onClick={onClose} role="presentation">
      <div className="modal modal-narrow" onClick={(e) => e.stopPropagation()} role="dialog" aria-label="Recordings">
        <div className="panel-head">
          <h2>
            Recordings {items && <span className="dim">({items.length})</span>}
          </h2>
          <div className="map-controls">
            <button type="button" onClick={load}>
              Refresh
            </button>
            <button type="button" className="ghost" onClick={onClose} aria-label="Close recordings">
              ✕
            </button>
          </div>
        </div>
        {error && (
          <div className="error-bar" role="alert">
            {error}
          </div>
        )}
        {(replayActive || recordingActive) && (
          <div className="library-summary dim small">
            {replayActive ? "Exit the current replay to start another." : "Stop recording before replaying."}
          </div>
        )}
        <div className="table-scroll">
          <table>
            <thead>
              <tr>
                <th>File</th>
                <th>Scenario</th>
                <th>Source</th>
                <th>Recorded (UTC)</th>
                <th>Length</th>
                <th>Frames</th>
                <th>Size</th>
                <th></th>
              </tr>
            </thead>
            <tbody>
              {items?.map((r) => (
                <tr key={r.name}>
                  <td className="mono">{r.name}</td>
                  <td>{r.scenario.replace(/_/g, " ")}</td>
                  <td className="dim">{r.source}</td>
                  <td className="mono">{formatUtcDateTime(r.created)}</td>
                  <td className="mono">
                    {formatDuration(r.duration_s)}
                    {!r.complete && <span className="warn"> (cut off)</span>}
                  </td>
                  <td className="mono">{r.frames}</td>
                  <td className="mono">{formatBytes(r.bytes)}</td>
                  <td>
                    <button
                      type="button"
                      disabled={replayActive || recordingActive || r.frames === 0}
                      onClick={() => void onReplay(r.name)}
                    >
                      Replay
                    </button>
                  </td>
                </tr>
              ))}
              {items && items.length === 0 && (
                <tr>
                  <td colSpan={8} className="dim">
                    No recordings yet. Press ● REC in the status bar to start one.
                  </td>
                </tr>
              )}
            </tbody>
          </table>
        </div>
        <p className="library-foot dim small">
          Recordings are JSON Lines files in the server&apos;s recordings directory. Replayed frames are
          labelled REPLAY and never shown as live.
        </p>
      </div>
    </div>
  );
}
