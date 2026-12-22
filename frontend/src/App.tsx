import { useCallback, useEffect, useMemo, useReducer, useRef, useState } from "react";
import { AlertFeed } from "./components/AlertFeed";
import { LibraryPanel } from "./components/LibraryPanel";
import { LinksPanel } from "./components/LinksPanel";
import { RecordingsPanel } from "./components/RecordingsPanel";
import { CaptureBar, ReplayBar } from "./components/ReplayBar";
import { ScenarioPanel } from "./components/ScenarioPanel";
import { TokenPrompt } from "./components/TokenPrompt";
import { SpectrumPanel } from "./components/SpectrumPanel";
import { StatusBar } from "./components/StatusBar";
import { TacticalMap, type RxAltitudeOption } from "./components/TacticalMap";
import { ThreatBanner } from "./components/ThreatBanner";
import { TrackDetail } from "./components/TrackDetail";
import { TrackTable } from "./components/TrackTable";
import { api, type Health } from "./lib/api";
import { onAuthRequired, setToken } from "./lib/auth";
import { StreamClient, streamUrl } from "./lib/stream";
import type {
  CoverageGrid,
  DetectabilityGrid,
  ReceiverConfig,
  RecordingStatus,
  RelayGrid,
  ScenarioInfo,
  SignalLibraryEntry,
} from "./lib/types";
import { initialState, reducer } from "./state/store";

export function App() {
  const [state, dispatch] = useReducer(reducer, initialState);
  const [library, setLibrary] = useState<SignalLibraryEntry[]>([]);
  const [scenarios, setScenarios] = useState<ScenarioInfo[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [coverageEnabled, setCoverageEnabled] = useState(false);
  const [rxAltitude, setRxAltitude] = useState<RxAltitudeOption>("ownship");
  const [coverage, setCoverage] = useState<CoverageGrid | null>(null);
  const [coverageBusy, setCoverageBusy] = useState(false);
  const [detectEnabled, setDetectEnabled] = useState(false);
  const [rcsM2, setRcsM2] = useState(1);
  const [detect, setDetect] = useState<DetectabilityGrid | null>(null);
  const [detectBusy, setDetectBusy] = useState(false);
  const [relayLinkId, setRelayLinkId] = useState<string | null>(null);
  const [relay, setRelay] = useState<RelayGrid | null>(null);
  const [relayBusy, setRelayBusy] = useState(false);
  const [showLibrary, setShowLibrary] = useState(false);
  const [showRecordings, setShowRecordings] = useState(false);
  const [showScenarios, setShowScenarios] = useState(false);
  const [needToken, setNeedToken] = useState(false);
  const [tokenMessage, setTokenMessage] = useState<string | null>(null);
  const [health, setHealth] = useState<Health | null>(null);
  const [recording, setRecording] = useState<RecordingStatus | null>(null);
  const clientRef = useRef<StreamClient | null>(null);

  useEffect(() => {
    const client = new StreamClient(streamUrl(), {
      onState: (s) => dispatch({ type: "connection", state: s }),
      onMessage: (msg) => {
        if (msg.type === "state") {
          dispatch({
            type: "frame",
            data: msg.data,
            newAlerts: msg.new_alerts,
            receivedAt: performance.now(),
          });
        }
      },
    });
    clientRef.current = client;
    client.start();
    return () => client.stop();
  }, []);

  const reloadLibrary = useCallback(() => {
    api.library().then(setLibrary).catch((e) => setError(String(e)));
  }, []);

  const reloadScenarios = useCallback(() => {
    api.scenarios().then(setScenarios).catch((e) => setError(String(e)));
  }, []);

  useEffect(() => {
    reloadLibrary();
    reloadScenarios();
  }, [reloadLibrary, reloadScenarios]);

  // Authentication: any 401 (HTTP or WebSocket close 4401) opens the token prompt.
  useEffect(() => onAuthRequired(() => setNeedToken(true)), []);

  const refreshHealth = useCallback(() => {
    api.health().then(setHealth).catch(() => undefined);
  }, []);

  useEffect(refreshHealth, [refreshHealth]);

  const submitToken = useCallback(
    async (token: string) => {
      setToken(token);
      try {
        const h = await api.health();
        if (h.auth && h.role === null) {
          setToken(null);
          setTokenMessage("That token was not accepted.");
          return;
        }
        setHealth(h);
        setNeedToken(false);
        setTokenMessage(null);
        setError(null);
        clientRef.current?.restart();
        reloadLibrary();
        reloadScenarios();
      } catch (e) {
        setTokenMessage(String(e instanceof Error ? e.message : e));
      }
    },
    [reloadLibrary, reloadScenarios],
  );

  const signOut = useCallback(() => {
    setToken(null);
    setHealth(null);
    setNeedToken(true);
    clientRef.current?.restart();
  }, []);

  const selectTrack = useCallback((id: string | null) => dispatch({ type: "select", trackId: id }), []);

  const retune = useCallback(async (update: Partial<ReceiverConfig>) => {
    try {
      await api.setReceiver(update);
      setError(null);
    } catch (e) {
      setError(String(e));
    }
  }, []);

  // Recording status: polled while recording so the frame count ticks up.
  useEffect(() => {
    let cancelled = false;
    const poll = () =>
      api
        .recording()
        .then((r) => !cancelled && setRecording(r))
        .catch(() => undefined);
    poll();
    const timer = window.setInterval(poll, recording?.recording ? 1000 : 10_000);
    return () => {
      cancelled = true;
      window.clearInterval(timer);
    };
  }, [recording?.recording]);

  const toggleRecording = useCallback(async () => {
    try {
      if (recording?.recording) {
        await api.stopRecording();
        setRecording({ recording: false, name: null, frames: 0, bytes: 0, started: null });
      } else {
        setRecording(await api.startRecording());
      }
      setError(null);
    } catch (e) {
      setError(String(e));
    }
  }, [recording?.recording]);

  const startReplay = useCallback(async (name: string) => {
    try {
      await api.startReplay(name);
      setShowRecordings(false);
      dispatch({ type: "select", trackId: null });
      setError(null);
    } catch (e) {
      setError(String(e));
    }
  }, []);

  const controlReplay = useCallback(async (ctl: { playing?: boolean; speed?: number; seek_s?: number }) => {
    try {
      await api.controlReplay(ctl);
      setError(null);
    } catch (e) {
      setError(String(e));
    }
  }, []);

  const stopReplay = useCallback(async () => {
    try {
      await api.stopReplay();
      dispatch({ type: "select", trackId: null });
      setError(null);
    } catch (e) {
      setError(String(e));
    }
  }, []);

  const loadScenario = useCallback(async (name: string) => {
    try {
      await api.loadScenario(name);
      dispatch({ type: "select", trackId: null });
      setError(null);
    } catch (e) {
      setError(String(e));
    }
  }, []);

  // Relay-site raster for one link; refreshed as the picture (and ownship) moves.
  useEffect(() => {
    if (!relayLinkId) {
      setRelay(null);
      return;
    }
    let cancelled = false;
    const load = () => {
      setRelayBusy(true);
      api
        .relayGrid(relayLinkId, { n: 70 })
        .then((g) => {
          if (!cancelled) {
            setRelay(g);
            setError(null);
          }
        })
        .catch((e) => !cancelled && setError(String(e)))
        .finally(() => !cancelled && setRelayBusy(false));
    };
    load();
    const timer = window.setInterval(load, 20_000);
    return () => {
      cancelled = true;
      window.clearInterval(timer);
    };
  }, [relayLinkId]);

  const engine = state.engine;
  const selected = useMemo(
    () => engine?.tracks.find((t) => t.id === state.selectedTrackId) ?? null,
    [engine, state.selectedTrackId],
  );
  const selectedEntry = useMemo(
    () => library.find((e) => e.id === selected?.classification.library_id) ?? null,
    [library, selected],
  );
  const coverageAvailable = !!selected?.geo && selected.est_eirp_dbm !== null;

  // Coverage map for the selected geolocated emitter; refreshed periodically as the fix tightens.
  const selectedId = selected?.id ?? null;
  useEffect(() => {
    if (!coverageEnabled || !selectedId || !coverageAvailable) {
      setCoverage(null);
      return;
    }
    let cancelled = false;
    const load = () => {
      setCoverageBusy(true);
      const opts =
        rxAltitude === "ownship"
          ? {}
          : { rxAltM: rxAltitude === "agl50" ? 50 : 500, rxAltRef: "agl" as const };
      api
        .trackCoverage(selectedId, { ...opts, n: 90, radiusKm: 60 })
        .then((g) => {
          if (!cancelled) {
            setCoverage(g);
            setError(null);
          }
        })
        .catch((e) => !cancelled && setError(String(e)))
        .finally(() => !cancelled && setCoverageBusy(false));
    };
    load();
    const timer = window.setInterval(load, 15_000);
    return () => {
      cancelled = true;
      window.clearInterval(timer);
    };
  }, [coverageEnabled, selectedId, coverageAvailable, rxAltitude]);

  // Detectability raster: where the selected radar is estimated to detect a target of rcsM2.
  useEffect(() => {
    if (!detectEnabled || !selectedId || !coverageAvailable) {
      setDetect(null);
      return;
    }
    let cancelled = false;
    const load = () => {
      setDetectBusy(true);
      const opts =
        rxAltitude === "ownship"
          ? {}
          : { targetAltM: rxAltitude === "agl50" ? 50 : 500, targetAltRef: "agl" as const };
      api
        .trackDetectability(selectedId, { ...opts, rcsM2, n: 90, radiusKm: 60 })
        .then((g) => {
          if (!cancelled) {
            setDetect(g);
            setError(null);
          }
        })
        .catch((e) => !cancelled && setError(String(e)))
        .finally(() => !cancelled && setDetectBusy(false));
    };
    load();
    const timer = window.setInterval(load, 15_000);
    return () => {
      cancelled = true;
      window.clearInterval(timer);
    };
  }, [detectEnabled, selectedId, coverageAvailable, rxAltitude, rcsM2]);

  return (
    <div className="app">
      <StatusBar
        connection={state.connection}
        engine={engine}
        frameTimes={state.frameTimes}
        scenarios={scenarios}
        onLoadScenario={loadScenario}
        libraryCount={library.length}
        onOpenLibrary={() => setShowLibrary(true)}
        recording={recording}
        onToggleRecording={() => void toggleRecording()}
        onOpenRecordings={() => setShowRecordings(true)}
        onOpenScenarios={() => setShowScenarios(true)}
        health={health}
        onSignOut={signOut}
      />
      {needToken && <TokenPrompt onSubmit={(t) => void submitToken(t)} message={tokenMessage} />}
      {showScenarios && (
        <ScenarioPanel
          scenarios={scenarios}
          current={engine?.scenario ?? null}
          onClose={() => setShowScenarios(false)}
          onImported={() => {
            reloadScenarios();
            dispatch({ type: "select", trackId: null });
          }}
          replayActive={!!engine?.replay}
        />
      )}
      {engine?.capture && !engine.replay && <CaptureBar capture={engine.capture} />}
      {engine?.replay && <ReplayBar replay={engine.replay} onControl={(c) => void controlReplay(c)} onStop={() => void stopReplay()} />}
      {showRecordings && (
        <RecordingsPanel
          onClose={() => setShowRecordings(false)}
          onReplay={startReplay}
          replayActive={!!engine?.replay}
          recordingActive={!!recording?.recording}
        />
      )}
      {showLibrary && (
        <LibraryPanel library={library} onClose={() => setShowLibrary(false)} onChanged={reloadLibrary} />
      )}
      {state.latestThreat && (
        <ThreatBanner
          alert={state.latestThreat}
          onSelect={selectTrack}
          onDismiss={() => dispatch({ type: "dismiss_threat" })}
        />
      )}
      {error && (
        <div className="error-bar" role="alert">
          {error}
        </div>
      )}
      <main className="grid">
        <section className="panel panel-spectrum">
          <SpectrumPanel
            spectrum={engine?.spectrum ?? null}
            receiver={engine?.receiver ?? null}
            tracks={engine?.tracks ?? []}
            selectedTrackId={state.selectedTrackId}
            onSelect={selectTrack}
            onRetune={retune}
          />
        </section>
        <section className="panel panel-map">
          <TacticalMap
            ownship={engine?.ownship ?? null}
            tracks={engine?.tracks ?? []}
            selectedTrackId={state.selectedTrackId}
            onSelect={selectTrack}
            coverage={coverage}
            coverageEnabled={coverageEnabled}
            coverageAvailable={coverageAvailable}
            coverageBusy={coverageBusy}
            onToggleCoverage={() => setCoverageEnabled((v) => !v)}
            rxAltitude={rxAltitude}
            onRxAltitude={setRxAltitude}
            detect={detect}
            detectEnabled={detectEnabled}
            detectBusy={detectBusy}
            onToggleDetect={() => setDetectEnabled((v) => !v)}
            rcsM2={rcsM2}
            onRcs={setRcsM2}
            blue={engine?.blue ?? null}
            links={engine?.links ?? []}
            relay={relay}
            nodes={engine?.nodes ?? []}
          />
        </section>
        <section className="panel panel-links">
          <LinksPanel
            links={engine?.links ?? []}
            blue={engine?.blue ?? null}
            relayLinkId={relayLinkId}
            relayBusy={relayBusy}
            onToggleRelay={(id) => setRelayLinkId((cur) => (cur === id ? null : id))}
            onSelectTrack={selectTrack}
          />
        </section>
        <section className="panel panel-tracks">
          <TrackTable
            tracks={engine?.tracks ?? []}
            now={engine?.time ?? 0}
            selectedTrackId={state.selectedTrackId}
            onSelect={selectTrack}
          />
        </section>
        <section className="panel panel-side">
          <TrackDetail track={selected} entry={selectedEntry} now={engine?.time ?? 0} ownship={engine?.ownship ?? null} />
          <AlertFeed alerts={engine?.alerts ?? []} onSelect={selectTrack} />
        </section>
      </main>
    </div>
  );
}
