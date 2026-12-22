import { useRef, useState } from "react";
import { api, type LibraryImportResult } from "../lib/api";
import { formatBandwidth, formatFreq } from "../lib/format";
import type { SignalLibraryEntry } from "../lib/types";

interface Props {
  library: SignalLibraryEntry[];
  onClose: () => void;
  onChanged: () => void;
}

function range(lo: number | null, hi: number | null, unit: string, fmt: (v: number) => string = (v) => String(v)) {
  if (lo === null || hi === null) return "—";
  return `${fmt(lo)}–${fmt(hi)} ${unit}`;
}

export function LibraryPanel({ library, onClose, onChanged }: Props) {
  const fileRef = useRef<HTMLInputElement>(null);
  const [mode, setMode] = useState<"merge" | "replace">("merge");
  const [result, setResult] = useState<LibraryImportResult | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const importFile = async (file: File) => {
    setBusy(true);
    setError(null);
    setResult(null);
    try {
      const text = await file.text();
      let parsed: unknown;
      try {
        parsed = JSON.parse(text);
      } catch {
        throw new Error(`${file.name} is not valid JSON`);
      }
      const r = await api.importLibrary(parsed, mode);
      setResult(r);
      onChanged();
    } catch (e) {
      setError(String(e instanceof Error ? e.message : e));
    } finally {
      setBusy(false);
      if (fileRef.current) fileRef.current.value = "";
    }
  };

  const byClass = library.reduce<Record<string, number>>((acc, e) => {
    acc[e.emitter_class] = (acc[e.emitter_class] ?? 0) + 1;
    return acc;
  }, {});

  return (
    <div className="modal-backdrop" onClick={onClose} role="presentation">
      <div className="modal" onClick={(e) => e.stopPropagation()} role="dialog" aria-label="Signal library">
        <div className="panel-head">
          <h2>
            Signal library <span className="dim">({library.length} entries)</span>
          </h2>
          <div className="map-controls">
            <select value={mode} onChange={(e) => setMode(e.target.value as "merge" | "replace")} title="How an imported file is applied">
              <option value="merge">Import: merge by ID</option>
              <option value="replace">Import: replace all</option>
            </select>
            <button type="button" onClick={() => fileRef.current?.click()} disabled={busy}>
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
            <a className="button-link" href={api.libraryExportUrl} download="ew-signal-library.json">
              Export JSON
            </a>
            <a className="button-link" href="/api/library/schema" target="_blank" rel="noreferrer">
              Schema
            </a>
            <button type="button" className="ghost" onClick={onClose} aria-label="Close library">
              ✕
            </button>
          </div>
        </div>
        <div className="library-summary dim small">
          {Object.entries(byClass)
            .sort()
            .map(([k, n]) => `${k.replace(/_/g, " ")}: ${n}`)
            .join(" · ")}
        </div>
        {result && (
          <div className="import-result">
            Imported {result.imported} entr{result.imported === 1 ? "y" : "ies"} ({result.mode}); library now has {result.total}.
            {result.ids.length > 0 && <span className="mono dim"> {result.ids.join(", ")}</span>}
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
                <th>ID</th>
                <th>Name</th>
                <th>Class</th>
                <th>Threat</th>
                <th>Band</th>
                <th>Mod</th>
                <th>PRI</th>
                <th>PW</th>
                <th>Bandwidth</th>
                <th>Notes</th>
              </tr>
            </thead>
            <tbody>
              {library.map((e) => (
                <tr key={e.id}>
                  <td className="mono">{e.id}</td>
                  <td>{e.name}</td>
                  <td className="dim">{e.emitter_class.replace(/_/g, " ")}</td>
                  <td>
                    <span className={`badge threat-${e.threat}`}>{e.threat}</span>
                  </td>
                  <td className="mono">
                    {formatFreq(e.freq_min_hz, 3)} – {formatFreq(e.freq_max_hz, 3)}
                  </td>
                  <td>{e.pulsed ? "pulsed" : "CW"}</td>
                  <td className="mono">{range(e.pri_min_us, e.pri_max_us, "µs")}</td>
                  <td className="mono">{range(e.pw_min_us, e.pw_max_us, "µs")}</td>
                  <td className="mono">
                    {e.bw_min_hz === null && e.bw_max_hz === null
                      ? "—"
                      : `${e.bw_min_hz === null ? "<" : `${formatBandwidth(e.bw_min_hz)} –`} ${e.bw_max_hz === null ? "" : formatBandwidth(e.bw_max_hz)}`}
                  </td>
                  <td className="notes-cell">{e.notes}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        <p className="dim small library-foot">
          File format: <span className="mono">{"{ \"version\": 1, \"entries\": [ … ] }"}</span> or a bare entry array. Entries
          are validated before anything is applied; a bad file changes nothing. Shipped entries are notional and unclassified.
        </p>
      </div>
    </div>
  );
}
