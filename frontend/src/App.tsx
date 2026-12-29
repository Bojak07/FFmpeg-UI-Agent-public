import { useState, useCallback, useEffect, useRef, useMemo } from 'react';
import type WaveSurfer from 'wavesurfer.js';
import { TopBar } from './components/TopBar';
import { TransportBar } from './components/TransportBar';
import { Timeline } from './components/Timeline';
import { EditToolbar } from './components/EditToolbar';
import { AIPanel } from './components/AIPanel';
import { MergeDialog } from './components/MergeDialog';
import { LibraryDialog } from './components/LibraryDialog';
import { LlmSettingsDialog } from './components/LlmSettingsDialog';
import type { ClipPatch, EditPlan, GridDivision, LibraryEntry, LibraryJob, LlmConfig, Marker, MixerPatch, ProjectState, Selection, TrackState } from './types';

const API_BASE = '';
const MAX_TRACKS = 10;

// Backendns fel-svar innehåller en "detail"-text (eller 422-valideringslista)
// som är mer användbar än en generisk statusrad.
async function readError(res: Response, fallback: string): Promise<Error> {
  try {
    const data = await res.json();
    const detail = data?.detail;
    if (typeof detail === 'string' && detail.trim()) return new Error(detail);
    if (Array.isArray(detail) && detail.length > 0) {
      const first = detail[0];
      const loc = Array.isArray(first?.loc) ? first.loc.join('.') : '';
      return new Error(`${first?.msg ?? 'Valideringsfel'}${loc ? ` (${loc})` : ''}`);
    }
  } catch {
    // bodyn var inte JSON — falla tillbaka på statusraden
  }
  return new Error(fallback);
}

/**
 * Optimistisk klon av backendns patch_clip: klippet flyttas/trimmas direkt i
 * klienttillståndet så att draget känns direkt; serversvaret ersätter tillståndet
 * strax därefter (vid fel rullas det optimistiska läget tillbaka).
 */
function applyLocalClipPatch(prev: ProjectState, trackId: string, clipId: string, patch: ClipPatch): ProjectState {
  const tracks = prev.tracks.map((t) => ({ ...t, clips: t.clips.map((c) => ({ ...c })) }));
  const src = tracks.find((t) => t.id === trackId);
  if (!src) return prev;
  const ci = src.clips.findIndex((c) => c.id === clipId);
  if (ci < 0) return prev;
  const clip = src.clips[ci];
  if (patch.start_sec !== undefined) clip.start = Math.max(0, patch.start_sec);
  if (patch.trim_in !== undefined) clip.trim_in = patch.trim_in;
  if (patch.trim_out !== undefined) clip.trim_out = patch.trim_out;
  // Längden är backendens domän — skatta bara så att blocket ser rätt ut en stund
  if (patch.trim_in !== undefined || patch.trim_out !== undefined) {
    const end = clip.trim_out > 0 ? clip.trim_out : clip.trim_in + clip.duration;
    clip.duration = Math.max(0.05, end - clip.trim_in);
  }
  if (patch.track_id !== undefined && patch.track_id !== trackId) {
    const dst = tracks.find((t) => t.id === patch.track_id);
    if (dst) {
      src.clips.splice(ci, 1);
      clip.track_id = dst.id;
      dst.clips.push(clip);
    }
  }
  return { ...prev, tracks };
}

/** Övriga klipp på samma spår som överlappar det angivna (10 ms-tröskel —
 *  exakt kant-i-kant räknas inte som överlapp). */
function overlappingClipIds(track: TrackState | undefined, clipId: string): string[] {
  if (!track) return [];
  const c = track.clips.find((x) => x.id === clipId);
  if (!c) return [];
  const cs = c.start;
  const ce = c.start + c.duration;
  return track.clips
    .filter((o) => o.id !== clipId && o.start < ce - 0.01 && cs < o.start + o.duration - 0.01)
    .map((o) => o.id);
}

export default function App() {
  const [project, setProject] = useState<ProjectState | null>(null);
  const [activeTrackId, setActiveTrackId] = useState<string | null>(null);
  // Valt klipp i det aktiva spåret (null = inget valt)
  const [selectedClipId, setSelectedClipId] = useState<string | null>(null);
  const [markersByTrack, setMarkersByTrack] = useState<Record<string, Marker[]>>({});
  const [activeIdsByTrack, setActiveIdsByTrack] = useState<Record<string, string[]>>({});
  // Markeringsläge: på = klick/dra i ett spår skapar ny markering
  const [markerMode, setMarkerMode] = useState(false);
  const [zoom, setZoom] = useState(1);
  const [playbackRate, setPlaybackRate] = useState(1);
  const [isPlaying, setIsPlaying] = useState(false);
  const [currentTime, setCurrentTime] = useState(0);
  const [bpm, setBpm] = useState<number | null>(120);
  const [division, setDivision] = useState<GridDivision>('auto');
  const [snapEnabled, setSnapEnabled] = useState(true);
  const [loopEnabled, setLoopEnabled] = useState(false);
  const [isBusy, setIsBusy] = useState(false);
  // Pending-texten måste leva ovanför panelen, som unmountas när AI-panelen stängs.
  const [pendingPrompt, setPendingPrompt] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  // Dold WaveSurfer per spår (ljudmotorn) + vilka spår som spelar just nu
  const instancesRef = useRef(new Map<string, WaveSurfer>());
  const playingIdsRef = useRef(new Set<string>());
  // Spår vars ljudmotor faktiskt har laddat media. Spår utan mix (audio_url null
  // eller misslyckad laddning) hopas över av transporten: play() på en oladdad
  // motor utlöser ett spöke-'play' som aldrig rensas (ingen media att pausa/spela
  // klart) och desynkar isPlaying, playhead och "kvar-tid".
  const loadedIdsRef = useRef(new Set<string>());
  const activeTrackIdRef = useRef<string | null>(null);
  useEffect(() => {
    activeTrackIdRef.current = activeTrackId;
  }, [activeTrackId]);
  // Spårens fördröjning (global tid där spåret börjar spela) + loop + timerade start
  const offsetsRef = useRef<Record<string, number>>({});
  const loopRef = useRef<{ start: number; end: number } | null>(null);
  const delayTimersRef = useRef<Map<string, number>>(new Map());
  // Nedräkning (sekunder kvar) för spår som väntar på sin fördröjning
  const [waitingStarts, setWaitingStarts] = useState<Record<string, number>>({});
  const waitDeadlinesRef = useRef<Map<string, number>>(new Map());
  // Speglingar så att timers + nedräkningsintervallet läser färska värden utan
  // nya identiteter. Den globala clocken går playbackRate× realtid, så all
  // fördröjning måste schemaläggas i ljudtid (se scheduleDelayedStart + effekten nedan).
  const playbackRateRef = useRef(playbackRate);
  const currentTimeRef = useRef(currentTime);
  useEffect(() => {
    playbackRateRef.current = playbackRate;
    currentTimeRef.current = currentTime;
  }, [playbackRate, currentTime]);
  // Vilka spår som spelar just nu (play/pause/finish-event per spår)
  const [playingIds, setPlayingIds] = useState<Record<string, boolean>>({});
  // Merge-dialog: vilka spår som ska slås ihop till ett
  const [mergeOpen, setMergeOpen] = useState(false);
  // Bekräftelsedialog när manuellt skapade klipp överlappar (AI:ns place mergar tyst)
  const [clipMergePrompt, setClipMergePrompt] = useState<{ trackId: string; clipIds: string[] } | null>(null);
  // AI-redigeringspanelen till höger — togglebar med dragbar bredd
  const [aiOpen, setAiOpen] = useState(true);
  const [aiWidth, setAiWidth] = useState(320);
  const resizeRef = useRef<{ pointerId: number; startX: number; startW: number } | null>(null);

  // Drag-resize: panelen sitter mot höger kant — dra vänsteråt för att göra den bredare
  const onResizePointerDown = (e: React.PointerEvent) => {
    e.preventDefault();
    (e.currentTarget as HTMLElement).setPointerCapture(e.pointerId);
    resizeRef.current = { pointerId: e.pointerId, startX: e.clientX, startW: aiWidth };
  };
  const onResizePointerMove = (e: React.PointerEvent) => {
    const r = resizeRef.current;
    if (!r || e.pointerId !== r.pointerId) return;
    const max = Math.max(320, window.innerWidth - 320);
    setAiWidth(Math.min(Math.max(r.startW + (r.startX - e.clientX), 280), max));
  };
  const onResizePointerUp = (e: React.PointerEvent) => {
    if (resizeRef.current?.pointerId === e.pointerId) resizeRef.current = null;
  };
  // Ljudbibliotek (globalt, oberoende av projekt)
  const [libraryOpen, setLibraryOpen] = useState(false);
  const [libraryJobs, setLibraryJobs] = useState<LibraryJob[]>([]);
  const refreshLibraryJobs = useCallback(async () => {
    try {
      const res = await fetch(`${API_BASE}/api/library/jobs`);
      if (res.ok) setLibraryJobs(await res.json());
    } catch {
      // Behåll senaste status om backendn tillfälligt är otillgänglig.
    }
  }, []);
  const handleLibraryJobStarted = useCallback((job: LibraryJob) => {
    setLibraryJobs((previous) => [job, ...previous.filter((item) => item.id !== job.id)].slice(0, 50));
  }, []);
  const hasActiveLibraryJobs = libraryJobs.some(
    (job) => job.status === 'pending' || job.status === 'running',
  );
  // LLM-leverantörskonfig (global) + inställingsdialogen från AI-panelens header
  const [llmOpen, setLlmOpen] = useState(false);
  const [llmConfig, setLlmConfig] = useState<LlmConfig | null>(null);
  const refreshLlmConfig = useCallback(async () => {
    try {
      const res = await fetch(`${API_BASE}/api/llm/config`);
      setLlmConfig(res.ok ? await res.json() : null);
    } catch {
      setLlmConfig(null); // backendn otillgänglig — knappen visar neutralt läge
    }
  }, []);
  // Samma IIFE-mönster som LibraryDialog: backendn kan vara nere vid start —
  // då är llmConfig null och headerknappen visar ett neutralt läge.
  useEffect(() => {
    void (async () => {
      try {
        const res = await fetch(`${API_BASE}/api/llm/config`);
        setLlmConfig(res.ok ? await res.json() : null);
      } catch {
        setLlmConfig(null);
      }
    })();
  }, []);
  useEffect(() => {
    void refreshLibraryJobs();
  }, [refreshLibraryJobs]);
  useEffect(() => {
    if (!hasActiveLibraryJobs) return;
    const timer = window.setInterval(() => void refreshLibraryJobs(), 1000);
    return () => window.clearInterval(timer);
  }, [hasActiveLibraryJobs, refreshLibraryJobs]);
  // Format för "Exportera markeringar…" (klipp-zip)
  const [exportFmt, setExportFmt] = useState<'wav' | 'mp3' | 'flac' | 'ogg' | 'opus' | 'm4a'>('wav');

  const activeTrack = project?.tracks.find((t) => t.id === activeTrackId) ?? null;
  // AI-panelens Ändringar-flik: undo_index kommer direkt från API:t
  // (−1 = inget tillämpat). Saknas fältet degraderas det till null → inga lägesmarkeringar.
  const undoIndex = project?.undo_index ?? null;
  // Memo so the array identity is stable across renders (loop-effekten + AIPanel)
  const markers = useMemo(
    () => (activeTrack ? markersByTrack[activeTrack.id] ?? [] : []),
    [markersByTrack, activeTrack],
  );
  const activeIds = useMemo(
    () => (activeTrack ? activeIdsByTrack[activeTrack.id] ?? [] : []),
    [activeIdsByTrack, activeTrack],
  );
  const maxDuration = useMemo(
    () => project?.tracks.reduce((m, t) => Math.max(m, t.offset + t.duration), 0) ?? 0,
    [project],
  );
  const anySolo = useMemo(() => project?.tracks.some((t) => t.solo) ?? false, [project]);
  const hasAudio = useMemo(() => project?.tracks.some((t) => t.clips.length > 0) ?? false, [project]);
  const hasProject = project !== null;

  // Valt klipp gäller bara om det finns på det aktiva spåret
  const selectedClip = useMemo(
    () =>
      selectedClipId && activeTrack?.clips.some((c) => c.id === selectedClipId)
        ? selectedClipId
        : null,
    [selectedClipId, activeTrack],
  );

  // Primär markering (verktygsradens val) = den senast aktiva
  const primary = activeIds.length
    ? markers.find((m) => m.id === activeIds[activeIds.length - 1])
    : undefined;
  const selection: Selection | null = primary ? { start: primary.start, end: primary.end } : null;
  // Text för loop-området: aktivt markerat intervall eller hela projektet
  const loopRegionText = primary
    ? `${primary.start.toFixed(1)}–${primary.end.toFixed(1)} s`
    : 'Hela projektet';

  const effectiveVolume = useCallback(
    (t: { muted: boolean; solo: boolean; volume: number }): number => {
      if (anySolo) return t.solo ? t.volume : 0;
      return t.muted ? 0 : t.volume;
    },
    [anySolo],
  );

  useEffect(() => {
    offsetsRef.current = Object.fromEntries(
      (project?.tracks ?? []).map((t) => [t.id, t.offset]),
    );
  }, [project]);

  // Standard-inställningar per projekt: vid byte av projekt (nytt, öppnat,
  // importerat, kopia) nollställs BPM och snap till 120/på.
  const projectIdRef = useRef<string | null>(null);
  useEffect(() => {
    const id = project?.project_id ?? null;
    if (id !== projectIdRef.current) {
      projectIdRef.current = id;
      setBpm(120);
      setSnapEnabled(true);
    }
  }, [project?.project_id]);

  // Loop-intervall i global tid: aktiv markering (+ aktivt spårs fördröjning)
  // eller hela projektet om ingen markering är aktiv.
  useEffect(() => {
    if (!loopEnabled) {
      loopRef.current = null;
      return;
    }
    const off = activeTrack?.offset ?? 0;
    const pm = activeIds.length
      ? markers.find((m) => m.id === activeIds[activeIds.length - 1])
      : undefined;
    loopRef.current = pm
      ? { start: pm.start + off, end: pm.end + off }
      : { start: 0, end: maxDuration };
  }, [loopEnabled, markers, activeIds, activeTrack, maxDuration]);

  // Uppdatera nedräkningen ~10 ggr/s så länge något spår väntar på start
  const hasWaiting = Object.keys(waitingStarts).length > 0;
  useEffect(() => {
    if (!hasWaiting) return;
    const id = window.setInterval(() => {
      setWaitingStarts((prev) => {
        const next: Record<string, number> = {};
        for (const tid of Object.keys(prev)) {
          // Håll kvar så länge spåret väntar. Värdet = återstående GLOBAL tid
          // (offset − clock), vilket följer hastigheten eftersom clocken gör det.
          if (!waitDeadlinesRef.current.has(tid)) continue;
          const rem = (offsetsRef.current[tid] ?? 0) - currentTimeRef.current;
          next[tid] = Math.max(0, rem);
        }
        return next;
      });
    }, 100);
    return () => window.clearInterval(id);
  }, [hasWaiting]);

  // ─── State-hantering ────────────────────────────────────────────────────────

  const applyProject = useCallback((state: ProjectState, opts?: { forceTrackId?: string; reset?: boolean }) => {
    setProject(state);
    const prev = opts?.forceTrackId ?? (opts?.reset ? null : activeTrackIdRef.current);
    const nextActive = state.tracks.some((t) => t.id === prev) ? prev : state.tracks[0]?.id ?? null;
    setActiveTrackId(nextActive);
    activeTrackIdRef.current = nextActive;
    // Rensar markörminnet för spår som försvunnit
    const keep = <T,>(rec: Record<string, T>): Record<string, T> =>
      Object.fromEntries(Object.entries(rec).filter(([id]) => state.tracks.some((t) => t.id === id)));
    setMarkersByTrack((prevRec) => keep(prevRec));
    setActiveIdsByTrack((prevRec) => keep(prevRec));
    const ws = nextActive ? instancesRef.current.get(nextActive) : undefined;
    const off = nextActive ? state.tracks.find((t) => t.id === nextActive)?.offset ?? 0 : 0;
    setCurrentTime((ws?.getCurrentTime() ?? 0) + off);
  }, []);

  const runTask = useCallback(async (fn: () => Promise<void>) => {
    setIsBusy(true);
    setError(null);
    try {
      await fn();
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Okänt fel');
    } finally {
      setIsBusy(false);
    }
  }, []);

  // Delad logik för startrutin och "Nytt projekt": återanvänd senaste tomma
  // utkast (ett tomt spår, ingen historik/chatt) bland de fem senaste, annars
  // skapa ett nytt tomt projekt — så kan AI-chatten och ljudbiblioteket
  // användas direkt efter klick.
  const loadEmptyProject = useCallback(async () => {
    const listRes = await fetch(`${API_BASE}/api/projects`);
    if (listRes.ok) {
      const list: { id: string }[] = await listRes.json();
      for (const p of list.slice(0, 5)) {
        const stateRes = await fetch(`${API_BASE}/api/projects/${p.id}`);
        if (!stateRes.ok) continue;
        const state: ProjectState = await stateRes.json();
        const isEmptyDraft =
          state.tracks.length === 1 &&
          state.tracks[0].clips.length === 0 &&
          state.history.length === 0 &&
          state.chat.length === 0;
        if (isEmptyDraft) {
          applyProject(state, { reset: true });
          return;
        }
      }
    }
    const res = await fetch(`${API_BASE}/api/projects`, { method: 'POST' });
    if (!res.ok) throw await readError(res, 'Kunde inte skapa tomt projekt');
    applyProject(await res.json(), { reset: true });
  }, [applyProject]);

  // Startrutin: AI-chatten ska kunna användas direkt — säkerställ att ett projekt finns.
  const bootRef = useRef(false);
  useEffect(() => {
    if (bootRef.current) return;
    bootRef.current = true;
    void runTask(loadEmptyProject);
  }, [loadEmptyProject, runTask]);

  // ─── API: import / redigering / prompt ──────────────────────────────────────

  const handleImport = (file: File) =>
    runTask(async () => {
      const form = new FormData();
      form.append('file', file);
      if (project && activeTrackId) {
        // Klippet placeras vid playhead — global tid omvandlad till spårets lokala tid
        form.append('start_sec', String(Math.max(0, currentTime - (activeTrack?.offset ?? 0))));
        const before = project;
        const res = await fetch(
          `${API_BASE}/api/projects/${project.project_id}/tracks/${activeTrackId}/import`,
          { method: 'POST', body: form },
        );
        if (!res.ok) throw await readError(res, `Import misslyckades (${res.status})`);
        const state: ProjectState = await res.json();
        applyProject(state);
        // Landar det importerade klippet ovanpå befintliga? Erbjud att merga.
        const track = state.tracks.find((t) => t.id === activeTrackId);
        const beforeIds = new Set(
          before.tracks.find((t) => t.id === activeTrackId)?.clips.map((c) => c.id),
        );
        const added = track?.clips.find((c) => !beforeIds.has(c.id));
        if (added) {
          const others = overlappingClipIds(track, added.id);
          if (others.length > 0) {
            setClipMergePrompt({ trackId: activeTrackId, clipIds: [added.id, ...others] });
          }
        }
        return;
      }
      const res = await fetch(`${API_BASE}/api/projects/import`, { method: 'POST', body: form });
      if (!res.ok) throw await readError(res, `Import misslyckades (${res.status})`);
      applyProject(await res.json());
    });

  // Lägger ett biblioteksljud som klipp på det aktiva spåret vid playhead —
  // refererar till biblioteksfilen (ingen kopia), som AI:ns place.
  const handleAddLibraryClip = (entry: LibraryEntry) =>
    runTask(async () => {
      if (!project || !activeTrackId) return;
      const startSec = Math.max(0, currentTime - (activeTrack?.offset ?? 0));
      const before = project;
      const res = await fetch(
        `${API_BASE}/api/projects/${project.project_id}/tracks/${activeTrackId}/library-clip`,
        {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ lib_id: entry.id, start_sec: startSec }),
        },
      );
      if (!res.ok) throw await readError(res, `Kunde inte lägga till klipp (${res.status})`);
      const state: ProjectState = await res.json();
      applyProject(state);
      // Landar det nya klippet ovanpå befintliga? Erbjud att merga.
      const track = state.tracks.find((t) => t.id === activeTrackId);
      const beforeIds = new Set(
        before.tracks.find((t) => t.id === activeTrackId)?.clips.map((c) => c.id),
      );
      const added = track?.clips.find((c) => !beforeIds.has(c.id));
      if (added) {
        const others = overlappingClipIds(track, added.id);
        if (others.length > 0) {
          setClipMergePrompt({ trackId: activeTrackId, clipIds: [added.id, ...others] });
        }
      }
    });

  const handleEdit = (plan: EditPlan) =>
    runTask(async () => {
      if (!project || !activeTrack) return;
      const res = await fetch(
        `${API_BASE}/api/projects/${project.project_id}/tracks/${activeTrack.id}/edit`,
        {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(plan),
        },
      );
      if (!res.ok) throw await readError(res, `Redigering misslyckades (${res.status})`);
      applyProject(await res.json());
      void refreshLibraryJobs();
    });

  const handlePrompt = (prompt: string) => {
    if (!project) return;
    setPendingPrompt(prompt);
    void runTask(async () => {
      const body = {
        prompt,
        // Aktivt spår = standardmål för operationer utan track_id (chatten är global)
        track_id: activeTrack?.id ?? null,
        selection_start: selection?.start ?? null,
        selection_end: selection?.end ?? null,
        selections: markers.map((m) => ({ start: m.start, end: m.end })),
        active: markers
          .filter((m) => activeIds.includes(m.id))
          .map((m) => ({ start: m.start, end: m.end })),
      };
      const res = await fetch(
        `${API_BASE}/api/projects/${project.project_id}/prompt`,
        {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(body),
        },
      );
      if (!res.ok) throw await readError(res, `AI-prompt misslyckades (${res.status})`);
      applyProject(await res.json());
      void refreshLibraryJobs();
    }).finally(() => setPendingPrompt(null));
  };

  const handleBrainstorm = (prompt: string) => {
    if (!project) return;
    setPendingPrompt(prompt);
    void runTask(async () => {
      const res = await fetch(
        `${API_BASE}/api/projects/${project.project_id}/brainstorm`,
        {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ prompt }),
        },
      );
      if (!res.ok) throw await readError(res, `Brainstorm misslyckades (${res.status})`);
      applyProject(await res.json());
    }).finally(() => setPendingPrompt(null));
  };

  const handleUndo = () =>
    runTask(async () => {
      if (!project) return;
      const res = await fetch(`${API_BASE}/api/projects/${project.project_id}/undo`, {
        method: 'POST',
      });
      if (!res.ok) throw await readError(res, 'Kunde inte ångra');
      applyProject(await res.json());
    });

  const handleRedo = () =>
    runTask(async () => {
      if (!project) return;
      const res = await fetch(`${API_BASE}/api/projects/${project.project_id}/redo`, {
        method: 'POST',
      });
      if (!res.ok) throw await readError(res, 'Kunde inte göra om');
      applyProject(await res.json());
    });

  const handleExport = (format: 'wav' | 'mp3' | 'flac' | 'ogg' | 'opus' | 'm4a') =>
    runTask(async () => {
      if (!project) return;
      const res = await fetch(
        `${API_BASE}/api/projects/${project.project_id}/export?fmt=${format}`,
      );
      if (!res.ok) throw await readError(res, `Export misslyckades (${res.status})`);
      const blob = await res.blob();
      const url = URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = url;
      a.download = `redigerat_ljud.${format}`;
      a.click();
      URL.revokeObjectURL(url);
    });

  // ─── API: spår ──────────────────────────────────────────────────────────────

  const handleAddTrack = () =>
    runTask(async () => {
      if (!project) return;
      const res = await fetch(`${API_BASE}/api/projects/${project.project_id}/tracks`, {
        method: 'POST',
      });
      if (!res.ok) throw await readError(res, 'Kunde inte lägga till spår');
      const state = await res.json();
      applyProject(state, { forceTrackId: state.tracks[state.tracks.length - 1].id });
    });

  const handleRemoveTrack = (trackId: string) =>
    runTask(async () => {
      if (!project) return;
      const res = await fetch(`${API_BASE}/api/projects/${project.project_id}/tracks/${trackId}`, {
        method: 'DELETE',
      });
      if (!res.ok) throw await readError(res, 'Kunde inte ta bort spår');
      applyProject(await res.json());
    });

  // ─── API: klipp ─────────────────────────────────────────────────────────────

  // Optimistisk: klippet flyttas direkt i UI:t; PATCH:n körs i bakgrunden och
  // ersätter tillståndet när svaret kommer (vid fel rullas läget tillbaka).
  const handleClipPatch = (trackId: string, clipId: string, patch: ClipPatch) => {
    const before = project;
    if (before) setProject(applyLocalClipPatch(before, trackId, clipId, patch));
    runTask(async () => {
      if (!project) return;
      try {
        const res = await fetch(
          `${API_BASE}/api/projects/${project.project_id}/tracks/${trackId}/clips/${clipId}`,
          {
            method: 'PATCH',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(patch),
          },
        );
        if (!res.ok) throw await readError(res, 'Kunde inte ändra klipp');
        const state: ProjectState = await res.json();
        applyProject(state);
        // Overlappar det ändrade klippet andra klipp (flytt/trim)? Erbjud att merga —
        // manuella överlappningar frågas om, AI:ns place mergar tyst i backend.
        const destTrackId = patch.track_id ?? trackId;
        const others = overlappingClipIds(
          state.tracks.find((t) => t.id === destTrackId),
          clipId,
        );
        if (others.length > 0) {
          setClipMergePrompt({ trackId: destTrackId, clipIds: [clipId, ...others] });
        }
      } catch (e) {
        if (before) setProject(before);
        throw e;
      }
    });
  };

  // Användaren har bekräftat: merga de överlappande klippen till ett (backend
  // renderar blandningen till en ny källfil och ersätter klippen).
  const handleMergeClips = () =>
    runTask(async () => {
      if (!project || !clipMergePrompt) return;
      const { trackId, clipIds } = clipMergePrompt;
      const res = await fetch(
        `${API_BASE}/api/projects/${project.project_id}/tracks/${trackId}/merge-clips`,
        {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ clip_ids: clipIds }),
        },
      );
      if (!res.ok) throw await readError(res, `Kunde inte merga klipp (${res.status})`);
      setClipMergePrompt(null);
      setSelectedClipId(null); // det mergade klippet har ett nytt id
      applyProject(await res.json());
    });

  const handleSplitClip = () =>
    runTask(async () => {
      if (!project || !activeTrack || !selectedClip) return;
      const res = await fetch(
        `${API_BASE}/api/projects/${project.project_id}/tracks/${activeTrack.id}/clips/${selectedClip}/split`,
        {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ at_sec: Math.max(0, currentTime - activeTrack.offset) }),
        },
      );
      if (!res.ok) throw await readError(res, 'Kunde inte dela klipp');
      applyProject(await res.json());
    });

  const handleDeleteClip = () =>
    runTask(async () => {
      if (!project || !activeTrack || !selectedClip) return;
      const res = await fetch(
        `${API_BASE}/api/projects/${project.project_id}/tracks/${activeTrack.id}/clips/${selectedClip}`,
        { method: 'DELETE' },
      );
      if (!res.ok) throw await readError(res, 'Kunde inte ta bort klipp');
      setSelectedClipId(null);
      applyProject(await res.json());
    });

  const handleMixerChange = (trackId: string, patch: MixerPatch) =>
    runTask(async () => {
      if (!project) return;
      const res = await fetch(`${API_BASE}/api/projects/${project.project_id}/tracks/${trackId}`, {
        method: 'PATCH',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(patch),
      });
      if (!res.ok) throw await readError(res, 'Kunde inte ändra mixer');
      applyProject(await res.json());
    });

  const handleMerge = (trackIds: string[]) =>
    runTask(async () => {
      if (!project) return;
      const res = await fetch(`${API_BASE}/api/projects/${project.project_id}/tracks/merge`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ track_ids: trackIds }),
      });
      if (!res.ok) throw await readError(res, `Sammanslagning misslyckades (${res.status})`);
      const state: ProjectState = await res.json();
      setMergeOpen(false);
      // Survivor = första spåret i projektordningen (samma regel som backend)
      const ordered = project.tracks.filter((t) => trackIds.includes(t.id));
      applyProject(state, { forceTrackId: ordered[0]?.id });
    });

  // Delad zip-export: en klippt fil per intervall (spårets lokala tid)
  const exportMarkers = (list: Marker[]) =>
    runTask(async () => {
      if (!project || !activeTrack) return;
      const intervals = list.map((m) => ({ start: m.start, end: m.end }));
      if (!intervals.length) return;
      const res = await fetch(
        `${API_BASE}/api/projects/${project.project_id}/tracks/${activeTrack.id}/export-selections`,
        {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ intervals, fmt: exportFmt }),
        },
      );
      if (!res.ok) throw await readError(res, `Export av markeringar misslyckades (${res.status})`);
      const blob = await res.blob();
      const url = URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = url;
      a.download = 'klipp.zip';
      a.click();
      URL.revokeObjectURL(url);
    });

  // Tidigare funktion: exporterar bara de aktiva markeringarna (knappen är
  // inaktiverad när inget är markerat); "Exportera alla" tar med allt oavsett urval
  const handleExportSelections = () =>
    exportMarkers(markers.filter((m) => activeIds.includes(m.id)));

  const handleExportAllMarkers = () => exportMarkers(markers);

  // ─── API: projekt (nytt, öppna, byta namn, kopia) ───────────────────────────

  const handleNewProject = () =>
    runTask(async () => {
      await loadEmptyProject();
    });

  const handleLoadProject = (id: string) =>
    runTask(async () => {
      const res = await fetch(`${API_BASE}/api/projects/${id}`);
      if (!res.ok) throw await readError(res, 'Kunde inte öppna projektet');
      applyProject(await res.json(), { reset: true });
    });

  const handleRenameProject = (name: string) =>
    runTask(async () => {
      if (!project) return;
      const res = await fetch(`${API_BASE}/api/projects/${project.project_id}`, {
        method: 'PATCH',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ name }),
      });
      if (!res.ok) throw await readError(res, 'Kunde inte byta namn');
      setProject(await res.json());
    });

  const handleDuplicateProject = (name: string) =>
    runTask(async () => {
      if (!project) return;
      const res = await fetch(`${API_BASE}/api/projects/${project.project_id}/duplicate`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ name }),
      });
      if (!res.ok) throw await readError(res, 'Kunde inte spara kopia');
      applyProject(await res.json(), { reset: true });
    });

  const handleProjectDeleted = (id: string) => {
    if (id === project?.project_id) handleNewProject();
  };

  // ─── Transport: synkad uppspelning över alla spår ───────────────────────────

  const handleInstance = useCallback((trackId: string, ws: WaveSurfer | null) => {
    if (ws) instancesRef.current.set(trackId, ws);
    else {
      instancesRef.current.delete(trackId);
      playingIdsRef.current.delete(trackId);
      loadedIdsRef.current.delete(trackId);
      setIsPlaying(playingIdsRef.current.size > 0);
    }
  }, []);

  const handleLoaded = useCallback((trackId: string, loaded: boolean) => {
    if (loaded) loadedIdsRef.current.add(trackId);
    else loadedIdsRef.current.delete(trackId);
  }, []);

  const clearDelayTimers = () => {
    delayTimersRef.current.forEach((id) => clearTimeout(id));
    delayTimersRef.current.clear();
    waitDeadlinesRef.current.clear();
    setWaitingStarts({});
  };

  // Avbryt endast ett spårs väntan (timer + nedräkningsbadge)
  const clearOneDelay = useCallback((tid: string) => {
    const id = delayTimersRef.current.get(tid);
    if (id !== undefined) clearTimeout(id);
    delayTimersRef.current.delete(tid);
    waitDeadlinesRef.current.delete(tid);
    setWaitingStarts((prev) => {
      if (!(tid in prev)) return prev;
      const next = { ...prev };
      delete next[tid];
      return next;
    });
  }, []);

  // Schemalägg fördröjd start: spåret ligger kvar på position 0 med nedräkning
  // tills start. Används både vid play och när man hoppar medan ett spår väntar.
  const scheduleDelayedStart = useCallback((tid: string, ws: WaveSurfer, waitSec: number, rateOverride?: number) => {
    const prevId = delayTimersRef.current.get(tid);
    if (prevId !== undefined) clearTimeout(prevId);
    // waitSec är GLOBAL (audio-)tid och clocken går rate× realtid — omvandla till
    // verkliga millisekunder så starttimern utlöses på rätt tid oavsett hastighet.
    const rate = rateOverride || playbackRateRef.current || 1;
    const waitMs = (waitSec / rate) * 1000;
    // Registrera väntan FÖRE setTime: WaveSurfer utlöser timeupdate synkront från
    // setTime(0), och handleTime får annars skriva om den globala klockan innan
    // skyddet ("väntande spår driver inte klockan") hunnit aktiveras.
    waitDeadlinesRef.current.set(tid, performance.now() + waitMs);
    setWaitingStarts((prev) => ({ ...prev, [tid]: waitSec }));
    // Väntan gäller även ett spår som redan spelar (t.ex. omschemaläggning från
    // "Till början") — annars spelar det vidare från 0 medan nedräkningen räknas
    ws.pause();
    ws.setTime(0); // Spåret har inte börjat ännu — nollställ position
    delayTimersRef.current.set(
      tid,
      window.setTimeout(() => {
        clearOneDelay(tid);
        void ws.play();
      }, waitMs),
    );
  }, [clearOneDelay]);

  // Hastighet ändras medan ett spår väntar på sin fördröjning → rusta om starttiden
  // med ny takt, annars utlöses den gamla real-time-timern på fel global tid.
  useEffect(() => {
    if (waitDeadlinesRef.current.size === 0) return;
    for (const tid of Array.from(waitDeadlinesRef.current.keys())) {
      const ws = instancesRef.current.get(tid);
      if (!ws) continue;
      const off = offsetsRef.current[tid] ?? 0;
      const remAudio = off - currentTimeRef.current;
      if (remAudio <= 0.03) {
        // Clocken hunnit före start (t.ex. hastighet höjd medan man väntade):
        // starta direkt från nuvarande position i stället för att vänta kvar.
        clearOneDelay(tid);
        const dur = ws.getDuration();
        const local = Math.min(Math.max(0, currentTimeRef.current - off), dur);
        ws.setTime(local);
        if (local < dur - 0.05) void ws.play();
      } else {
        scheduleDelayedStart(tid, ws, remAudio, playbackRate);
      }
    }
  }, [playbackRate, scheduleDelayedStart, clearOneDelay]);

  // t är GLOBAL tid; varje spår seekas till sin lokala position (tid − fördröjning).
  // Ett spår som väntar på sin fördröjning flyttas ALDRIG — istället schemaläggs om
  // start från den nya globala tiden, eller så börjar det direkt här om man hoppat
  // förbi dess start.
  const seekAll = useCallback((t: number) => {
    const transportPlaying = playingIdsRef.current.size > 0;
    instancesRef.current.forEach((ws, tid) => {
      if (!loadedIdsRef.current.has(tid)) return; // ingen mix — varken seek eller play
      const d = ws.getDuration();
      if (d <= 0) return;
      const off = offsetsRef.current[tid] ?? 0;
      if (waitDeadlinesRef.current.has(tid)) {
        if (t >= off - 1e-6) {
          // Hoppat förbi start: avbryt väntan och spel direkt härifrån
          clearOneDelay(tid);
          const local = Math.min(Math.max(0, t - off), d);
          ws.setTime(local);
          // Vid slut: stanna — webbläsarens play() där startar om från 0
          if (local < d - 0.05) void ws.play();
        } else {
          scheduleDelayedStart(tid, ws, off - t);
        }
        return;
      }
      if (off > t + 1e-6 && transportPlaying) {
        // Hoppat före start medan något spelar: spåret väntar om (nedräkning från ny tid)
        scheduleDelayedStart(tid, ws, off - t);
        return;
      }
      const local = Math.min(Math.max(0, t - off), d);
      ws.seekTo(local / d);
      // Klart spår (spelade klart) återupptas från den nya positionen när man
      // hoppar medan uppspelningen pågår — annars fryser markören vid seek-målet
      // medan de andra spåren fortsätter och det driver isär. Vid slut: stanna
      if (transportPlaying && local < d - 0.05 && !playingIdsRef.current.has(tid)) {
        void ws.play();
      }
    });
  }, [clearOneDelay, scheduleDelayedStart]);

  const handlePlayPause = () => {
    // Endast spår med laddat media — se loadedIdsRef ovan
    const list = Array.from(instancesRef.current.entries()).filter(
      ([tid]) => loadedIdsRef.current.has(tid),
    );
    if (!list.length) return;
    if (isPlaying) {
      clearDelayTimers();
      list.forEach(([, ws]) => ws.pause());
      return;
    }
    // Spår med fördröjning börjar spela först när den globala tiden nått deras
    clearDelayTimers();
    // Ett klart spår (vid slut) startas om från 0 av webbläsarens play(). Låt det
    // därför vara om något annat spår har innehåll kvar — "play vid slut = börja
    // om från början" gäller i stället när HELA projektet är klart.
    const anyRemaining = list.some(([, ws]) => {
      const d = ws.getDuration();
      return d > 0 && ws.getCurrentTime() < d - 0.05;
    });
    // När HELA projektet är klart börjar allt om från 0: mät då även fördröjningens
    // väntan från 0 — annars blir waitSec negativt (slutposition − fördröjning) och
    // ett fördröjt spår börjar direkt trots att den globala tiden inte nått starten.
    const g0 = anyRemaining ? currentTime : 0;
    if (!anyRemaining) setCurrentTime(0);
    list.forEach(([tid, ws]) => {
      const waitSec = (offsetsRef.current[tid] ?? 0) - g0;
      if (waitSec > 0.06) {
        scheduleDelayedStart(tid, ws, waitSec);
        return;
      }
      const d = ws.getDuration();
      if (anyRemaining && d > 0 && ws.getCurrentTime() >= d - 0.05) return; // stanna vid slutet
      void ws.play();
    });
  };

  // Playhead till början: alla spår till position 0 + den globala klockan till 0.
  const handleGoToStart = useCallback(() => {
    seekAll(0);
    setCurrentTime(0);
  }, [seekAll]);

  const handleTime = useCallback((trackId: string, t: number) => {
    const off = offsetsRef.current[trackId] ?? 0;
    // Ett spår som väntar på sin fördröjning ska inte driva klockan eller loop —
    // spårets setTime(0) vid omschemaläggning får inte skriva över global tid
    if (waitDeadlinesRef.current.has(trackId)) return;
    // Loop: när globala tiden nått slutet hoppar det här spåret till början.
    const loop = loopRef.current;
    if (loop && loop.end > loop.start && off < loop.end && t + off >= loop.end - 0.03) {
      const ws = instancesRef.current.get(trackId);
      if (ws) {
        const local = Math.max(0, Math.min(loop.start - off, ws.getDuration()));
        ws.setTime(local);
        return; // setTime utlöser timeupdate som uppdaterar visningen
      }
    }
    const active = activeTrackIdRef.current;
    // Visning följer aktiva spåret; spelar det inte (tomt, paussat eller väntar
    // på sin fördröjning) följer vi vilket som helst som gör det, så att klockan
    // — och därmed "kvar tid"-visningen — inte fryser under nedräkningen
    const activeIdle =
      !active ||
      !instancesRef.current.has(active) ||
      !playingIdsRef.current.has(active);
    if (trackId === active || activeIdle) setCurrentTime(t + off);
  }, []);

  const handlePlayState = useCallback((trackId: string, playing: boolean) => {
    if (playing) playingIdsRef.current.add(trackId);
    else playingIdsRef.current.delete(trackId);
    setIsPlaying(playingIdsRef.current.size > 0);
    setPlayingIds((prev) => (prev[trackId] === playing ? prev : { ...prev, [trackId]: playing }));
  }, []);

  // Vid byte av aktivt spår: visa det spårets position
  useEffect(() => {
    const ws = activeTrackId ? instancesRef.current.get(activeTrackId) : undefined;
    const off = activeTrackId ? offsetsRef.current[activeTrackId] ?? 0 : 0;
    setCurrentTime((ws?.getCurrentTime() ?? 0) + off);
  }, [activeTrackId]);

  // ─── Markörer per spår ──────────────────────────────────────────────────────

  const handleMarkersChange = useCallback((trackId: string, ms: Marker[]) => {
    setMarkersByTrack((prev) => ({ ...prev, [trackId]: ms }));
    setActiveIdsByTrack((prev) => {
      const valid = (prev[trackId] ?? []).filter((id) => ms.some((m) => m.id === id));
      const next = valid.length ? valid : ms.length ? [ms[ms.length - 1].id] : [];
      return { ...prev, [trackId]: next };
    });
  }, []);

  const handleRemoveMarker = useCallback((trackId: string, id: string) => {
    setMarkersByTrack((prev) => ({
      ...prev,
      [trackId]: (prev[trackId] ?? []).filter((m) => m.id !== id),
    }));
    setActiveIdsByTrack((prev) => ({
      ...prev,
      [trackId]: (prev[trackId] ?? []).filter((x) => x !== id),
    }));
  }, []);

  // Vanligt klick = enda aktiv; Ctrl/CMD-klick toggle i urvalet (kan inte tömmas)
  const handleMarkerActivate = useCallback((trackId: string, id: string, additive: boolean) => {
    setActiveIdsByTrack((prev) => {
      const cur = prev[trackId] ?? [];
      let next: string[];
      if (!additive) {
        next = [id];
      } else if (cur.includes(id)) {
        const filtered = cur.filter((x) => x !== id);
        next = filtered.length ? filtered : cur;
      } else {
        next = [...cur, id];
      }
      return { ...prev, [trackId]: next };
    });
  }, []);

  // ─── Render ─────────────────────────────────────────────────────────────────

  return (
    <div className="flex flex-col h-screen bg-slate-50 overflow-hidden">
      {/* 1. Top menu */}
      <TopBar
        onImport={handleImport}
        onOpenLibrary={() => setLibraryOpen(true)}
        onUndo={handleUndo}
        onRedo={handleRedo}
        onExport={handleExport}
        canUndo={activeTrack?.can_undo ?? false}
        canRedo={activeTrack?.can_redo ?? false}
        hasProject={hasProject}
        isBusy={isBusy}
        projectName={project?.name ?? null}
        currentProjectId={project?.project_id ?? null}
        onRenameProject={handleRenameProject}
        onNewProject={handleNewProject}
        onLoadProject={handleLoadProject}
        onDuplicateProject={handleDuplicateProject}
        onProjectDeleted={handleProjectDeleted}
        soloActive={anySolo}
      />

      {/* Error banner — stannar kvar tills × trycks så meddelandet hinner läsas */}
      {error && (
        <div className="px-4 py-2 bg-red-50 border-b border-red-200 text-sm text-red-700 flex items-start gap-2">
          <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" className="shrink-0 mt-0.5">
            <circle cx="10" cy="10" r="10" />
            <line x1="10" y1="8" x2="10" y2="12" />
            <line x1="10" y1="16" x2="10.01" y2="16" />
          </svg>
          <span className="flex-1 min-w-0 break-words">{error}</span>
          <button
            type="button"
            onClick={() => setError(null)}
            title="Stäng felmeddelandet"
            className="shrink-0 px-1.5 py-0.5 text-red-400 hover:text-red-600 transition-colors"
          >
            <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.5">
              <path d="M18 6L6 18M6 6l12 12" />
            </svg>
          </button>
        </div>
      )}

      {/* Main area: timeline + toolbar on left, AI panel on right */}
      <div className="flex flex-1 overflow-hidden">
        {/* min-w-0 är avgörande: utan den kan tidslinjens contentbredd via flex-row
            (min-width:auto) göra main bredare, vilket i sin tur får Timeline att
            mäta en större laneW och växa contenten i en feedback-loop. */}
        <main className="flex flex-col flex-1 min-w-0 min-h-0 p-4 gap-3">
          {!hasProject ? (
            <div className="flex flex-col items-center justify-center flex-1 text-slate-400 gap-3">
              <svg width="48" height="48" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.5">
                <path d="M9 18V5l12-2v13" />
                <circle cx="6" cy="18" r="3" />
                <circle cx="18" cy="16" r="3" />
              </svg>
              <p className="text-sm font-medium">Ladda upp en ljudfil för att komma igång</p>
              <p className="text-xs">
                Dra och släpp ovan, eller öppna ett sparat projekt via menyn "Projekt"
              </p>
            </div>
          ) : (
            <>
              {/* 2. Global transport */}
              <TransportBar
                isPlaying={isPlaying}
                currentTime={currentTime}
                maxDuration={maxDuration}
                hasAudio={hasAudio}
                onPlayPause={handlePlayPause}
                onGoToStart={handleGoToStart}
                playbackRate={playbackRate}
                onPlaybackRateChange={setPlaybackRate}
                bpm={bpm}
                onBpmChange={setBpm}
                division={division}
                onDivisionChange={setDivision}
                snapEnabled={snapEnabled}
                onSnapToggle={() => setSnapEnabled((s) => !s)}
                loopEnabled={loopEnabled}
                onLoopToggle={() => setLoopEnabled((l) => !l)}
                loopRegionText={loopRegionText}
                markerMode={markerMode}
                onToggleMarkerMode={() => setMarkerMode((v) => !v)}
                hasMarkers={markers.length > 0}
                exportFmt={exportFmt}
                onExportFmtChange={setExportFmt}
                onExportSelections={handleExportSelections}
                canExportSelections={selection !== null && activeTrack !== null && activeTrack.clips.length > 0}
                onExportAll={handleExportAllMarkers}
                canExportAll={activeTrack !== null && activeTrack.clips.length > 0}
                zoom={zoom}
                onZoomChange={setZoom}
              />

              {/* 3. DAW-tidslinje (spårhuvuden + klippblock + linjal + playhead) */}
              <Timeline
                tracks={project.tracks}
                activeTrackId={activeTrackId}
                selectedClipId={selectedClip}
                currentTime={currentTime}
                maxDuration={maxDuration}
                zoom={zoom}
                playbackRate={playbackRate}
                bpm={bpm}
                division={division}
                snapEnabled={snapEnabled}
                busy={isBusy}
                playingIds={playingIds}
                markersByTrack={markersByTrack}
                activeIdsByTrack={activeIdsByTrack}
                markerMode={markerMode}
                canAddTrack={project.tracks.length < MAX_TRACKS}
                onActivateTrack={setActiveTrackId}
                onSelectClip={(trackId, id) => {
                  setActiveTrackId(trackId);
                  setSelectedClipId(id);
                }}
                onClipPatch={handleClipPatch}
                onMixerChange={handleMixerChange}
                onRemoveTrack={handleRemoveTrack}
                onAddTrack={handleAddTrack}
                onSeek={seekAll}
                onInstance={handleInstance}
                onTime={handleTime}
                onPlayState={handlePlayState}
                onLoaded={handleLoaded}
                onMarkerActivate={handleMarkerActivate}
                onMarkerChange={handleMarkersChange}
                effectiveVolume={effectiveVolume}
              />

              {/* 4. Manual FFmpeg toolbar */}
              <EditToolbar
                onEdit={handleEdit}
                selection={selection}
                disabled={isBusy}
                selectedClipId={selectedClip}
                onSplitClip={handleSplitClip}
                onDeleteClip={handleDeleteClip}
                onOpenMerge={() => setMergeOpen(true)}
                canMerge={project.tracks.filter((t) => t.clips.length > 0).length >= 2}
              />
            </>
          )}
        </main>

        {/* Right: AI panel — togglebar */}
        {aiOpen ? (
          <div className="shrink-0 flex flex-col relative" style={{ width: aiWidth }}>
            {/* Drag-handtag för panelens bredd — dra för att (av-)stora, dubbelklicka = återställ */}
            <div
              onPointerDown={onResizePointerDown}
              onPointerMove={onResizePointerMove}
              onPointerUp={onResizePointerUp}
              onPointerCancel={onResizePointerUp}
              onDoubleClick={() => setAiWidth(320)}
              title="Dra för att ändra bredd — dubbelklicka för att återställa"
              className="absolute left-0 top-0 bottom-0 w-1.5 z-10 cursor-col-resize touch-none hover:bg-indigo-400/50 active:bg-indigo-500/70 transition-colors"
            />
            <div className="flex justify-end px-2 pb-1">
              <button
                onClick={() => setAiOpen(false)}
                className="px-2 py-1 text-xs rounded border border-slate-200 bg-white text-slate-500 hover:bg-slate-100 transition-colors"
                title="Stäng AI-redigeringspanelen"
              >
                Dölj AI »
              </button>
            </div>
            <AIPanel
              onSubmitPrompt={handlePrompt}
              onSubmitBrainstorm={handleBrainstorm}
              trackName={activeTrack?.name ?? ''}
              history={project?.history ?? []}
              brainstorm={project?.chat ?? []}
              undoIndex={undoIndex}
              pendingPrompt={pendingPrompt}
              disabled={isBusy || !hasProject}
              llmConfig={llmConfig}
              onOpenLlmSettings={() => setLlmOpen(true)}
              markers={markers}
              activeIds={activeIds}
              onToggleActive={(id) => {
                if (activeTrackId) handleMarkerActivate(activeTrackId, id, true);
              }}
              onRemoveMarker={(id) => {
                if (activeTrackId) handleRemoveMarker(activeTrackId, id);
              }}
              onJumpMarker={(t) => seekAll(t + (activeTrack?.offset ?? 0))}
            />
          </div>
        ) : (
          <div className="shrink-0 flex flex-col items-center pt-2">
            <button
              onClick={() => setAiOpen(true)}
              className="px-2.5 py-2 rounded-lg text-xs font-bold bg-indigo-100 text-indigo-700 hover:bg-indigo-200 transition-colors"
              title="Öppna AI-redigering"
            >
              AI
            </button>
          </div>
        )}
      </div>

      {clipMergePrompt && (
        <div
          className="fixed inset-0 z-50 flex items-center justify-center bg-black/40 p-4"
          onClick={() => setClipMergePrompt(null)}
        >
          <div
            className="w-full max-w-sm rounded-lg bg-white shadow-xl border border-slate-200 p-4"
            onClick={(e) => e.stopPropagation()}
          >
            <h2 className="text-sm font-semibold text-slate-700">Överlappande klipp</h2>
            <p className="mt-1 text-xs text-slate-500 leading-relaxed">
              Klippen lägger sig ovanpå varandra. Vill du merga ihop dem till ett klipp?
              Ljudet blandas samman (trim, volym och fades bevaras) — det går alltid
              att ångra.
            </p>
            <div className="mt-4 flex justify-end gap-2">
              <button
                onClick={() => setClipMergePrompt(null)}
                className="px-3 py-2 rounded-lg text-sm font-medium bg-slate-100 text-slate-700 hover:bg-slate-200 transition-colors"
              >
                Behåll båda
              </button>
              <button
                onClick={handleMergeClips}
                disabled={isBusy}
                className="px-3 py-2 rounded-lg text-sm font-medium bg-indigo-600 text-white hover:bg-indigo-700 disabled:opacity-40 disabled:cursor-not-allowed transition-colors"
              >
                Merga till ett klipp
              </button>
            </div>
          </div>
        </div>
      )}

      {mergeOpen && project && (
        <MergeDialog
          tracks={project.tracks}
          busy={isBusy}
          onCancel={() => setMergeOpen(false)}
          onConfirm={handleMerge}
        />
      )}

      {libraryOpen && (
        <LibraryDialog
          onClose={() => setLibraryOpen(false)}
          onError={(message) => setError(message)}
          onAddToProject={project && activeTrackId ? handleAddLibraryClip : undefined}
          jobs={libraryJobs}
          onJobStarted={handleLibraryJobStarted}
        />
      )}

      {llmOpen && (
        <LlmSettingsDialog
          onClose={() => setLlmOpen(false)}
          onSaved={() => void refreshLlmConfig()}
        />
      )}
    </div>
  );
}