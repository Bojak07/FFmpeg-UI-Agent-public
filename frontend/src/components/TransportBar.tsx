import { useEffect, useRef, useState } from 'react';
import type { GridDivision } from '../types';
import { formatTime } from '../utils';
import { readMasterLevel, setMasterMuted, setMasterVolume } from '../audioMeter';

interface TransportBarProps {
  isPlaying: boolean;
  currentTime: number;
  maxDuration: number;
  hasAudio: boolean;
  onPlayPause: () => void;
  onGoToStart: () => void;
  playbackRate: number;
  onPlaybackRateChange: (rate: number) => void;
  bpm: number | null;
  onBpmChange: (bpm: number | null) => void;
  division: GridDivision;
  onDivisionChange: (d: GridDivision) => void;
  snapEnabled: boolean;
  onSnapToggle: () => void;
  loopEnabled: boolean;
  onLoopToggle: () => void;
  loopRegionText: string;
  /** Markeringsläge av/på — klick/dra i spåren skapar då markeringar */
  markerMode: boolean;
  onToggleMarkerMode: () => void;
  /** Om det aktiva spåret har markeringar — annars döljs exportgruppen */
  hasMarkers: boolean;
  exportFmt: 'wav' | 'mp3' | 'flac' | 'ogg' | 'opus' | 'm4a';
  onExportFmtChange: (fmt: 'wav' | 'mp3' | 'flac' | 'ogg' | 'opus' | 'm4a') => void;
  onExportSelections: () => void;
  canExportSelections: boolean;
  onExportAll: () => void;
  canExportAll: boolean;
  zoom: number;
  onZoomChange: (z: number) => void;
}

const clampBpm = (v: number) => Math.max(20, Math.min(400, v));

export function TransportBar({
  isPlaying,
  currentTime,
  maxDuration,
  hasAudio,
  onPlayPause,
  onGoToStart,
  playbackRate,
  onPlaybackRateChange,
  bpm,
  onBpmChange,
  division,
  onDivisionChange,
  snapEnabled,
  onSnapToggle,
  loopEnabled,
  onLoopToggle,
  loopRegionText,
  markerMode,
  onToggleMarkerMode,
  hasMarkers,
  exportFmt,
  onExportFmtChange,
  onExportSelections,
  canExportSelections,
  onExportAll,
  canExportAll,
  zoom,
  onZoomChange,
}: TransportBarProps) {
  const tapsRef = useRef<number[]>([]);

  // Tap tempo: medelvärde av intervallen mellan tryck (startar om efter paus > 2 s)
  const handleTap = () => {
    const now = performance.now();
    const taps = tapsRef.current;
    if (taps.length && now - taps[taps.length - 1] > 2000) taps.length = 0;
    taps.push(now);
    if (taps.length >= 2) {
      const meanMs = (taps[taps.length - 1] - taps[0]) / (taps.length - 1);
      if (meanMs > 0) onBpmChange(clampBpm(Math.round(60000 / meanMs)));
    }
  };

  return (
    <div className="flex items-center gap-3 flex-wrap px-3 py-2 bg-white border border-slate-200 rounded-lg shadow-sm">
      {/* Till början — playhead till 0 s */}
      <button
        onClick={onGoToStart}
        disabled={!hasAudio}
        className="flex items-center justify-center w-9 h-9 rounded-full bg-slate-100 hover:bg-slate-200 text-slate-600 transition-colors shrink-0 disabled:opacity-40 disabled:cursor-not-allowed"
        aria-label="Till början"
        title="Sätt playhead vid början (0 s)"
      >
        <svg width="14" height="14" viewBox="0 0 24 24" fill="currentColor">
          <rect x="5" y="5" width="2.5" height="14" rx="1" />
          <polygon points="19,5 9.5,12 19,19" />
        </svg>
      </button>

      {/* Play / Pause */}
      <button
        onClick={onPlayPause}
        disabled={!hasAudio}
        className="flex items-center justify-center w-9 h-9 rounded-full bg-indigo-600 hover:bg-indigo-700 text-white transition-colors shadow-sm shrink-0 disabled:opacity-40 disabled:cursor-not-allowed"
        aria-label={isPlaying ? 'Pausa' : 'Spela'}
        title={isPlaying ? 'Pausa alla spår' : 'Spela alla spår simultant'}
      >
        {isPlaying ? (
          <svg width="14" height="14" viewBox="0 0 24 24" fill="currentColor">
            <rect x="6" y="4" width="4" height="16" />
            <rect x="14" y="4" width="4" height="16" />
          </svg>
        ) : (
          <svg width="14" height="14" viewBox="0 0 24 24" fill="currentColor">
            <polygon points="5,3 19,12 5,21" />
          </svg>
        )}
      </button>

      {/* Timecode */}
      <div className="font-mono text-sm text-indigo-900 tabular-nums shrink-0">
        {formatTime(currentTime)}
        <span className="text-indigo-400 mx-1">/</span>
        {formatTime(maxDuration)}
      </div>

      {/* Master-mätare (BandLab-lik) — moniteringsvolym + live-nivå */}
      <MasterMeterWidget />

      <div className="w-px h-6 bg-slate-200 shrink-0" />

      {/* Uppspelningshastighet (playback only —Pitch bevaras) */}
      <div className="flex items-center gap-1.5 shrink-0" title="Uppspelningshastighet (pitchen bevaras)">
        <span className="text-xs text-slate-500">Hastighet</span>
        <input
          type="range"
          min={0.25}
          max={4}
          step={0.05}
          value={playbackRate}
          onChange={(e) => onPlaybackRateChange(Number(e.target.value))}
          className="w-24 accent-indigo-600"
        />
        <button
          onClick={() => onPlaybackRateChange(1)}
          className="text-xs font-mono text-indigo-600 bg-indigo-50 border border-indigo-200 rounded px-1.5 py-0.5 hover:bg-indigo-100 tabular-nums"
          title="Klicka för att återställa till 1×"
        >
          {playbackRate.toFixed(2)}×
        </button>
      </div>

      <div className="w-px h-6 bg-slate-200 shrink-0" />

      {/* BPM + tap tempo */}
      <div className="flex items-center gap-1.5 shrink-0">
        <span className="text-xs text-slate-500">BPM</span>
        <input
          type="number"
          min={20}
          max={400}
          value={bpm ?? ''}
          placeholder="–"
          onChange={(e) => {
            const v = Number(e.target.value);
            onBpmChange(e.target.value === '' || Number.isNaN(v) ? null : clampBpm(Math.round(v)));
          }}
          className="w-14 px-1.5 py-1 text-xs rounded border border-slate-200 bg-white text-slate-700 tabular-nums focus:outline-none focus:ring-1 focus:ring-indigo-400"
          title="Ange BPM manuellt"
        />
        <button
          onClick={handleTap}
          className="px-2 py-1 text-xs font-medium rounded border border-slate-200 bg-slate-50 text-slate-600 hover:bg-indigo-50 hover:border-indigo-300 hover:text-indigo-700 transition-colors"
          title="Tryck i takt för att upptäcka BPM"
        >
          Tap
        </button>
        <button
          onClick={() => onBpmChange(clampBpm(Math.round((bpm ?? 120) * 2)))}
          className="px-1.5 py-1 text-xs rounded border border-slate-200 bg-slate-50 text-slate-600 hover:bg-indigo-50 hover:border-indigo-300 transition-colors"
          title="Dubbla BPM"
        >
          ×2
        </button>
        <button
          onClick={() => onBpmChange(clampBpm(Math.round((bpm ?? 120) / 2)))}
          className="px-1.5 py-1 text-xs rounded border border-slate-200 bg-slate-50 text-slate-600 hover:bg-indigo-50 hover:border-indigo-300 transition-colors"
          title="Halvera BPM"
        >
          ÷2
        </button>
      </div>

      {/* Grid-division + snap */}
      <div className="flex items-center gap-1.5 shrink-0">
        <select
          value={division}
          onChange={(e) => onDivisionChange(e.target.value === 'auto' ? 'auto' : (Number(e.target.value) as GridDivision))}
          className="text-xs rounded border border-slate-200 bg-white text-slate-600 px-1 py-1"
          title="Uppdelning av grid-linjerna (Auto väljer finare linjer ju mer man zoomar in)"
        >
          <option value="auto">Grid: Auto</option>
          <option value="4">Grid: 1/4</option>
          <option value="8">Grid: 1/8</option>
          <option value="16">Grid: 1/16</option>
        </select>
        <button
          onClick={onSnapToggle}
          className={`flex items-center justify-center w-7 h-7 rounded border transition-colors ${
            snapEnabled
              ? 'bg-indigo-600 border-indigo-600 text-white'
              : 'bg-slate-50 border-slate-200 text-slate-400 hover:bg-slate-100'
          }`}
          title={snapEnabled ? 'Snap till grid: PÅ' : 'Snap till grid: AV (magnet)'}
        >
          <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
            <path d="M5 3v8a7 7 0 0 0 14 0V3" />
            <path d="M5 3h5v4H5zM14 3h5v4h-5z" fill="currentColor" stroke="none" />
          </svg>
        </button>
      </div>

      {/* Loop: aktivt markerat intervall eller hela projektet */}
      <div className="flex items-center gap-1.5 shrink-0">
        <button
          onClick={onLoopToggle}
          className={`flex items-center justify-center w-7 h-7 rounded border transition-colors ${
            loopEnabled
              ? 'bg-indigo-600 border-indigo-600 text-white'
              : 'bg-slate-50 border-slate-200 text-slate-400 hover:bg-slate-100'
          }`}
          title={loopEnabled ? `Loop PÅ — ${loopRegionText}. Klicka för att stänga av` : `Loop AV — ${loopRegionText}. Klicka för att starta loop`}
        >
          <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
            <polyline points="17 1 21 5 17 9" />
            <path d="M3 11V9a4 4 0 0 1 4-4h14" />
            <polyline points="7 23 3 19 7 15" />
            <path d="M21 13v2a4 4 0 0 1-4 4H3" />
          </svg>
        </button>
        {loopEnabled && (
          <span className="text-[10px] text-indigo-500 tabular-nums max-w-28 truncate">
            {loopRegionText}
          </span>
        )}
        {/* Markeringsläge — klick/dra i ett spår skapar ny markering */}
        <button
          onClick={onToggleMarkerMode}
          className={`flex items-center justify-center w-7 h-7 rounded border transition-colors ${
            markerMode
              ? 'bg-emerald-600 border-emerald-600 text-white'
              : 'bg-slate-50 border-slate-200 text-slate-400 hover:bg-slate-100'
          }`}
          title={
            markerMode
              ? 'Markeringsläget är PÅ — klicka och dra i ett spår för att markera ett intervall. Klicka för att stänga av'
              : 'Markeringsläge AV — klicka för att markera intervall i ljudspåren (klick och dra)'
          }
        >
          {/* Streckad ruta — matchar markeringarnas utseende i tidslinjen */}
          <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
            <rect width="18" height="18" x="3" y="3" rx="2" strokeDasharray="4 4" />
          </svg>
        </button>
        {/* Export av markeringar — grupperad med formatvalet, visas när spåret har markeringar */}
        {hasMarkers && (
          <div className="flex items-center gap-1 shrink-0 rounded-md border border-slate-200 bg-slate-50 px-1.5 py-0.5">
            <select
              value={exportFmt}
              onChange={(e) => onExportFmtChange(e.target.value as 'wav' | 'mp3' | 'flac' | 'ogg' | 'opus' | 'm4a')}
              className="text-xs rounded border border-slate-200 bg-white px-1 py-0.5 text-slate-600 focus:outline-none focus:ring-1 focus:ring-indigo-400"
              title="Format för export av markeringar"
            >
              <option value="wav">WAV</option>
              <option value="mp3">MP3</option>
              <option value="flac">FLAC</option>
              <option value="ogg">OGG</option>
              <option value="opus">OPUS</option>
              <option value="m4a">M4A (AAC)</option>
            </select>
            <button
              onClick={onExportSelections}
              disabled={!canExportSelections}
              title={
                canExportSelections
                  ? 'Exporterar de markerade (aktiva) markeringarna som egna filer (zip)'
                  : 'Klicka på en markering för att aktivera den — eller använd "Exportera alla"'
              }
              className="rounded px-2 py-1 text-xs font-medium text-slate-700 hover:bg-indigo-50 hover:text-indigo-700 disabled:opacity-40 disabled:cursor-not-allowed transition-colors"
            >
              Exportera markeringar…
            </button>
            <button
              onClick={onExportAll}
              disabled={!canExportAll}
              title="Exporterar alla markeringar som egna filer (zip) — oavsett vad som är markerat"
              className="rounded px-2 py-1 text-xs font-medium text-slate-700 hover:bg-indigo-50 hover:text-indigo-700 disabled:opacity-40 disabled:cursor-not-allowed transition-colors"
            >
              Exportera alla…
            </button>
          </div>
        )}
      </div>

      {/* Zoom */}
      <div className="flex items-center gap-2 ml-auto shrink-0" title="Zooma vågformerna (1x = anpassa det längsta spåret till skärmen)">
        <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" className="text-indigo-400 shrink-0">
          <circle cx="11" cy="11" r="8" />
          <line x1="21" y1="21" x2="16.65" y2="16.65" />
          <line x1="11" y1="8" x2="11" y2="14" />
          <line x1="8" y1="11" x2="14" y2="11" />
        </svg>
        <input
          type="range"
          min={1}
          max={40}
          step={1}
          value={zoom}
          onChange={(e) => onZoomChange(Number(e.target.value))}
          className="w-28 accent-indigo-600"
        />
        <span className="text-xs text-indigo-500 w-8 tabular-nums">{zoom}x</span>
      </div>
    </div>
  );
}

const MASTER_VOLUME_KEY = 'ffmpeg-ui-master-volume';
const MASTER_MUTED_KEY = 'ffmpeg-ui-master-muted';

function loadStoredVolume(): number {
  const raw = localStorage.getItem(MASTER_VOLUME_KEY);
  const v = raw === null ? NaN : Number(raw);
  return Number.isFinite(v) ? Math.max(0, Math.min(1, v)) : 1;
}

function loadStoredMuted(): boolean {
  return localStorage.getItem(MASTER_MUTED_KEY) === '1';
}

/**
 * BandLab-lik master-widget i verktygsraden: högtalare (klick = tysta allt;
 * dra påstången medan muteat väcker ljudet), dragbar volymstång (handtag =
 * volym, fyllning = live-nivån) och dB-avläsning. Master-volymen är monitering
 * (påverkar inte export) och sparas i localStorage. Nivån läses av
 * readMasterLevel i en rAF-loop och skrivs direkt till DOM via ref — ingen
 * React-state per frame.
 */
function MasterMeterWidget() {
  const [volume, setVolume] = useState(loadStoredVolume);
  const [muted, setMuted] = useState(loadStoredMuted);
  const barRef = useRef<HTMLDivElement | null>(null);
  const maskRef = useRef<HTMLDivElement | null>(null);
  const dbRef = useRef<HTMLSpanElement | null>(null);

  // Applicera + spara vald volym/mute — grafen skapas vid första spelningen,
  // värderna väntar redo i audioMeter tills dess
  useEffect(() => {
    setMasterVolume(volume);
    localStorage.setItem(MASTER_VOLUME_KEY, String(volume));
  }, [volume]);
  useEffect(() => {
    setMasterMuted(muted);
    localStorage.setItem(MASTER_MUTED_KEY, muted ? '1' : '0');
  }, [muted]);

  // Nivåloopen — skriver mask + dB varje frame när grafen finns
  useEffect(() => {
    let raf = 0;
    const tick = () => {
      const l = readMasterLevel();
      if (l) {
        const mask = maskRef.current;
        if (mask) mask.style.width = `${((1 - l.level) * 100).toFixed(1)}%`;
        const text = dbRef.current;
        if (text) text.textContent = l.db <= -50 ? '-∞ dB' : `${l.db >= 0 ? '+' : ''}${l.db.toFixed(1)} dB`;
      }
      raf = requestAnimationFrame(tick);
    };
    raf = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(raf);
  }, []);

  const setVolumeFromX = (clientX: number) => {
    const bar = barRef.current;
    if (!bar) return;
    const r = bar.getBoundingClientRect();
    const pct = Math.max(0, Math.min(1, (clientX - r.left) / r.width));
    setVolume(Math.round(pct * 20) / 20); // 5 % steg — samma som spårvolym-slide:r
  };

  return (
    <div
      className="flex items-center gap-1.5 shrink-0 rounded-md border border-slate-200 bg-slate-50 px-1.5 py-1"
      title="Master-volym (monitering — påverkar inte export)"
    >
      <button
        onClick={() => setMuted((m) => !m)}
        className={`flex items-center justify-center w-5 h-5 rounded border transition-colors shrink-0 ${
          muted
            ? 'bg-rose-100 text-rose-700 border-rose-300'
            : 'bg-white text-slate-500 border-slate-200 hover:bg-slate-100'
        }`}
        title={muted ? 'Slå på ljudet' : 'Tysta hela projektet'}
      >
        {muted ? (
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
      <div
        ref={barRef}
        onPointerDown={(e) => {
          e.preventDefault();
          setVolumeFromX(e.clientX);
          if (muted) setMuted(false); // dra medan muteat → ljudet tillbaka
          const move = (ev: PointerEvent) => setVolumeFromX(ev.clientX);
          const up = () => {
            window.removeEventListener('pointermove', move);
            window.removeEventListener('pointerup', up);
          };
          window.addEventListener('pointermove', move);
          window.addEventListener('pointerup', up);
        }}
        className="relative w-24 h-1.5 rounded-full bg-slate-200 cursor-pointer touch-none shrink-0"
        title="Dra för master-volym"
      >
        <div
          className="absolute inset-0 rounded-full"
          style={{ background: 'linear-gradient(to right, #14b8a6 0%, #22c55e 40%, #facc15 62%, #fb923c 80%, #ef4444 100%)' }}
        />
        {/* Maskerar den ej ifyllda högra delen — gradienten avslöjas från vänster */}
        <div ref={maskRef} className="absolute top-0 right-0 h-full bg-slate-200 rounded-r-full" style={{ width: '100%' }} />
        {/* Handtag = volym (dragbar); fyllningen = live-nivå */}
        <span
          className="absolute top-1/2 -translate-y-1/2 -translate-x-1/2 w-2.5 h-2.5 rounded-full bg-white border border-slate-300 shadow-sm pointer-events-none"
          style={{ left: `${volume * 100}%` }}
        />
      </div>
      <span ref={dbRef} className="text-[9px] text-slate-500 tabular-nums whitespace-nowrap w-11 text-right shrink-0">
        -∞ dB
      </span>
    </div>
  );
}