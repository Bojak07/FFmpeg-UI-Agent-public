import { useState } from 'react';
import type { TrackState } from '../types';

interface MergeDialogProps {
  tracks: TrackState[];
  busy: boolean;
  onCancel: () => void;
  onConfirm: (trackIds: string[]) => void;
}

/** Modal för att välja vilka spår vars klipp ska slås ihop till det första spåret. */
export function MergeDialog({ tracks, busy, onCancel, onConfirm }: MergeDialogProps) {
  const withClips = tracks.filter((t) => t.clips.length > 0);
  const [selected, setSelected] = useState<Set<string>>(
    () => new Set(withClips.map((t) => t.id)),
  );

  const toggle = (id: string) =>
    setSelected((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });

  const canConfirm = selected.size >= 2 && !busy;

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/40 p-4"
      onClick={onCancel}
    >
      <div
        className="w-full max-w-md rounded-lg bg-white shadow-xl border border-slate-200 p-4"
        onClick={(e) => e.stopPropagation()}
      >
        <h2 className="text-sm font-semibold text-slate-700">Slå ihop spår till ett</h2>
        <p className="mt-1 text-xs text-slate-500">
          Klippen från de valda spåren flyttas till det första spåret i projektordningen; deras
          globala starttid bevaras. De övriga spåren tas bort. Ångra ställer tillbaka allt som det var.
        </p>
        <ul className="mt-3 space-y-1 max-h-64 overflow-y-auto">
          {tracks.map((t) => {
            const hasClips = t.clips.length > 0;
            const checked = selected.has(t.id);
            return (
              <li key={t.id}>
                <label
                  className={`flex items-center gap-2 px-2 py-1.5 rounded border text-xs transition-colors ${
                    hasClips
                      ? checked
                        ? 'bg-indigo-50 border-indigo-300 text-indigo-800'
                        : 'bg-white border-slate-200 text-slate-600 hover:bg-slate-50'
                      : 'bg-slate-50 border-slate-100 text-slate-400 opacity-60'
                  } ${hasClips ? 'cursor-pointer' : ''}`}
                >
                  <input
                    type="checkbox"
                    checked={checked}
                    disabled={!hasClips}
                    onChange={() => toggle(t.id)}
                    className="accent-indigo-600"
                  />
                  <span className="font-medium shrink-0">{t.name}</span>
                  <span className="truncate flex-1 text-right tabular-nums">
                    {t.clips.length} klipp
                  </span>
                  <span className="tabular-nums shrink-0">
                    {t.duration.toFixed(1)} s
                    {t.offset > 0 ? ` +${t.offset.toFixed(1)} s` : ''}
                  </span>
                </label>
              </li>
            );
          })}
        </ul>
        <div className="mt-4 flex justify-end gap-2">
          <button
            onClick={onCancel}
            className="px-3 py-2 rounded-lg text-sm font-medium bg-slate-100 text-slate-700 hover:bg-slate-200 transition-colors"
          >
            Avbryt
          </button>
          <button
            onClick={() => onConfirm(Array.from(selected))}
            disabled={!canConfirm}
            title={selected.size < 2 ? 'Välj minst två spår med klipp' : undefined}
            className="px-3 py-2 rounded-lg text-sm font-medium bg-indigo-600 text-white hover:bg-indigo-700 disabled:opacity-40 disabled:cursor-not-allowed transition-colors"
          >
            Slå ihop {selected.size} spår
          </button>
        </div>
      </div>
    </div>
  );
}