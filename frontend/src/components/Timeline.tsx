import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import type WaveSurfer from 'wavesurfer.js';
import type { ClipPatch, ClipState, GridDivision, Marker, MixerPatch, TrackState } from '../types';
import { AudioHost } from './AudioHost';
import { ClipBlock, type DragMode } from './ClipBlock';
import { getSourceDuration } from '../wavePeaks';
import { formatTime } from '../utils';
import { computeSnapTime, DIVISION_FACTOR, MIN_GRID_SPACING_PX } from '../snap';

const HEADER_W = 232;
const ROW_H = 78;
const RULER_H = 28;

/** Minsta tillåtna klipp efter trim (sekunder) */
const MIN_CLIP_DURATION = 0.05;

/** BandLab-liknande palett per spår (position i projektordningen) */
const TRACK_COLORS = [
  { bg: '#fef3c7', border: '#f59e0b', text: '#92400e', wave: 'rgba(180,83,9,0.55)' },
  { bg: '#ffedd5', border: '#f97316', text: '#9a3412', wave: 'rgba(194,65,12,0.55)' },
  { bg: '#fee2e2', border: '#dc2626', text: '#991b1b', wave: 'rgba(185,28,28,0.5)' },
  { bg: '#ede9fe', border: '#7c3aed', text: '#5b21b6', wave: 'rgba(109,40,217,0.5)' },
  { bg: '#cffafe', border: '#0891b2', text: '#155e75', wave: 'rgba(21,94,117,0.5)' },
  { bg: '#dcfce7', border: '#16a34a', text: '#166534', wave: 'rgba(22,101,52,0.5)' },
  { bg: '#fce7f3', border: '#db2777', text: '#9d174d', wave: 'rgba(190,24,93,0.5)' },
  { bg: '#dbeafe', border: '#2563eb', text: '#1e40af', wave: 'rgba(30,64,175,0.5)' },
  { bg: '#ecfccb', border: '#65a30d', text: '#3f6212', wave: 'rgba(77,124,15,0.5)' },
  { bg: '#ccfbf1', border: '#0d9488', text: '#115e59', wave: 'rgba(17,94,89,0.5)' },
];

function trackColor(index: number) {
  return TRACK_COLORS[index % TRACK_COLORS.length];
}

/** Klippets sluttid i källfilen: trim_out om satt, annars källans slut (skattat) */
function sourceEnd(clip: ClipState): number {
  return clip.trim_out > 0 ? clip.trim_out : clip.trim_in + clip.duration;
}

type DragMode2 = DragMode;

interface DragSession {
  pointerId: number;
  startX: number;
  clip: ClipState;
  mode: DragMode2;
}

interface DragPreview {
  clipId: string;
  mode: DragMode2;
  start: number;
  trimIn: number;
  trimOut: number;
  /** Spår under pekaren vid senaste move — målt spår vid släpp */
  targetTrackId: string | null;
}

interface MarkerDrag {
  pointerId: number;
  trackId: string;
  id: string;
  mode: 'move' | 'left' | 'right';
  startX: number;
  orig: { start: number; end: number };
  moved: boolean;
}

interface MarkerPreview {
  trackId: string;
  id: string;
  start: number;
  end: number;
}

/** Live-intervall för en markering under bildande (id:t tilldelas vid släpp) */
interface MarkerCreatePreview {
  trackId: string;
  start: number;
  end: number;
}

/** Pågående klick+dra som skapar en ny markering (markerMode på) */
interface MarkerCreateDrag {
  pointerId: number;
  trackId: string;
  startX: number;
  startTime: number;
  moved: boolean;
}

interface TimelineProps {
  tracks: TrackState[];
  activeTrackId: string | null;
  selectedClipId: string | null;
  currentTime: number;
  maxDuration: number;
  zoom: number;
  playbackRate: number;
  bpm: number | null;
  division: GridDivision;
  snapEnabled: boolean;
  busy: boolean;
  playingIds: Record<string, boolean>;
  markersByTrack: Record<string, Marker[]>;
  activeIdsByTrack: Record<string, string[]>;
  canAddTrack: boolean;
  /** Markeringsläge på: klick/dra på tom yta i ett spår skapar ny markering */
  markerMode: boolean;
  onActivateTrack: (id: string) => void;
  onSelectClip: (trackId: string, id: string | null) => void;
  onClipPatch: (trackId: string, clipId: string, patch: ClipPatch) => void;
  onMixerChange: (trackId: string, patch: MixerPatch) => void;
  onRemoveTrack: (trackId: string) => void;
  onAddTrack: () => void;
  onSeek: (globalT: number) => void;
  onInstance: (trackId: string, ws: WaveSurfer | null) => void;
  onTime: (trackId: string, t: number) => void;
  onPlayState: (trackId: string, playing: boolean) => void;
  onLoaded: (trackId: string, loaded: boolean) => void;
  onMarkerActivate: (trackId: string, id: string, additive: boolean) => void;
  onMarkerChange: (trackId: string, ms: Marker[]) => void;
  effectiveVolume: (t: { muted: boolean; solo: boolean; volume: number }) => number;
}

/** BandLab-lik DAW-vy: fasta spårhuvuden till vänster, tidslinje med klippblock till höger. */
export function Timeline({
  tracks,
  activeTrackId,
  selectedClipId,
  currentTime,
  maxDuration,
  zoom,
  playbackRate,
  bpm,
  division,
  snapEnabled,
  busy,
  playingIds,
  markersByTrack,
  activeIdsByTrack,
  canAddTrack,
  markerMode,
  onActivateTrack,
  onSelectClip,
  onClipPatch,
  onMixerChange,
  onRemoveTrack,
  onAddTrack,
  onSeek,
  onInstance,
  onTime,
  onPlayState,
  onLoaded,
  onMarkerActivate,
  onMarkerChange,
  effectiveVolume,
}: TimelineProps) {
  const scrollRef = useRef<HTMLDivElement | null>(null);
  const rulerRef = useRef<HTMLDivElement | null>(null);
  const [laneW, setLaneW] = useState(0);
  const [boxH, setBoxH] = useState(0);

  useEffect(() => {
    const el = scrollRef.current;
    if (!el) return;
    const measure = () => {
      setLaneW(Math.max(0, el.clientWidth - HEADER_W));
      setBoxH(el.clientHeight);
    };
    const ro = new ResizeObserver(measure);
    ro.observe(el);
    measure();
    return () => ro.disconnect();
  }, []);

  // Radhöjd fyller skärmen: på stora monitors blir spåren rejält högre,
  // på små hålls en minsta höjd och listan scrollar istället.
  const rowH = useMemo(() => {
    const avail = boxH - RULER_H - 12;
    if (avail <= 0) return ROW_H;
    return Math.max(64, Math.min(150, Math.floor(avail / Math.max(1, tracks.length))));
  }, [boxH, tracks.length]);

  // Gemensam tidsskala: zoom är förstärkning av fit-bredd för det längsta spåret
  const pxPerSec = useMemo(() => {
    if (maxDuration <= 0 || laneW <= 0) return 0;
    return Math.max(1, (zoom * laneW) / maxDuration);
  }, [zoom, laneW, maxDuration]);

  const contentW = Math.max(laneW, maxDuration * pxPerSec) + 160;

  // ── Snap: BPM-grid + andra klipps kanter + 0 ────────────────────────────────
  const snapTime = useCallback(
    (t: number, excludeId: string): number =>
      computeSnapTime(t, tracks, excludeId, { enabled: snapEnabled, pxPerSec, bpm, division }),
    [snapEnabled, pxPerSec, tracks, bpm, division],
  );

  // Källfilarnas längder (s) — hämtas ur samma avkodningscache som vågformarna
  // och används för att klampa högerkant-draget: ett klipp kan aldrig bli
  // längre än sin källa (annars ser blocket/vågformen ut att förlängas medan
  // ljudet förblir oförändrat).
  const srcDurRef = useRef(new Map<string, number>());
  const kickSourceDuration = useCallback((clip: ClipState) => {
    const url = `/files/${clip.source_path}`;
    if (srcDurRef.current.has(url)) return;
    srcDurRef.current.set(url, -1);
    void getSourceDuration(url).then((d) => srcDurRef.current.set(url, d));
  }, []);

  // ── Drop-target: vilket spår ligger under pekaren? ──────────────────────────
  const laneUnderPointer = useCallback((x: number, y: number): string | null => {
    const el = document.elementFromPoint(x, y);
    const lane = el?.closest?.('[data-track-id]');
    return lane?.getAttribute('data-track-id') ?? null;
  }, []);

  // ── Klipp-drag: pointer events med live-preview, commit via PATCH vid släpp ─
  const dragRef = useRef<DragSession | null>(null);
  const [preview, setPreviewState] = useState<DragPreview | null>(null);
  const previewRef = useRef<DragPreview | null>(null);
  const setPreview = useCallback((next: DragPreview | null) => {
    previewRef.current = next;
    setPreviewState(next);
  }, []);

  const onBlockPointerDown = useCallback(
    (e: React.PointerEvent, trackId: string, clip: ClipState, mode: DragMode2) => {
      // Markeringsläget på: klippdrag undertrycks så att händelsen bubblar till
      // lanet — där kan klick/dra var som helst skapa en ny markering.
      if (busy || markerMode) return;
      e.stopPropagation();
      e.preventDefault();
      kickSourceDuration(clip);
      (e.currentTarget as HTMLElement).setPointerCapture(e.pointerId);
      dragRef.current = { pointerId: e.pointerId, startX: e.clientX, clip, mode };
      setPreview({
        clipId: clip.id,
        mode,
        start: clip.start,
        trimIn: clip.trim_in,
        trimOut: clip.trim_out,
        targetTrackId: trackId,
      });
    },
    [busy, markerMode, kickSourceDuration, setPreview],
  );

  const onBlockPointerMove = useCallback(
    (e: React.PointerEvent) => {
      const s = dragRef.current;
      if (!s || e.pointerId !== s.pointerId) return;
      const clip = s.clip;
      const px = pxPerSec > 0 ? pxPerSec : 1;
      const dx = (e.clientX - s.startX) / px;
      let start = clip.start;
      let trimIn = clip.trim_in;
      let trimOut = clip.trim_out;

      if (s.mode === 'move') {
        start = snapTime(clip.start + dx, clip.id);
      } else if (s.mode === 'trim-start') {
        const d = Math.min(Math.max(dx, -clip.trim_in), clip.duration - MIN_CLIP_DURATION);
        // 0-klampt: vänsterkanten får aldrig hamna före början (ett negativt
        // flytpunktstal ska bli 0, inte ett negativt start_sec som backendn avvisar).
        start = Math.max(
          0,
          clip.start - clip.trim_in,
          Math.min(snapTime(clip.start + d, clip.id), clip.start + clip.duration - MIN_CLIP_DURATION),
        );
        trimIn = Math.max(0, clip.trim_in + (start - clip.start));
      } else {
        // Höger kant: trim_out ändras men får aldrig överskrida källans längd.
        // (Källan känns igen via avkodcachen; fallback = nulägets sluttid.)
        const effEnd = sourceEnd(clip);
        const srcDur = srcDurRef.current.get(`/files/${clip.source_path}`);
        const limit =
          srcDur !== undefined && srcDur > 0
            ? Math.max(srcDur, clip.trim_in + MIN_CLIP_DURATION)
            : effEnd;
        const end = Math.min(limit, Math.max(clip.trim_in + MIN_CLIP_DURATION, effEnd + dx));
        trimOut = end;
      }

      setPreview({
        clipId: clip.id,
        mode: s.mode,
        start,
        trimIn,
        trimOut,
        targetTrackId: laneUnderPointer(e.clientX, e.clientY),
      });
    },
    [pxPerSec, snapTime, laneUnderPointer, setPreview],
  );

  const onBlockPointerUp = useCallback(
    (e: React.PointerEvent, trackId: string) => {
      const s = dragRef.current;
      if (!s || e.pointerId !== s.pointerId) return;
      dragRef.current = null;
      const p = previewRef.current;
      const clip = s.clip;
      // Släpp utanför någon klippbana = avbryt
      const target = laneUnderPointer(e.clientX, e.clientY);
      if (!target) {
        setPreview(null);
        return;
      }
      // Klick utan förändring = välj klippet
      const unchanged =
        p !== null &&
        p.targetTrackId === trackId &&
        Math.abs(p.start - clip.start) < 1e-6 &&
        Math.abs(p.trimIn - clip.trim_in) < 1e-6 &&
        Math.abs(p.trimOut - clip.trim_out) < 1e-6;
      if (unchanged) {
        setPreview(null);
        onSelectClip(trackId, clip.id);
        return;
      }
      const patch: ClipPatch = {};
      if (target !== trackId) patch.track_id = target;
      if (p && Math.abs(p.start - clip.start) > 1e-6) patch.start_sec = p.start;
      if (p && Math.abs(p.trimIn - clip.trim_in) > 1e-6) patch.trim_in = p.trimIn;
      if (p && Math.abs(p.trimOut - clip.trim_out) > 1e-6) patch.trim_out = p.trimOut;
      setPreview(null);
      if (Object.keys(patch).length > 0) onClipPatch(trackId, clip.id, patch);
      else onSelectClip(trackId, clip.id);
    },
    [laneUnderPointer, onSelectClip, onClipPatch, setPreview],
  );

  const onBlockPointerCancel = useCallback(() => {
    dragRef.current = null;
    setPreview(null);
  }, [setPreview]);

  // ── Markör-drag: flytta/resiza/markera ──────────────────────────────────────
  // Window-lyssnare i stället för pointer-capture: draget kan lämna elementet
  // (t.ex. när högerkanten dras utåt) utan att förlora kontrollen, och fungerar
  // likadant oavsett inputkälla.
  const markerDragRef = useRef<MarkerDrag | null>(null);
  const [markerPreview, setMarkerPreviewState] = useState<MarkerPreview | null>(null);
  const markerPreviewRef = useRef<MarkerPreview | null>(null);
  const setMarkerPreview = useCallback((next: MarkerPreview | null) => {
    markerPreviewRef.current = next;
    setMarkerPreviewState(next);
  }, []);
  const markerWinRef = useRef<{ move: (ev: PointerEvent) => void; up: (ev: PointerEvent) => void; cancel: () => void } | null>(null);

  const detachMarkerWindow = useCallback(() => {
    const w = markerWinRef.current;
    if (w) {
      window.removeEventListener('pointermove', w.move);
      window.removeEventListener('pointerup', w.up);
      window.removeEventListener('pointercancel', w.cancel);
      markerWinRef.current = null;
    }
  }, []);

  const cancelMarkerDrag = useCallback(() => {
    detachMarkerWindow();
    markerDragRef.current = null;
    setMarkerPreview(null);
  }, [detachMarkerWindow, setMarkerPreview]);

  const moveMarkerPreview = useCallback(
    (ev: { pointerId: number; clientX: number }) => {
      const s = markerDragRef.current;
      if (!s || ev.pointerId !== s.pointerId) return;
      if (Math.abs(ev.clientX - s.startX) > 3) s.moved = true;
      const px = pxPerSec > 0 ? pxPerSec : 1;
      const dt = (ev.clientX - s.startX) / px;
      let start = s.orig.start;
      let end = s.orig.end;
      if (s.mode === 'move') {
        // Flytt: ny start = orig + drag, snapad; bredden behålls.
        const width = s.orig.end - s.orig.start;
        start = Math.max(0, snapTime(s.orig.start + dt, ''));
        end = start + width;
      } else if (s.mode === 'left') {
        start = Math.max(0, Math.min(snapTime(s.orig.start + dt, ''), s.orig.end - MIN_CLIP_DURATION));
        end = s.orig.end;
      } else {
        end = Math.max(s.orig.start + MIN_CLIP_DURATION, snapTime(s.orig.end + dt, ''));
        start = s.orig.start;
      }
      setMarkerPreview({ trackId: s.trackId, id: s.id, start, end });
    },
    [pxPerSec, snapTime, setMarkerPreview],
  );

  const finishMarkerDrag = useCallback(
    (ev: { pointerId: number; ctrlKey?: boolean; metaKey?: boolean }) => {
      const s = markerDragRef.current;
      if (!s || ev.pointerId !== s.pointerId) return;
      detachMarkerWindow();
      markerDragRef.current = null;
      const p = markerPreviewRef.current;
      if (!p || p.id !== s.id) {
        setMarkerPreview(null);
        return;
      }
      if (!s.moved) {
        onMarkerActivate(s.trackId, s.id, Boolean(ev.ctrlKey || ev.metaKey));
        setMarkerPreview(null);
        return;
      }
      const ms = (markersByTrack[s.trackId] ?? []).map((m) =>
        m.id === s.id ? { ...m, start: p.start, end: p.end } : m,
      );
      onMarkerActivate(s.trackId, s.id, false);
      onMarkerChange(s.trackId, ms);
      setMarkerPreview(null);
    },
    [detachMarkerWindow, markersByTrack, onMarkerActivate, onMarkerChange, setMarkerPreview],
  );

  const onMarkerPointerDown = useCallback(
    (e: React.PointerEvent, trackId: string, m: Marker, mode: MarkerDrag['mode']) => {
      e.stopPropagation();
      e.preventDefault();
      markerDragRef.current = {
        pointerId: e.pointerId,
        trackId,
        id: m.id,
        mode,
        startX: e.clientX,
        orig: { start: m.start, end: m.end },
        moved: false,
      };
      const move = (ev: PointerEvent) => moveMarkerPreview(ev);
      const up = (ev: PointerEvent) => finishMarkerDrag(ev);
      const cancel = () => cancelMarkerDrag();
      detachMarkerWindow();
      markerWinRef.current = { move, up, cancel };
      window.addEventListener('pointermove', move);
      window.addEventListener('pointerup', up);
      window.addEventListener('pointercancel', cancel);
    },
    [moveMarkerPreview, finishMarkerDrag, cancelMarkerDrag, detachMarkerWindow],
  );

  // ── Markeringsdrag (markerMode på): klick/dra på tom yta = ny markering ──────
  const createDragRef = useRef<MarkerCreateDrag | null>(null);
  const [createPreview, setCreatePreview] = useState<MarkerCreatePreview | null>(null);

  const laneTimeAt = useCallback(
    (e: React.PointerEvent) => {
      const r = (e.currentTarget as HTMLElement).getBoundingClientRect();
      const px = pxPerSec > 0 ? pxPerSec : 1;
      return Math.max(0, (e.clientX - r.left) / px);
    },
    [pxPerSec],
  );

  const onLanePointerDown = useCallback(
    (e: React.PointerEvent, track: TrackState) => {
      if (!markerMode || busy || e.button !== 0) return;
      e.preventDefault();
      (e.currentTarget as HTMLElement).setPointerCapture(e.pointerId);
      const t = laneTimeAt(e);
      createDragRef.current = {
        pointerId: e.pointerId,
        trackId: track.id,
        startX: e.clientX,
        startTime: t,
        moved: false,
      };
      setCreatePreview({ trackId: track.id, start: t, end: t });
    },
    [markerMode, busy, laneTimeAt],
  );

  const onLanePointerMove = useCallback(
    (e: React.PointerEvent) => {
      const s = createDragRef.current;
      if (!s || e.pointerId !== s.pointerId) return;
      if (Math.abs(e.clientX - s.startX) > 3) s.moved = true;
      const t = laneTimeAt(e);
      let start = Math.min(s.startTime, t);
      let end = Math.max(s.startTime, t);
      if (s.moved) {
        start = snapTime(start, '');
        end = snapTime(end, '');
        if (end - start < 0.01) end = start + 0.01;
      }
      setCreatePreview({ trackId: s.trackId, start, end });
    },
    [laneTimeAt, snapTime],
  );

  const onLanePointerUp = useCallback(
    () => {
      const s = createDragRef.current;
      if (!s) return;
      createDragRef.current = null;
      const p = createPreview;
      setCreatePreview(null);
      if (!p || p.trackId !== s.trackId) return;
      // Drag över ett rimligt intervall → markera intervallet; annars (klick,
      // eller minimal drag) → 1 s-markering vid klicktiden.
      const [start, end] =
        s.moved && p.end - p.start >= 0.05 ? [p.start, p.end] : [s.startTime, s.startTime + 1];
      const id = `mk_${Math.random().toString(36).slice(2, 8)}`;
      onMarkerChange(s.trackId, [...(markersByTrack[s.trackId] ?? []), { id, start, end }]);
      onMarkerActivate(s.trackId, id, false);
    },
    [createPreview, markersByTrack, onMarkerChange, onMarkerActivate],
  );

  const onLanePointerCancel = useCallback(() => {
    createDragRef.current = null;
    setCreatePreview(null);
  }, []);

  // Escape avbryt pågående drag (klipp eller markör)
  useEffect(() => {
    if (!preview && !markerPreview && !createPreview) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        dragRef.current = null;
        createDragRef.current = null;
        cancelMarkerDrag();
        setPreview(null);
        setCreatePreview(null);
      }
    };

    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [preview, markerPreview, createPreview, setPreview, cancelMarkerDrag]);

  // ── Linjal: klick/dra = seek ─────────────────────────────────────────────────
  const rulerDragRef = useRef(false);
  const seekFromEvent = useCallback(
    (e: React.PointerEvent | { clientX: number }) => {
      const el = rulerRef.current;
      if (!el || pxPerSec <= 0) return;
      const r = el.getBoundingClientRect();
      const t = Math.max(0, Math.min(maxDuration, (e.clientX - r.left) / pxPerSec));
      onSeek(t);
    },
    [pxPerSec, maxDuration, onSeek],
  );
  const onRulerDown = useCallback(
    (e: React.PointerEvent) => {
      rulerDragRef.current = true;
      (e.currentTarget as HTMLElement).setPointerCapture(e.pointerId);
      seekFromEvent(e);
    },
    [seekFromEvent],
  );
  const onRulerMove = useCallback(
    (e: React.PointerEvent) => {
      if (rulerDragRef.current) seekFromEvent(e);
    },
    [seekFromEvent],
  );
  const onRulerUp = useCallback(() => {
    rulerDragRef.current = false;
  }, []);

  // BPM-grid som bakgrund på raderna (svarta linjer, ljusare slag + mörkare takt).
  // Ritningen väljer egen indelning i Autoläget: när slågen är trängre än
  // MIN_GRID_SPACING_PX grupperas slagen till 2 resp. 4 takter, och grids döljs
  // helt när även det är för tätt — annars flyter linjerna ihop till streck.
  // Snapningen använder fortfarande bpmGridInterval (det musikaliska gridet).
  const gridStyle = useMemo(() => {
    if (pxPerSec <= 0 || !bpm || bpm <= 0) return undefined;
    const beat = 60 / bpm;
    let interval: number | null;
    if (division === 'auto') {
      interval = null;
      for (const cand of [beat / 4, beat / 2, beat, beat * 2, beat * 4]) {
        if (cand * pxPerSec >= MIN_GRID_SPACING_PX) {
          interval = cand;
          break;
        }
      }
    } else {
      interval = beat / DIVISION_FACTOR[division];
    }
    if (!interval) return undefined;
    const minor = interval * pxPerSec;
    const major = minor * 4;
    return {
      backgroundImage:
        'linear-gradient(to right, rgba(0,0,0,0.05) 1px, transparent 1px), linear-gradient(to right, rgba(0,0,0,0.12) 1px, transparent 1px)',
      backgroundSize: `${minor}px 100%, ${major}px 100%`,
    };
  }, [pxPerSec, bpm, division]);

  // Linjal-markeringar: välj steg så att etiketterna får andas
  const ticks = useMemo(() => {
    if (pxPerSec <= 0) return { step: 0, out: [] as number[] };
    const steps = [0.25, 0.5, 1, 2, 5, 10, 15, 30, 60, 120, 300, 600];
    const step = steps.find((s) => s * pxPerSec >= 64) ?? 900;
    const end = maxDuration + 160 / pxPerSec;
    const out: number[] = [];
    for (let t = 0; t <= end; t += step) out.push(Number(t.toFixed(3)));
    return { step, out };
  }, [pxPerSec, maxDuration]);

  return (
    <div className="relative flex flex-1 min-h-0 flex-col">
      <div
        ref={scrollRef}
        className="relative flex-1 min-h-0 overflow-auto rounded-lg border border-slate-200 bg-white"
      >
        <div className="relative" style={{ width: HEADER_W + contentW }}>
        {/* Linjal (klick/dra = seek) */}
        <div className="sticky top-0 z-30 flex" style={{ height: RULER_H }}>
          <div
            className="sticky left-0 z-40 flex items-center px-3 bg-slate-100 border-b border-r border-slate-200 text-[10px] font-semibold uppercase tracking-wider text-slate-400"
            style={{ width: HEADER_W, flexShrink: 0 }}
          >
            Spår
          </div>
          <div
            ref={rulerRef}
            className="relative flex-1 bg-slate-50 border-b border-slate-200 cursor-ew-resize touch-none select-none overflow-hidden"
            onPointerDown={onRulerDown}
            onPointerMove={onRulerMove}
            onPointerUp={onRulerUp}
          >
            {ticks.out.map((t) => (
              <span
                key={t}
                className="absolute top-0 bottom-0 border-l border-slate-200 pl-1 text-[9px] text-slate-400 tabular-nums pointer-events-none"
                style={{ left: t * pxPerSec }}
              >
                {ticks.step < 1 ? t.toFixed(1) : formatTime(t)}
              </span>
            ))}
            {pxPerSec > 0 && (
              <>
                <div
                  className="absolute top-0 bottom-0 w-px bg-red-500 pointer-events-none"
                  style={{ left: currentTime * pxPerSec }}
                />
                <div
                  className="absolute top-0 pointer-events-none"
                  style={{
                    left: currentTime * pxPerSec - 4,
                    width: 0,
                    height: 0,
                    borderLeft: '5px solid transparent',
                    borderRight: '5px solid transparent',
                    borderTop: '6px solid #ef4444',
                  }}
                />
              </>
            )}
          </div>
        </div>

        {/* Spår-rader */}
        {tracks.map((t, i) => {
          const isActive = t.id === activeTrackId;
          const color = trackColor(i);
          const markers = markersByTrack[t.id] ?? [];
          const activeIds = activeIdsByTrack[t.id] ?? [];
          const isDropTarget = preview !== null && preview.targetTrackId === t.id;
          return (
            <div
              key={t.id}
              className={`flex border-b border-slate-100 ${isActive ? 'bg-indigo-50/50' : 'bg-white'} ${
                isDropTarget ? 'ring-1 ring-inset ring-indigo-400' : ''
              }`}
              style={{ height: rowH }}
            >
              <TrackHeader
                track={t}
                isActive={isActive}
                isPlaying={playingIds[t.id] === true}
                canDelete={tracks.length > 1}
                volume={effectiveVolume(t)}
                playbackRate={playbackRate}
                onActivate={() => onActivateTrack(t.id)}
                onMixerChange={(patch) => onMixerChange(t.id, patch)}
                onRemove={() => onRemoveTrack(t.id)}
                onInstance={(ws) => onInstance(t.id, ws)}
                onTime={(time) => onTime(t.id, time)}
                onPlayState={(p) => onPlayState(t.id, p)}
                onLoaded={(l) => onLoaded(t.id, l)}
              />
              {/* Lanet är en egen stacking context (isolate) så att det fasta
                  spårhuvudet (z-20) vid scroll alltid målas över klipp,
                  markeringar och playhead inuti lanet */}
              <div
                data-track-id={t.id}
                className={`relative isolate flex-1 overflow-hidden ${markerMode ? 'cursor-crosshair' : ''}`}
                style={gridStyle}
                onPointerDown={(e) => onLanePointerDown(e, t)}
                onPointerMove={onLanePointerMove}
                onPointerUp={onLanePointerUp}
                onPointerCancel={onLanePointerCancel}
                onClick={(e) => {
                  onActivateTrack(t.id);
                  if (!(e.target as HTMLElement).closest('[data-clip-block],[data-marker-tab]')) {
                    onSelectClip(t.id, null);
                  }
                }}
              >
                {/* Spårets slut — tydlig streckad linje där ljudet tar slut */}
                {t.duration > 0 && (
                  <div
                    className="absolute top-0 bottom-0 border-l border-dashed border-slate-300 pointer-events-none"
                    style={{ left: (t.offset + t.duration) * pxPerSec }}
                    title={`Spårets slut (${formatTime(t.offset + t.duration)})`}
                  />
                )}
                {t.clips.length === 0 && (
                  <div className="absolute inset-0 flex items-center justify-center text-[10px] text-slate-400 pointer-events-none">
                    Inga klipp — dra hit filer ovan eller använd AI-prompten
                  </div>
                )}
                {t.clips.map((clip) => {
                  const drag = preview !== null && preview.clipId === clip.id ? preview : null;
                  const dragging = drag !== null;
                  const dispStart = drag ? drag.start : clip.start;
                  const dispTrimIn = drag ? drag.trimIn : clip.trim_in;
                  const dispEnd = drag
                    ? drag.trimOut > 0
                      ? drag.trimOut
                      : dispTrimIn + clip.duration
                    : sourceEnd(clip);
                  const dispDuration = Math.max(0, dispEnd - dispTrimIn);
                  const offTarget =
                    drag !== null && drag.targetTrackId !== null && drag.targetTrackId !== t.id;
                  return (
                    <ClipBlock
                      key={clip.id}
                      clip={clip}
                      sourceUrl={`/files/${clip.source_path}`}
                      color={color}
                      left={(dispStart + t.offset) * pxPerSec}
                      width={dispDuration * pxPerSec}
                      duration={dispDuration}
                      srcFrom={dispTrimIn}
                      srcTo={dispEnd}
                      selected={selectedClipId === clip.id}
                      dragging={dragging}
                      offTarget={offTarget}
                      busy={busy}
                      onPointerDown={(e, mode) => onBlockPointerDown(e, t.id, clip, mode)}
                      onPointerMove={onBlockPointerMove}
                      onPointerUp={(e) => onBlockPointerUp(e, t.id)}
                      onPointerCancel={onBlockPointerCancel}
                    />
                  );
                })}
                {/* Markeringar som gröna rutor över hela radhöjden */}
                {markers.map((m) => {
                  const mp = markerPreview !== null && markerPreview.id === m.id ? markerPreview : null;
                  const start = mp ? mp.start : m.start;
                  const end = mp ? mp.end : m.end;
                  const active = activeIds.includes(m.id);
                  return (
                    <div
                      key={m.id}
                      data-marker-tab
                      onPointerDown={(e) => onMarkerPointerDown(e, t.id, m, 'move')}
                      className={`absolute top-0 bottom-0 z-30 cursor-grab touch-none border transition-colors ${
                        active
                          ? 'bg-emerald-500/30 border-emerald-500 hover:bg-emerald-500/35'
                          : 'bg-slate-400/20 border-slate-400 hover:bg-slate-400/30'
                      }`}
                      style={{ left: start * pxPerSec, width: Math.max(8, (end - start) * pxPerSec) }}
                      title={`Markering ${m.start.toFixed(1)}–${m.end.toFixed(1)} s — dra för att flytta, dubbelklicka för att ta bort${active ? '' : ' — inaktiv (grå): klicka för att aktivera'}`}
                      onDoubleClick={(e) => {
                        e.stopPropagation();
                        onMarkerChange(
                          t.id,
                          (markersByTrack[t.id] ?? []).filter((x) => x.id !== m.id),
                        );
                      }}
                    >
                      <span
                        onPointerDown={(e) => onMarkerPointerDown(e, t.id, m, 'left')}
                        className={`absolute inset-y-0 left-0 w-2 cursor-ew-resize ${active ? 'hover:bg-emerald-600/40' : 'hover:bg-slate-500/40'}`}
                        title="Dra för att minska markeringen"
                      />
                      <span
                        onPointerDown={(e) => onMarkerPointerDown(e, t.id, m, 'right')}
                        className={`absolute inset-y-0 right-0 w-2 cursor-ew-resize ${active ? 'hover:bg-emerald-600/40' : 'hover:bg-slate-500/40'}`}
                        title="Dra för att utöka markeringen"
                      />
                    </div>
                  );
                })}
                {/* Live-förhandsvisning av ny markering under klick+dra —
                    samma gröna ruta-stil som färdiga markeringar */}
                {createPreview !== null && createPreview.trackId === t.id && (
                  <div
                    className="absolute top-0 bottom-0 z-30 bg-emerald-400/20 border border-emerald-500 pointer-events-none"
                    style={{
                      left: createPreview.start * pxPerSec,
                      width: Math.max(4, (createPreview.end - createPreview.start) * pxPerSec),
                    }}
                  />
                )}
                {/* Playhead inuti lanet — lanet isoleras (se ovan) så att
                    spårhuvudet täcker den vid scroll trots z-40 */}
                {pxPerSec > 0 && (
                  <div
                    className="absolute top-0 bottom-0 w-px bg-red-500 z-40 pointer-events-none"
                    style={{ left: currentTime * pxPerSec }}
                  />
                )}
              </div>
            </div>
          );
        })}

      </div>
      </div>

      {/* Lägg till spår — utanför scroll-containern så knappen inte följer
          med vid horisontell scroll */}
      <div className="p-1.5 shrink-0">
        <button
          onClick={onAddTrack}
          disabled={!canAddTrack || busy}
          className="px-3 py-1.5 rounded-md text-xs font-medium border-2 border-dashed border-slate-300 text-slate-500 hover:border-indigo-400 hover:text-indigo-600 disabled:opacity-40 disabled:cursor-not-allowed transition-colors"
          title={canAddTrack ? 'Lägg till ett tomt spår' : 'Max antal spår'}
        >
          + Lägg till spår
        </button>
      </div>
    </div>
  );
}

/** Fast spårhuvud: namn, högtalare (mute), S, volym, ta bort — plus den dolda
 *  ljudmotorn. Master-mute/volym finns i TransportBars master-widget. */
function TrackHeader({
  track,
  isActive,
  isPlaying,
  canDelete,
  volume,
  playbackRate,
  onActivate,
  onMixerChange,
  onRemove,
  onInstance,
  onTime,
  onPlayState,
  onLoaded,
}: {
  track: TrackState;
  isActive: boolean;
  isPlaying: boolean;
  canDelete: boolean;
  volume: number;
  playbackRate: number;
  onActivate: () => void;
  onMixerChange: (patch: MixerPatch) => void;
  onRemove: () => void;
  onInstance: (ws: WaveSurfer | null) => void;
  onTime: (t: number) => void;
  onPlayState: (playing: boolean) => void;
  onLoaded: (loaded: boolean) => void;
}) {
  return (
    <div
      className={`sticky left-0 z-20 shrink-0 border-r px-2 py-1.5 flex flex-col justify-between ${
        isActive ? 'border-indigo-200' : 'border-slate-200'
      }`}
      style={{ width: HEADER_W, flexShrink: 0, backgroundColor: isActive ? '#eef2ff' : '#f8fafc', position: 'sticky' }}
      onClick={onActivate}
    >
      <AudioHost
        audioUrl={track.audio_url}
        duration={track.duration}
        volume={volume}
        playbackRate={playbackRate}
        onInstance={onInstance}
        onTime={onTime}
        onPlayState={onPlayState}
        onLoadState={onLoaded}
      />
      <div className="flex items-center gap-1.5">
        <span
          className={`w-2 h-2 rounded-full shrink-0 ${isActive ? 'bg-indigo-500' : 'bg-slate-300'}`}
          title={isActive ? 'Aktivt spår' : 'Klicka på spåret för att göra det aktivt'}
        />
        <span className="text-[11px] font-semibold text-slate-700 truncate">{track.name}</span>
        {isPlaying && <span className="w-1.5 h-1.5 rounded-full bg-emerald-500 shrink-0" title="Spelar just nu" />}
        <span className="ml-auto text-[9px] text-slate-400 tabular-nums whitespace-nowrap">
          {track.clips.length} klipp · {formatTime(track.duration)}
        </span>
      </div>
      <div className="flex items-center gap-1" onClick={(e) => e.stopPropagation()}>
        {/* Högtalare — klick för att stänga av/på ljudet (M-knapp borta) */}
        <button
          onClick={() => onMixerChange({ muted: !track.muted })}
          className={`flex items-center justify-center w-5 h-5 rounded border transition-colors shrink-0 ${
            track.muted
              ? 'bg-rose-100 text-rose-700 border-rose-300'
              : 'bg-white text-slate-500 border-slate-200 hover:bg-slate-100'
          }`}
          title={track.muted ? 'Slå på ljudet' : 'Stäng av ljudet'}
        >
          {track.muted ? (
            <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
              <polygon points="11 5 6 9 2 9 2 15 6 15 11 19 11 5" fill="currentColor" />
              <line x1="16" y1="9" x2="22" y2="15" />
              <line x1="22" y1="9" x2="16" y2="15" />
            </svg>
          ) : (
            <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
              <polygon points="11 5 6 9 2 9 2 15 6 15 11 19 11 5" fill="currentColor" />
              <path d="M15.54 8.46a5 5 0 0 1 0 7.07" />
              <path d="M19.07 4.93a10 10 0 0 1 0 14.14" />
            </svg>
          )}
        </button>
        <button
          onClick={() => onMixerChange({ solo: !track.solo })}
          className={`px-1.5 py-0.5 text-[10px] font-bold rounded border transition-colors ${
            track.solo
              ? 'bg-amber-100 text-amber-700 border-amber-300'
              : 'bg-white text-slate-500 border-slate-200 hover:bg-slate-100'
          }`}
          title={track.solo ? 'Stäng av solo' : 'Solo (tystar de övriga spåren)'}
        >
          S
        </button>
        <input
          type="range"
          min={0}
          max={100}
          step={5}
          value={Math.round(track.volume * 100)}
          onChange={(e) => onMixerChange({ volume: Number(e.target.value) / 100 })}
          className="w-12 accent-indigo-600"
          title={`Spårvolym: ${Math.round(track.volume * 100)} %`}
        />
        <span className="text-[9px] text-slate-500 w-6 tabular-nums">{Math.round(track.volume * 100)}%</span>
        <button
          onClick={onRemove}
          disabled={!canDelete}
          className="px-1 py-0.5 text-[10px] rounded border border-slate-200 bg-white text-slate-400 hover:text-rose-600 hover:border-rose-300 disabled:opacity-30 disabled:cursor-not-allowed transition-colors"
          title={canDelete ? 'Ta bort spåret' : 'Ett projekt måste ha minst ett spår'}
        >
          ✕
        </button>
      </div>
    </div>
  );
}