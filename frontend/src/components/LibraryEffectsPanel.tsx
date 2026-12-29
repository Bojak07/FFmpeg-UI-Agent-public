import { useState } from 'react';
import type { EditOperation, LibraryJob } from '../types';

interface LibraryEffectsPanelProps {
  /** Samtliga valda ljud-id:n. Ett tomt urval hindrar effektjobbet. */
  libIds: string[];
  selectedCount: number;
  onError: (message: string) => void;
  onJobStarted: (job: LibraryJob) => void;
}

interface EffectOption {
  id: string;
  label: string;
  operation: EditOperation;
}

const EFFECT_OPTIONS: EffectOption[] = [
  { id: 'normalize', label: 'Normalisera volym', operation: { action: 'normalize' } },
  { id: 'volume', label: 'Volym', operation: { action: 'volume', gain_db: -3 } },
  { id: 'fade_in', label: 'Fade in', operation: { action: 'fade', fade_type: 'in', duration_sec: 1.5 } },
  { id: 'fade_out', label: 'Fade out', operation: { action: 'fade', fade_type: 'out', duration_sec: 1.5 } },
  { id: 'speed', label: 'Hastighet', operation: { action: 'speed', speed_factor: 1.25 } },
  { id: 'voice_enhance', label: 'Förbättra tal', operation: { action: 'voice_enhance' } },
  { id: 'remove_silence', label: 'Ta bort tystnad', operation: { action: 'remove_silence' } },
  { id: 'pitch', label: 'Tonhöjd', operation: { action: 'pitch', pitch_semitones: 2 } },
  { id: 'reverse', label: 'Baklänges', operation: { action: 'reverse' } },
  { id: 'echo', label: 'Eko', operation: { action: 'echo', echo_delay_ms: 250 } },
  { id: 'modulation', label: 'Modulation', operation: { action: 'modulation', modulation_type: 'chorus' } },
  { id: 'distortion', label: 'Bitcrusher', operation: { action: 'distortion', crush_bits: 6 } },
  { id: 'stereo_width', label: 'Stereobredd', operation: { action: 'stereo_width', stereo_factor: 2 } },
  { id: 'denoise', label: 'Brusreducering', operation: { action: 'denoise' } },
  { id: 'deesser', label: 'De-esser', operation: { action: 'deesser' } },
  { id: 'declick', label: 'Avklickning', operation: { action: 'declick' } },
  { id: 'channel', label: 'Kanaler', operation: { action: 'channel', channel_mode: 'stereo' } },
];

const INPUT =
  'mt-1 w-full rounded-md border border-slate-200 bg-white px-2 py-1.5 text-xs text-slate-700 focus:outline-none focus:ring-2 focus:ring-indigo-400';
const LABEL = 'text-[10px] font-medium text-slate-600';

async function detailOf(res: Response, fallback: string): Promise<string> {
  try {
    const data = await res.json();
    if (typeof data?.detail === 'string' && data.detail.trim()) return data.detail;
  } catch {
    // Använd den allmänna feltexten om svaret inte är JSON.
  }
  return fallback;
}

export function LibraryEffectsPanel({
  libIds,
  selectedCount,
  onError,
  onJobStarted,
}: LibraryEffectsPanelProps) {
  const [effectId, setEffectId] = useState('normalize');
  const [operation, setOperation] = useState<EditOperation>({ ...EFFECT_OPTIONS[0].operation });
  const [effectFormat, setEffectFormat] = useState<LibraryJob['format']>('wav');
  const [busy, setBusy] = useState(false);

  const chooseEffect = (id: string) => {
    const option = EFFECT_OPTIONS.find((item) => item.id === id);
    if (!option) return;
    setEffectId(id);
    setOperation({ ...option.operation });
  };

  const setNumber = (key: keyof EditOperation, value: string, emptyAsNull = true) => {
    const number = value === '' ? (emptyAsNull ? null : 0) : Number(value);
    setOperation((current) => ({ ...current, [key]: number }));
  };

  const handleApply = async () => {
    if (busy || selectedCount === 0) return;
    setBusy(true);
    try {
      const body: {
        operations: EditOperation[];
        lib_ids: string[];
        format: LibraryJob['format'];
      } = { operations: [operation], lib_ids: libIds, format: effectFormat };
      const res = await fetch('/api/library/effects', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body),
      });
      if (!res.ok) throw new Error(await detailOf(res, `Effektjobbet kunde inte startas (${res.status})`));
      onJobStarted((await res.json()) as LibraryJob);
    } catch (err) {
      onError(err instanceof Error ? err.message : 'Effektjobbet kunde inte startas.');
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="mt-4 rounded-lg border border-slate-200 bg-slate-50/50 p-3">
      <div className="flex items-center justify-between gap-2">
        <h3 className="text-xs font-semibold text-slate-700">Applicera effekter</h3>
        <span className="text-[10px] text-slate-600">
          {effectFormat === 'original'
            ? 'Behåller varje fils originalformat'
            : `Utdata som ${effectFormat.toUpperCase()}`} · resultatet hämtas som ZIP
        </span>
      </div>
      <p className="mt-1 text-[10px] text-slate-600">
        Applicerar effekten på {selectedCount} fil{selectedCount === 1 ? '' : 'er'}. Originalen och biblioteket ändras inte.
      </p>
      <div className="mt-2 flex flex-col gap-2 sm:flex-row sm:flex-wrap sm:items-end">
        <label className={`${LABEL} sm:w-32`}>
          Utdataformat
          <select
            value={effectFormat}
            onChange={(e) => setEffectFormat(e.target.value as LibraryJob['format'])}
            className={INPUT}
          >
            <option value="original">Behåll originalformat</option>
            <option value="wav">WAV</option>
            <option value="mp3">MP3</option>
            <option value="flac">FLAC</option>
            <option value="ogg">OGG</option>
            <option value="opus">Opus</option>
            <option value="m4a">M4A</option>
          </select>
        </label>

        <label className={`${LABEL} sm:w-48`}>
          Effekt
          <select
            value={effectId}
            onChange={(e) => chooseEffect(e.target.value)}
            className={INPUT}
          >
            {EFFECT_OPTIONS.map((option) => (
              <option key={option.id} value={option.id}>{option.label}</option>
            ))}
          </select>
        </label>

        {operation.action === 'volume' && (
          <label className={`${LABEL} sm:w-32`}>
            Gain (dB)
            <input
              type="number" min={-30} max={30} step={0.5}
              value={operation.gain_db ?? ''}
              onChange={(e) => setNumber('gain_db', e.target.value)}
              className={INPUT}
            />
          </label>
        )}
        {(operation.action === 'fade') && (
          <label className={`${LABEL} sm:w-32`}>
            Längd (s)
            <input
              type="number" min={0.1} max={30} step={0.1}
              value={operation.duration_sec ?? ''}
              onChange={(e) => setNumber('duration_sec', e.target.value)}
              className={INPUT}
            />
          </label>
        )}
        {operation.action === 'speed' && (
          <label className={`${LABEL} sm:w-32`}>
            Faktor
            <input
              type="number" min={0.5} max={2} step={0.05}
              value={operation.speed_factor ?? ''}
              onChange={(e) => setNumber('speed_factor', e.target.value)}
              className={INPUT}
            />
          </label>
        )}
        {operation.action === 'pitch' && (
          <label className={`${LABEL} sm:w-36`}>
            Halva toner
            <input
              type="number" min={-12} max={12} step={0.5}
              value={operation.pitch_semitones ?? ''}
              onChange={(e) => setNumber('pitch_semitones', e.target.value)}
              className={INPUT}
            />
          </label>
        )}
        {operation.action === 'echo' && (
          <label className={`${LABEL} sm:w-36`}>
            Fördröjning (ms)
            <input
              type="number" min={20} max={2000} step={10}
              value={operation.echo_delay_ms ?? ''}
              onChange={(e) => setNumber('echo_delay_ms', e.target.value)}
              className={INPUT}
            />
          </label>
        )}
        {operation.action === 'modulation' && (
          <label className={`${LABEL} sm:w-40`}>
            Typ
            <select
              value={operation.modulation_type ?? 'chorus'}
              onChange={(e) => setOperation((current) => ({ ...current, modulation_type: e.target.value as typeof operation.modulation_type }))}
              className={INPUT}
            >
              <option value="chorus">Chorus</option>
              <option value="flanger">Flanger</option>
              <option value="aphaser">Aphaser</option>
              <option value="vibrato">Vibrato</option>
              <option value="tremolo">Tremolo</option>
            </select>
          </label>
        )}
        {operation.action === 'distortion' && (
          <>
            <label className={`${LABEL} sm:w-32`}>
              Bitar
              <input
                type="number" min={1} max={16} step={1}
                value={operation.crush_bits ?? ''}
                onChange={(e) => setNumber('crush_bits', e.target.value)}
                className={INPUT}
              />
            </label>
            <label className={`${LABEL} sm:w-40`}>
              Samplerate (0 = av)
              <input
                type="number" min={0} max={44100} step={1000}
                value={operation.sample_rate ?? 0}
                onChange={(e) => setOperation((current) => ({
                  ...current,
                  sample_rate: e.target.value === '' || Number(e.target.value) === 0
                    ? null
                    : Number(e.target.value),
                }))}
                className={INPUT}
              />
            </label>
          </>
        )}
        {operation.action === 'stereo_width' && (
          <label className={`${LABEL} sm:w-32`}>
            Styrka
            <input
              type="number" min={-10} max={10} step={0.1}
              value={operation.stereo_factor ?? ''}
              onChange={(e) => setNumber('stereo_factor', e.target.value)}
              className={INPUT}
            />
          </label>
        )}
        {operation.action === 'channel' && (
          <>
            <label className={`${LABEL} sm:w-40`}>
              Kanalåtgärd
              <select
                value={operation.channel_mode ?? 'stereo'}
                onChange={(e) => setOperation((current) => ({ ...current, channel_mode: e.target.value as typeof operation.channel_mode }))}
                className={INPUT}
              >
                <option value="mono">Till mono</option>
                <option value="stereo">Till stereo</option>
                <option value="swap">Byt vänster/höger</option>
                <option value="extract">Extrahera kanal</option>
              </select>
            </label>
            {operation.channel_mode === 'extract' && (
              <label className={`${LABEL} sm:w-32`}>
                Kanalindex
                <input
                  type="number" min={0} max={7} step={1}
                  value={operation.channel_index ?? 0}
                  onChange={(e) => setNumber('channel_index', e.target.value, false)}
                  className={INPUT}
                />
              </label>
            )}
          </>
        )}
        <button
          type="button"
          onClick={() => void handleApply()}
          disabled={busy || selectedCount === 0}
          className="w-full rounded-lg bg-indigo-600 px-3 py-2 text-xs font-medium text-white hover:bg-indigo-700 disabled:opacity-40 disabled:cursor-not-allowed transition-colors sm:w-auto sm:whitespace-nowrap"
        >
          {busy ? 'Startar effektjobb…' : `Applicera på ${selectedCount} fil${selectedCount === 1 ? '' : 'er'}`}
        </button>
      </div>
    </div>
  );
}
