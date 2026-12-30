import { useRef, useState } from 'react';
import type { EditOperation, LibraryJob } from '../types';
import { describeOperation } from '../libraryEffects';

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
  { id: 'normalize', label: 'Normalisera volym', operation: { action: 'normalize', loudness_i: -16, true_peak_db: -1.5, loudness_range: 11 } },
  { id: 'volume', label: 'Volym', operation: { action: 'volume', gain_db: -3 } },
  { id: 'fade_in', label: 'Fade in', operation: { action: 'fade', fade_type: 'in', duration_sec: 1.5 } },
  { id: 'fade_out', label: 'Fade out', operation: { action: 'fade', fade_type: 'out', duration_sec: 1.5 } },
  { id: 'speed', label: 'Hastighet', operation: { action: 'speed', speed_factor: 1.25 } },
  {
    id: 'voice_enhance', label: 'Förbättra tal',
    operation: {
      action: 'voice_enhance', highpass_freq: 80, compressor_threshold_db: -18,
      compressor_ratio: 3, loudness_i: -16, true_peak_db: -1.5, loudness_range: 11,
    },
  },
  {
    id: 'remove_silence', label: 'Ta bort tystnad',
    operation: { action: 'remove_silence', silence_threshold_db: -40, silence_start_duration: 0.2, silence_stop_duration: 0.4 },
  },
  { id: 'pitch', label: 'Tonhöjd', operation: { action: 'pitch', pitch_semitones: 2 } },
  { id: 'reverse', label: 'Baklänges', operation: { action: 'reverse' } },
  {
    id: 'echo', label: 'Eko',
    operation: { action: 'echo', echo_delay_ms: 250, echo_in_gain: 0.8, echo_out_gain: 0.9, echo_decay: 0.3 },
  },
  { id: 'modulation', label: 'Modulation', operation: { action: 'modulation', modulation_type: 'chorus', modulation_rate: 0.5, modulation_depth: 8 } },
  { id: 'distortion', label: 'Bitcrusher', operation: { action: 'distortion', crush_bits: 6 } },
  { id: 'stereo_width', label: 'Stereobredd', operation: { action: 'stereo_width', stereo_factor: 2 } },
  { id: 'denoise', label: 'Brusreducering', operation: { action: 'denoise', noise_reduction: 12, noise_floor_db: -50 } },
  { id: 'deesser', label: 'De-esser', operation: { action: 'deesser', deesser_intensity: 0.5, deesser_max: 0.5 } },
  { id: 'declick', label: 'Avklickning', operation: { action: 'declick', declick_window: 55 } },
  { id: 'channel', label: 'Kanaler', operation: { action: 'channel', channel_mode: 'stereo' } },
];

/** Intervall och förval för modulation_rate/depth, per typ. */
const MODULATION_RANGES: Record<
  string,
  { rate: { min: number; max: number; step: number; default: number }; depth: { min: number; max: number; step: number; default: number; label: string } }
> = {
  chorus: {
    rate: { min: 0.1, max: 5, step: 0.1, default: 0.5 },
    depth: { min: 0, max: 100, step: 1, default: 8, label: 'Styrka (ms)' },
  },
  flanger: {
    rate: { min: 0.1, max: 10, step: 0.1, default: 0.5 },
    depth: { min: 0, max: 10, step: 0.5, default: 2, label: 'Styrka (ms)' },
  },
  aphaser: {
    rate: { min: 0.1, max: 2, step: 0.1, default: 0.5 },
    depth: { min: 0, max: 0.99, step: 0.05, default: 0.4, label: 'Avklingning' },
  },
  vibrato: {
    rate: { min: 0.1, max: 20, step: 0.5, default: 5 },
    depth: { min: 0, max: 1, step: 0.05, default: 0.5, label: 'Styrka' },
  },
  tremolo: {
    rate: { min: 0.1, max: 20, step: 0.5, default: 5 },
    depth: { min: 0, max: 1, step: 0.05, default: 0.5, label: 'Styrka' },
  },
};

interface ChainStep {
  key: number;
  operation: EditOperation;
}

const INPUT =
  'mt-1 w-full rounded-md border border-slate-200 bg-white px-2 py-1.5 text-xs text-slate-700 focus:outline-none focus:ring-2 focus:ring-indigo-400';
const LABEL = 'text-[10px] font-medium text-slate-600';

function NumberField({
  label, value, min, max, step, width = 'sm:w-32', onChange,
}: {
  label: string;
  value: number | null | undefined;
  min: number;
  max: number;
  step: number;
  width?: string;
  onChange: (raw: string) => void;
}) {
  return (
    <label className={`${LABEL} ${width}`}>
      {label}
      <input
        type="number" min={min} max={max} step={step}
        value={value ?? ''}
        onChange={(e) => onChange(e.target.value)}
        className={INPUT}
      />
    </label>
  );
}

async function detailOf(res: Response, fallback: string): Promise<string> {
  try {
    const data = await res.json();
    if (typeof data?.detail === 'string' && data.detail.trim()) return data.detail;
  } catch {
    // Använd den allmänna feltexten om svaret inte är JSON.
  }
  return fallback;
}

function effectIdFor(op: EditOperation): string {
  if (op.action === 'fade') return op.fade_type === 'out' ? 'fade_out' : 'fade_in';
  return EFFECT_OPTIONS.find((option) => option.operation.action === op.action)?.id ?? 'normalize';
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
  const [steps, setSteps] = useState<ChainStep[]>([]);
  // Steg som laddats in i editorn för redigering — stannar kvar i kedjan
  // tills det uppdateras eller redigeringen avbryts.
  const [editingKey, setEditingKey] = useState<number | null>(null);
  const nextStepKey = useRef(1);

  const chooseEffect = (id: string) => {
    const option = EFFECT_OPTIONS.find((item) => item.id === id);
    if (!option) return;
    setEffectId(id);
    setOperation({ ...option.operation });
  };

  const loadOperation = (op: EditOperation) => {
    setEffectId(effectIdFor(op));
    setOperation({ ...op });
  };

  const setNumber = (key: keyof EditOperation, value: string, emptyAsNull = true) => {
    const number = value === '' ? (emptyAsNull ? null : 0) : Number(value);
    setOperation((current) => ({ ...current, [key]: number }));
  };

  const setChannelMode = (mode: NonNullable<EditOperation['channel_mode']>) => {
    setOperation((current) => ({
      ...current,
      channel_mode: mode,
      // Indexfältet visar 0 som standard, men värdet fanns inte i state
      // förrän fältet rördes — och backend avvisar extract utan explicit
      // channel_index (422). Sätt defaulten direkt.
      ...(mode === 'extract' && current.channel_index == null ? { channel_index: 0 } : {}),
    }));
  };

  const setModulationType = (type: NonNullable<EditOperation['modulation_type']>) => {
    const range = MODULATION_RANGES[type];
    setOperation((current) => ({
      ...current,
      modulation_type: type,
      ...(range ? { modulation_rate: range.rate.default, modulation_depth: range.depth.default } : {}),
    }));
  };

  const addToChain = () => {
    if (editingKey !== null) {
      // Redigering: ersätt steget på plats i stället för att lägga till en dubblett.
      setSteps((current) =>
        current.map((step) => (step.key === editingKey ? { ...step, operation: { ...operation } } : step)),
      );
      setEditingKey(null);
      return;
    }
    setSteps((current) => [...current, { key: nextStepKey.current++, operation: { ...operation } }]);
  };

  const removeStep = (key: number) => {
    setSteps((current) => current.filter((step) => step.key !== key));
    if (editingKey === key) setEditingKey(null);
  };

  const moveStep = (key: number, delta: -1 | 1) => {
    setSteps((current) => {
      const index = current.findIndex((step) => step.key === key);
      const target = index + delta;
      if (index < 0 || target < 0 || target >= current.length) return current;
      const next = [...current];
      [next[index], next[target]] = [next[target], next[index]];
      return next;
    });
  };

  const editStep = (key: number) => {
    const step = steps.find((item) => item.key === key);
    if (!step) return;
    // Steget lämnas kvar i kedjan — bara editorn laddas med dess värden.
    setEditingKey(key);
    loadOperation(step.operation);
  };

  const handleApply = async () => {
    if (busy || selectedCount === 0) return;
    setBusy(true);
    try {
      // En ifylld kedja körs i ordning på varje fil; annars enstaka effekt.
      // Redigeras ett steg används editorns aktuella värden för det steget.
      const operations = steps.length > 0
        ? steps.map((step) => (step.key === editingKey ? operation : step.operation))
        : [operation];
      const body: {
        operations: EditOperation[];
        lib_ids: string[];
        format: LibraryJob['format'];
      } = { operations, lib_ids: libIds, format: effectFormat };
      const res = await fetch('/api/library/effects', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body),
      });
      if (!res.ok) throw new Error(await detailOf(res, `Effektjobbet kunde inte startas (${res.status})`));
      onJobStarted((await res.json()) as LibraryJob);
      setSteps([]);
      setEditingKey(null);
    } catch (err) {
      onError(err instanceof Error ? err.message : 'Effektjobbet kunde inte startas.');
    } finally {
      setBusy(false);
    }
  };

  const modulationRange = MODULATION_RANGES[operation.modulation_type ?? 'chorus'];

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
        Applicerar effekten{steps.length > 0 ? ` + ${steps.length} steg i kedjan` : ''} på {selectedCount} fil
        {selectedCount === 1 ? '' : 'er'}. Originalen och biblioteket ändras inte.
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
          <NumberField label="Gain (dB)" value={operation.gain_db} min={-30} max={30} step={0.5}
            onChange={(v) => setNumber('gain_db', v)} />
        )}
        {operation.action === 'fade' && (
          <NumberField label="Längd (s)" value={operation.duration_sec} min={0.1} max={30} step={0.1}
            onChange={(v) => setNumber('duration_sec', v)} />
        )}
        {operation.action === 'speed' && (
          <NumberField label="Faktor" value={operation.speed_factor} min={0.5} max={2} step={0.05}
            onChange={(v) => setNumber('speed_factor', v)} />
        )}
        {operation.action === 'pitch' && (
          <NumberField label="Halva toner" value={operation.pitch_semitones} min={-12} max={12} step={0.5} width="sm:w-36"
            onChange={(v) => setNumber('pitch_semitones', v)} />
        )}
        {(operation.action === 'normalize' || operation.action === 'voice_enhance') && (
          <>
            <NumberField label="Ljusstyrka I (LUFS)" value={operation.loudness_i} min={-70} max={-5} step={0.5} width="sm:w-36"
              onChange={(v) => setNumber('loudness_i', v)} />
            <NumberField label="True peak (dBTP)" value={operation.true_peak_db} min={-9} max={0} step={0.5}
              onChange={(v) => setNumber('true_peak_db', v)} />
            <NumberField label="Loudness range (LU)" value={operation.loudness_range} min={1} max={50} step={1}
              onChange={(v) => setNumber('loudness_range', v)} />
          </>
        )}
        {operation.action === 'voice_enhance' && (
          <>
            <NumberField label="Highpass (Hz)" value={operation.highpass_freq} min={20} max={1000} step={10}
              onChange={(v) => setNumber('highpass_freq', v)} />
            <NumberField label="Tröskel (dB)" value={operation.compressor_threshold_db} min={-60} max={0} step={1}
              onChange={(v) => setNumber('compressor_threshold_db', v)} />
            <NumberField label="Kvot" value={operation.compressor_ratio} min={1} max={20} step={0.5}
              onChange={(v) => setNumber('compressor_ratio', v)} />
          </>
        )}
        {operation.action === 'remove_silence' && (
          <>
            <NumberField label="Tröskel (dB)" value={operation.silence_threshold_db} min={-80} max={0} step={1}
              onChange={(v) => setNumber('silence_threshold_db', v)} />
            <NumberField label="Start (s)" value={operation.silence_start_duration} min={0} max={10} step={0.1}
              onChange={(v) => setNumber('silence_start_duration', v)} />
            <NumberField label="Stopp (s)" value={operation.silence_stop_duration} min={0} max={10} step={0.1}
              onChange={(v) => setNumber('silence_stop_duration', v)} />
          </>
        )}
        {operation.action === 'echo' && (
          <>
            <NumberField label="Fördröjning (ms)" value={operation.echo_delay_ms} min={20} max={2000} step={10} width="sm:w-36"
              onChange={(v) => setNumber('echo_delay_ms', v)} />
            <NumberField label="In-gain" value={operation.echo_in_gain} min={0} max={1} step={0.05}
              onChange={(v) => setNumber('echo_in_gain', v)} />
            <NumberField label="Ut-gain" value={operation.echo_out_gain} min={0} max={1} step={0.05}
              onChange={(v) => setNumber('echo_out_gain', v)} />
            <NumberField label="Decay" value={operation.echo_decay} min={0} max={1} step={0.05}
              onChange={(v) => setNumber('echo_decay', v)} />
          </>
        )}
        {operation.action === 'modulation' && modulationRange && (
          <>
            <label className={`${LABEL} sm:w-40`}>
              Typ
              <select
                value={operation.modulation_type ?? 'chorus'}
                onChange={(e) => setModulationType(e.target.value as NonNullable<EditOperation['modulation_type']>)}
                className={INPUT}
              >
                <option value="chorus">Chorus</option>
                <option value="flanger">Flanger</option>
                <option value="aphaser">Aphaser</option>
                <option value="vibrato">Vibrato</option>
                <option value="tremolo">Tremolo</option>
              </select>
            </label>
            <NumberField label="Hastighet (Hz)" value={operation.modulation_rate}
              min={modulationRange.rate.min} max={modulationRange.rate.max} step={modulationRange.rate.step}
              onChange={(v) => setNumber('modulation_rate', v)} />
            <NumberField label={modulationRange.depth.label} value={operation.modulation_depth}
              min={modulationRange.depth.min} max={modulationRange.depth.max} step={modulationRange.depth.step}
              onChange={(v) => setNumber('modulation_depth', v)} />
          </>
        )}
        {operation.action === 'distortion' && (
          <>
            <NumberField label="Bitar" value={operation.crush_bits} min={1} max={16} step={1}
              onChange={(v) => setNumber('crush_bits', v)} />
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
          <NumberField label="Styrka" value={operation.stereo_factor} min={-10} max={10} step={0.1}
            onChange={(v) => setNumber('stereo_factor', v)} />
        )}
        {operation.action === 'denoise' && (
          <>
            <NumberField label="Brusreducering (dB)" value={operation.noise_reduction} min={0.01} max={97} step={1} width="sm:w-36"
              onChange={(v) => setNumber('noise_reduction', v)} />
            <NumberField label="Brusgolv (dB)" value={operation.noise_floor_db} min={-80} max={-20} step={1} width="sm:w-32"
              onChange={(v) => setNumber('noise_floor_db', v)} />
          </>
        )}
        {operation.action === 'deesser' && (
          <>
            <NumberField label="Intensitet" value={operation.deesser_intensity} min={0} max={1} step={0.05}
              onChange={(v) => setNumber('deesser_intensity', v)} />
            <NumberField label="Max" value={operation.deesser_max} min={0} max={1} step={0.05}
              onChange={(v) => setNumber('deesser_max', v)} />
          </>
        )}
        {operation.action === 'declick' && (
          <NumberField label="Fönster" value={operation.declick_window} min={10} max={100} step={1}
            onChange={(v) => setNumber('declick_window', v)} />
        )}
        {operation.action === 'channel' && (
          <>
            <label className={`${LABEL} sm:w-40`}>
              Kanalåtgärd
              <select
                value={operation.channel_mode ?? 'stereo'}
                onChange={(e) => setChannelMode(e.target.value as NonNullable<EditOperation['channel_mode']>)}
                className={INPUT}
              >
                <option value="mono">Till mono</option>
                <option value="stereo">Till stereo</option>
                <option value="swap">Byt vänster/höger</option>
                <option value="extract">Extrahera kanal</option>
              </select>
            </label>
            {operation.channel_mode === 'extract' && (
              <NumberField label="Kanalindex" value={operation.channel_index ?? 0} min={0} max={7} step={1}
                onChange={(v) => setNumber('channel_index', v, false)} />
            )}
          </>
        )}
        {editingKey !== null && (
          <button
            type="button"
            onClick={() => setEditingKey(null)}
            className="w-full rounded-lg border border-slate-300 bg-white px-3 py-2 text-xs font-medium text-slate-600 hover:bg-slate-50 sm:w-auto sm:whitespace-nowrap"
          >
            Avbryt redigering
          </button>
        )}
        <button
          type="button"
          onClick={addToChain}
          className="w-full rounded-lg border border-indigo-300 bg-white px-3 py-2 text-xs font-medium text-indigo-700 hover:bg-indigo-50 sm:w-auto sm:whitespace-nowrap"
        >
          {editingKey !== null ? 'Uppdatera steg' : 'Lägg till i kedjan'}
        </button>
        <button
          type="button"
          onClick={() => void handleApply()}
          disabled={busy || selectedCount === 0}
          className="w-full rounded-lg bg-indigo-600 px-3 py-2 text-xs font-medium text-white hover:bg-indigo-700 disabled:opacity-40 disabled:cursor-not-allowed transition-colors sm:w-auto sm:whitespace-nowrap"
        >
          {busy
            ? 'Startar effektjobb…'
            : steps.length > 0
              ? `Applicera ${steps.length} effekter på ${selectedCount} fil${selectedCount === 1 ? '' : 'er'}`
              : `Applicera på ${selectedCount} fil${selectedCount === 1 ? '' : 'er'}`}
        </button>
      </div>

      {steps.length > 0 && (
        <div className="mt-3 border-t border-slate-200 pt-2">
          <div className="flex items-center justify-between">
            <span className="text-[11px] font-medium text-slate-600">
              Kedja ({steps.length} steg) — körs i ordning på varje fil
            </span>
            <button
              type="button"
              onClick={() => setSteps([])}
              className="text-[11px] text-indigo-600 hover:text-indigo-800 hover:underline"
            >
              Rensa
            </button>
          </div>
          <ol className="mt-1 space-y-1">
            {steps.map((step, index) => (
              <li
                key={step.key}
                className={`flex items-center gap-2 rounded-md bg-white px-2 py-1 text-xs text-slate-700 ring-1 ${
                  editingKey === step.key ? 'ring-2 ring-indigo-500' : 'ring-slate-200'
                }`}
              >
                <span className="font-medium text-slate-500">{index + 1}.</span>
                <span className="flex-1">{describeOperation(step.operation)}</span>
                <button
                  type="button" disabled={index === 0}
                  onClick={() => moveStep(step.key, -1)} title="Flytta upp"
                  className="px-1 text-slate-500 hover:text-slate-800 disabled:opacity-30"
                >
                  ↑
                </button>
                <button
                  type="button" disabled={index === steps.length - 1}
                  onClick={() => moveStep(step.key, 1)} title="Flytta ner"
                  className="px-1 text-slate-500 hover:text-slate-800 disabled:opacity-30"
                >
                  ↓
                </button>
                <button
                  type="button" onClick={() => editStep(step.key)}
                  className="text-indigo-600 hover:text-indigo-800 hover:underline"
                >
                  Redigera
                </button>
                <button
                  type="button" onClick={() => removeStep(step.key)}
                  className="px-1 text-slate-500 hover:text-slate-800" title="Ta bort steget"
                >
                  ×
                </button>
              </li>
            ))}
          </ol>
        </div>
      )}
    </div>
  );
}
