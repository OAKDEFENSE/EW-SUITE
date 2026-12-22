import { useRef, useState } from "react";
import { api } from "../lib/api";
import type { ScenarioInfo } from "../lib/types";

interface Props {
  scenarios: ScenarioInfo[];
  current: string | null;
  onClose: () => void;
  onImported: () => void;
  replayActive: boolean;
}

/** Import a scenario JSON file, export any catalogue entry, link to the schema. */
export function ScenarioPanel({ scenarios, current, onClose, onImported, replayActive }: Props) {
  const fileRef = useRef<HTMLInputElement>(null);
  const [loadNow, setLoadNow] = useState(true);
  const [result, setResult] = useState<ScenarioInfo | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const importFile = async (file: File) => {
    setBusy(true);
    setError(null);
    setResult(null);
    try {
      let parsed: unknown;
      try {
        parsed = JSON.parse(await file.text());
      } catch {
        throw new Error(`${file.name} is not valid JSON`);
      }
      const info = await api.importScenario(parsed, loadNow);
      setResult(info);
      onImported();
    } catch (e) {
      setError(String(e instanceof Error ? e.message : e));
    } finally {
      setBusy(false);
      if (fileRef.current) fileRef.current.value = "";
    }
  };

  return (
    <div className="modal-backdrop" onClick={onClose} role="presentation">
      <div className="modal modal-narrow" onClick={(e) => e.stopPropagation()} role="dialog" aria-label="Scenarios">
        <div className="panel-head">
          <h2>
            Scenarios <span className="dim">({scenarios.length})</span>
          </h2>
          <div className="map-controls">
            <label className="small">
              <input type="checkbox" checked={loadNow} onChange={(e) => setLoadNow(e.target.checked)} /> load after import
            </label>
            <button type="button" onClick={() => fileRef.current?.click()} disabled={busy || replayActive}>
              {busy ? "Importing…" : "Import JSON…"}
            </button>
            <input
              ref={fileRef}
              type="file"
              accept="application/json,.json"
              style={{ display: "none" }}
              onChange={(e) => {
                const f = e.target.files?.[0];
                if (f) void importFile(f);
              }}
            />
            <a className="button-link" href="/api/scenarios/schema" target="_blank" rel="noreferrer">
              Schema
            </a>
            <button type="button" className="ghost" onClick={onClose} aria-label="Close scenarios">
              ✕
            </button>
          </div>
        </div>
        {replayActive && <div className="library-summary dim small">Exit the replay to import or load a scenario.</div>}
        {result && (
          <div className="import-result">
            Imported {result.title} ({result.name}){loadNow ? " and loaded it" : ""}.
          </div>
        )}
        {error && (
          <div className="error-bar" role="alert">
            {error}
          </div>
        )}
        <div className="table-scroll">
          <table>
            <thead>
              <tr>
                <th>Key</th>
                <th>Title</th>
                <th>Description</th>
                <th></th>
              </tr>
            </thead>
            <tbody>
              {scenarios.map((s) => (
                <tr key={s.name} className={s.name === current ? "selected" : undefined}>
                  <td className="mono">{s.name}</td>
                  <td>{s.title}</td>
                  <td className="notes-cell">{s.description}</td>
                  <td>
                    <a className="button-link" href={api.scenarioExportUrl(s.name)} download={`${s.name}.json`}>
                      Export
                    </a>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        <p className="library-foot dim small">
          A scenario file holds the ownship route, emitters, blue network and noise floor. Export a built-in
          one, edit it and import it back. Files in the server&apos;s <span className="mono">EW_SCENARIOS_DIR</span> load at
          start-up.
        </p>
      </div>
    </div>
  );
}
