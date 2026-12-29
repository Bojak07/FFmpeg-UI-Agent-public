import { useEffect, useRef, useState } from 'react';
import type { LibraryEntry, LibraryJob } from '../types';
import { filterLibraryEntries, libraryFileType, toggleFilterValue } from '../libraryFilters';
import { LibraryJobStatus } from './LibraryJobStatus';
import { LibraryEffectsPanel } from './LibraryEffectsPanel';

const LIBRARY_PAGE_SIZE = 25;

interface LibraryDialogProps {
  onClose: () => void;
  onError: (message: string) => void;
  /** Lägger filen som klipp på det aktiva spåret vid playhead — undefined om
   *  inget projekt/spår är valt (då döljs + -knappen per rad) */
  onAddToProject?: (entry: LibraryEntry) => void;
  jobs: LibraryJob[];
  onJobStarted: (job: LibraryJob) => void;
}

// Backendns fel-svar innehåller en "detail"-text som är mer användbar än en
// generisk statusrad (samma konvention som App.tsx readError).
async function detailOf(res: Response, fallback: string): Promise<string> {
  try {
    const data = await res.json();
    if (typeof data?.detail === 'string' && data.detail.trim()) return data.detail;
  } catch {
    // bodyn var inte JSON — falla tillbaka på fallback
  }
  return fallback;
}

/** Modal för det globala ljudbiblioteket — import, förhandslyssning, borttag
 *  och placering som klipp på tidslinjen (om ett projekt är öppet). */
export function LibraryDialog({ onClose, onError, onAddToProject, jobs, onJobStarted }: LibraryDialogProps) {
  const [entries, setEntries] = useState<LibraryEntry[]>([]);
  const [page, setPage] = useState(0);
  const [busy, setBusy] = useState(false);
  const [convertBusy, setConvertBusy] = useState(false);
  const [targetFormat, setTargetFormat] = useState<'wav' | 'mp3' | 'flac' | 'ogg' | 'opus' | 'm4a'>('mp3');
  // null följer sök-/filterurvalet; en Set är ett explicit, anpassat urval.
  const [selectedAudioIds, setSelectedAudioIds] = useState<Set<string> | null>(null);
  const [playingId, setPlayingId] = useState<string | null>(null);
  // Sökfält och checkboxfilter gäller både bibliotekslistan och det filtrerade urvalet.
  const [query, setQuery] = useState('');
  const [selectedFolders, setSelectedFolders] = useState<string[]>([]);
  const [selectedFileTypes, setSelectedFileTypes] = useState<string[]>([]);
  const folderOptions = Array.from(new Set(entries.map((e) => e.folder))).sort((a, b) =>
    a.localeCompare(b),
  );

  const fileTypes = Array.from(new Set(entries.map((entry) => libraryFileType(entry)))).sort();
  const filtered = filterLibraryEntries(entries, query, selectedFolders, selectedFileTypes);
  const pageCount = Math.max(1, Math.ceil(filtered.length / LIBRARY_PAGE_SIZE));
  const currentPage = Math.min(page, pageCount - 1);
  const pageStart = currentPage * LIBRARY_PAGE_SIZE;
  const visibleEntries = filtered.slice(pageStart, pageStart + LIBRARY_PAGE_SIZE);
  const hasFilters = query.trim().length > 0 || selectedFolders.length > 0 || selectedFileTypes.length > 0;
  const activeSelectedIds = selectedAudioIds ?? new Set(filtered.map((entry) => entry.id));
  const selectedEntries = entries.filter((entry) => activeSelectedIds.has(entry.id));
  const selectedCount = selectedEntries.length;

  const fileInputRef = useRef<HTMLInputElement>(null);
  const folderInputRef = useRef<HTMLInputElement>(null);
  const audioRef = useRef<HTMLAudioElement | null>(null);

  const stopPlayback = () => {
    audioRef.current?.pause();
    audioRef.current = null;
    setPlayingId(null);
  };

  const toggleAudioSelected = (id: string) => {
    setSelectedAudioIds((current) => {
      const next = new Set(current ?? filtered.map((entry) => entry.id));
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  };

  const selectAllFiltered = () => {
    setSelectedAudioIds(new Set(filtered.map((entry) => entry.id)));
  };

  const deselectAll = () => setSelectedAudioIds(new Set<string>());

  // Ladda listan en gång vid öppning; stanna ljudet vid stängning
  useEffect(() => {
    void (async () => {
      try {
        const res = await fetch('/api/library');
        if (res.ok) {
          setEntries(await res.json());
          setSelectedAudioIds(null);
          setPage(0);
        }
      } catch {
        // backendn otillgänglig — listan förblir tom
      }
    })();
    return stopPlayback;
  }, []);

  const handleImport = async (files: FileList | null) => {
    if (!files || files.length === 0) return;
    setBusy(true);
    try {
      const form = new FormData();
      // paths = webkitRelativePath per fil (samma ordning som files) så att
      // backend kan bevara mappstrukturen vid mappuppladdning. Vanliga filval
      // har inget webkitRelativePath → fallbacken ger mapp "".
      for (const f of Array.from(files)) {
        form.append('files', f);
        const rel = (f as File & { webkitRelativePath?: string }).webkitRelativePath;
        form.append('paths', rel || f.name);
      }
      const res = await fetch('/api/library/import', { method: 'POST', body: form });
      if (!res.ok) throw new Error(await detailOf(res, `Import misslyckades (${res.status})`));
      setEntries(await res.json());
      setPage(0);
    } catch (err) {
      onError(err instanceof Error ? err.message : 'Importen misslyckades.');
    } finally {
      setBusy(false);
    }
  };

  const handleDelete = async (entry: LibraryEntry) => {
    if (!window.confirm(`Ta bort "${entry.name}" från biblioteket?`)) return;
    setBusy(true);
    try {
      const res = await fetch(`/api/library/${entry.id}`, { method: 'DELETE' });
      if (!res.ok) throw new Error(await detailOf(res, `Kunde inte ta bort filen (${res.status})`));
      if (playingId === entry.id) stopPlayback();
      setEntries(await res.json());
      setSelectedAudioIds((current) =>
        current ? new Set([...current].filter((id) => id !== entry.id)) : null,
      );
      setPage(0);
    } catch (err) {
      onError(err instanceof Error ? err.message : 'Kunde inte ta bort filen.');
    } finally {
      setBusy(false);
    }
  };

  const handleConvert = async () => {
    if (convertBusy || selectedCount === 0) return;
    setConvertBusy(true);
    const body: { format: typeof targetFormat; lib_ids: string[] } = {
      format: targetFormat,
      lib_ids: selectedEntries.map((entry) => entry.id),
    };
    try {
      const res = await fetch('/api/library/convert', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body),
      });
      if (!res.ok) throw new Error(await detailOf(res, `Konvertering kunde inte startas (${res.status})`));
      const job = (await res.json()) as LibraryJob;
      onJobStarted(job);
    } catch (err) {
      onError(err instanceof Error ? err.message : 'Konverteringen kunde inte startas.');
    } finally {
      setConvertBusy(false);
    }
  };

  const togglePlay = (entry: LibraryEntry) => {
    if (playingId === entry.id) {
      stopPlayback();
      return;
    }
    audioRef.current?.pause();
    const audio = new Audio(`/files/library/${entry.filename}`);
    audio.onended = () => {
      audioRef.current = null;
      setPlayingId(null);
    };
    audioRef.current = audio;
    setPlayingId(entry.id);
    void audio.play();
  };

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/40 p-0 sm:p-4"
      onClick={onClose}
    >
      <div
        className="flex h-full w-full flex-col overflow-hidden bg-white px-4 pt-4 sm:h-[90vh] sm:max-w-4xl sm:rounded-lg sm:border sm:border-slate-200 sm:shadow-xl"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="min-h-0 flex-1 overflow-y-auto pb-4">
        <h2 className="text-sm font-semibold text-slate-700">Ljudbibliotek</h2>
        <p className="mt-1 text-xs text-slate-500">
          Biblioteket är globalt och kan användas i alla projekt. Mappuppladdning bevarar
          undermapparnas struktur. När ett projekt är öppet kan du använda +-knappen på en rad
          för att lägga ljudet som klipp vid playhead, eller be AI:n i chatten att placera ljudet
          på spåren.
        </p>


        {entries.length > 0 && (
          <div>
            <div className="mt-4 rounded-lg border border-slate-200 bg-slate-50/50 p-3">
              <div className="flex items-center justify-between gap-2">
                <h3 className="text-xs font-semibold text-slate-700">Konvertera bibliotek</h3>
                <span className="text-[10px] text-slate-600">Resultatet hämtas som ZIP</span>
              </div>
              <p className="mt-1 text-[10px] text-slate-600">
                Skapar konverterade kopior av {selectedCount} fil{selectedCount === 1 ? '' : 'er'} i valt format. Originalen och biblioteket ändras inte.
              </p>
              <div className="mt-2 flex flex-col gap-2 sm:flex-row sm:flex-wrap sm:items-end">
                <label className="text-[10px] font-medium text-slate-600 sm:w-40">
                  Format
                  <select
                    value={targetFormat}
                    onChange={(e) => setTargetFormat(e.target.value as typeof targetFormat)}
                    className="mt-1 w-full rounded-md border border-slate-200 bg-white px-2 py-1.5 text-xs text-slate-700 focus:outline-none focus:ring-2 focus:ring-indigo-400"
                  >
                    <option value="mp3">MP3</option>
                    <option value="wav">WAV</option>
                    <option value="flac">FLAC</option>
                    <option value="ogg">OGG</option>
                    <option value="opus">Opus</option>
                    <option value="m4a">M4A</option>
                  </select>
                </label>
                <button
                  type="button"
                  onClick={() => void handleConvert()}
                  disabled={convertBusy || selectedCount === 0}
                  className="w-full rounded-lg bg-indigo-600 px-3 py-2 text-xs font-medium text-white hover:bg-indigo-700 disabled:opacity-40 disabled:cursor-not-allowed transition-colors sm:w-auto sm:whitespace-nowrap"
                >
                  {convertBusy
                    ? 'Startar konvertering…'
                    : `Konvertera ${selectedCount} fil${selectedCount === 1 ? '' : 'er'} till ${targetFormat.toUpperCase()}`}
                </button>
              </div>
            </div>

            <LibraryEffectsPanel
              libIds={selectedEntries.map((entry) => entry.id)}
              selectedCount={selectedCount}
              onError={onError}
              onJobStarted={onJobStarted}
            />

            {jobs.length > 0 && (
              <details className="mt-2">
                <summary className="cursor-pointer text-[11px] font-medium text-indigo-600 hover:text-indigo-800">
                  Biblioteksjobb ({jobs.length})
                </summary>
                <div className="mt-2 max-h-60 overflow-y-auto pr-1">
                  <LibraryJobStatus jobs={jobs} max={3} />
                </div>
              </details>
            )}
          </div>
        )}

        {entries.length > 0 && (
          <div className="mt-3">
            <div className="rounded-lg border border-slate-200 bg-slate-50 p-2.5">
              <div className="flex items-center justify-between gap-2">
                <h3 className="text-xs font-semibold text-slate-700">Filtrera bibliotek</h3>
                {hasFilters && (
                  <button
                    type="button"
                    onClick={() => {
                      setQuery('');
                      setSelectedFolders([]);
                      setSelectedFileTypes([]);
                      setPage(0);
                    }}
                    className="text-[10px] font-medium text-indigo-600 hover:text-indigo-800 hover:underline"
                  >
                    Rensa filter
                  </button>
                )}
              </div>
              <div className="relative mt-2">
                <svg
                  width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2"
                  className="absolute left-2.5 top-1/2 -translate-y-1/2 text-slate-400 pointer-events-none"
                >
                  <circle cx="11" cy="11" r="7" />
                  <line x1="16.5" y1="16.5" x2="21" y2="21" />
                </svg>
                <input
                  value={query}
                  onChange={(e) => {
                    setQuery(e.target.value);
                    setPage(0);
                  }}
                  placeholder="Sök på ljudnamn eller mappnamn (t.ex. Trummor)…"
                  className="w-full pl-7 pr-7 py-1.5 text-xs rounded-lg border border-slate-200 bg-white text-slate-700 placeholder-slate-400 focus:outline-none focus:ring-2 focus:ring-indigo-400 focus:border-transparent"
                />
                {query && (
                  <button
                    type="button"
                    onClick={() => {
                      setQuery('');
                      setPage(0);
                    }}
                    title="Rensa sökningen"
                    className="absolute right-2 top-1/2 -translate-y-1/2 px-0.5 text-slate-400 hover:text-slate-600 transition-colors"
                  >
                    <svg width="11" height="11" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.5">
                      <path d="M18 6L6 18M6 6l12 12" />
                    </svg>
                  </button>
                )}
              </div>
              <fieldset className="mt-2">
                <legend className="text-[10px] font-medium text-slate-500">Mappar</legend>
                <details className="mt-1">
                  <summary className="cursor-pointer text-[11px] font-medium text-indigo-600 hover:text-indigo-800">
                    Välj mappar ({folderOptions.length})
                    {selectedFolders.length > 0 ? ` · ${selectedFolders.length} valda` : ''}
                  </summary>
                  <div className="mt-1 flex max-h-40 flex-wrap gap-x-3 gap-y-1.5 overflow-y-auto pr-1">
                    {folderOptions.map((folder) => (
                      <label
                        key={`folder:${folder}`}
                        className="flex items-center gap-1 text-[11px] text-slate-600"
                      >
                        <input
                          type="checkbox"
                          checked={selectedFolders.includes(folder)}
                          onChange={() => {
                            setSelectedFolders((current) => toggleFilterValue(current, folder));
                            setPage(0);
                          }}
                          className="h-3.5 w-3.5 accent-indigo-600"
                        />
                        <span className="max-w-40 truncate">{folder || 'Utan mapp'}</span>
                      </label>
                    ))}
                  </div>
                </details>
              </fieldset>
              <fieldset className="mt-2">
                <legend className="text-[10px] font-medium text-slate-500">Filtyper</legend>
                <div className="mt-1 flex flex-wrap gap-x-3 gap-y-1.5">
                  {fileTypes.map((fileType) => (
                    <label
                      key={fileType}
                      className="flex items-center gap-1 text-[11px] text-slate-600"
                    >
                      <input
                        type="checkbox"
                        checked={selectedFileTypes.includes(fileType)}
                        onChange={() => {
                          setSelectedFileTypes((current) => toggleFilterValue(current, fileType));
                          setPage(0);
                        }}
                        className="h-3.5 w-3.5 accent-indigo-600"
                      />
                      <span>{fileType === 'unknown' ? 'Okänt' : fileType.toUpperCase()}</span>
                    </label>
                  ))}
                </div>
              </fieldset>
            </div>

            <div className="mt-2 flex flex-wrap items-center justify-between gap-2">
              <span className="text-[11px] text-slate-600">
                {selectedAudioIds === null ? 'Filtrerat urval' : 'Valt urval'} · {selectedCount} fil{selectedCount === 1 ? '' : 'er'}
              </span>
              <div className="flex flex-wrap gap-2">
                <button
                  type="button"
                  onClick={selectAllFiltered}
                  disabled={filtered.length === 0}
                  title="Välj alla ljud som matchar sökningen och filtren"
                  className="rounded border border-slate-200 px-2 py-1 text-[11px] font-medium text-indigo-600 hover:bg-indigo-50 disabled:opacity-40 disabled:cursor-not-allowed"
                >
                  Välj alla filtrerade ({filtered.length})
                </button>
                <button
                  type="button"
                  onClick={deselectAll}
                  disabled={selectedCount === 0}
                  className="rounded border border-slate-200 px-2 py-1 text-[11px] font-medium text-slate-600 hover:bg-slate-50 disabled:opacity-40 disabled:cursor-not-allowed"
                >
                  Avmarkera alla
                </button>
              </div>
            </div>
          </div>
        )}

        {entries.length === 0 ? (
          <p className="mt-4 px-3 py-6 text-center text-xs text-slate-400 italic border border-dashed border-slate-200 rounded-lg">
            Biblioteket är tomt — lägg till ljudfiler nedan.
          </p>
        ) : filtered.length === 0 ? (
          <p className="mt-3 px-3 py-6 text-center text-xs text-slate-400 italic border border-dashed border-slate-200 rounded-lg">
            Inga ljud matchar sökningen eller filtren.
          </p>
        ) : (
          <div className="mt-3">
          <ul className="max-h-[55vh] space-y-1 overflow-y-auto pr-1">
            {visibleEntries.map((e) => (
              <li
                key={e.id}
                className="flex items-center gap-2 px-2 py-1.5 rounded border border-slate-200 bg-white text-xs text-slate-600 group"
              >
                <input
                  type="checkbox"
                  checked={activeSelectedIds.has(e.id)}
                  onChange={() => toggleAudioSelected(e.id)}
                  aria-label={`Välj ${e.name}`}
                  className="h-3.5 w-3.5 shrink-0 accent-indigo-600"
                />
                <button
                  onClick={() => togglePlay(e)}
                  className="w-7 h-7 shrink-0 flex items-center justify-center rounded-full bg-indigo-50 text-indigo-600 hover:bg-indigo-100 transition-colors"
                  title={playingId === e.id ? 'Pausa' : 'Spela upp'}
                >
                  {playingId === e.id ? (
                    <svg width="12" height="12" viewBox="0 0 24 24" fill="currentColor">
                      <rect x="6" y="4" width="4" height="16" />
                      <rect x="14" y="4" width="4" height="16" />
                    </svg>
                  ) : (
                    <svg width="12" height="12" viewBox="0 0 24 24" fill="currentColor">
                      <polygon points="6 4 20 12 6 20" />
                    </svg>
                  )}
                </button>
                <span className="font-medium shrink-0 truncate max-w-40">{e.name}</span>
                {e.folder && (
                  <span
                    className="shrink-0 max-w-28 truncate px-1.5 py-0.5 rounded-full text-[10px] font-medium bg-slate-100 text-slate-500 border border-slate-200"
                    title={`Mapp: ${e.folder}`}
                  >
                    📁 {e.folder}
                  </span>
                )}
                <span className="tabular-nums flex-1 text-right text-slate-400">
                  {e.duration.toFixed(1)} s
                </span>
                {onAddToProject && (
                  <button
                    onClick={() => onAddToProject(e)}
                    disabled={busy}
                    className="opacity-0 group-hover:opacity-100 px-1.5 py-1 text-indigo-500 hover:text-indigo-700 disabled:opacity-40 transition-opacity"
                    title="Lägg till på tidslinjen (vid playhead)"
                  >
                    <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.5">
                      <path d="M12 5v14M5 12h14" />
                    </svg>
                  </button>
                )}
                <button
                  onClick={() => void handleDelete(e)}
                  disabled={busy}
                  className="opacity-0 group-hover:opacity-100 px-1.5 py-1 text-slate-400 hover:text-rose-600 disabled:opacity-40 transition-opacity"
                  title="Ta bort från biblioteket"
                >
                  ✕
                </button>
              </li>
            ))}
          </ul>
          <div className="mt-2 flex flex-wrap items-center justify-between gap-2 text-[11px] text-slate-500">
            <span>
              Visar {pageStart + 1}–{Math.min(pageStart + LIBRARY_PAGE_SIZE, filtered.length)} av {filtered.length}
            </span>
            {pageCount > 1 && (
              <div className="flex items-center gap-2">
                <button
                  type="button"
                  onClick={() => setPage(Math.max(0, currentPage - 1))}
                  disabled={currentPage === 0}
                  className="rounded border border-slate-200 px-2 py-1 hover:bg-slate-50 disabled:opacity-40"
                >
                  Föregående
                </button>
                <span>Sida {currentPage + 1} / {pageCount}</span>
                <button
                  type="button"
                  onClick={() => setPage(Math.min(pageCount - 1, currentPage + 1))}
                  disabled={currentPage >= pageCount - 1}
                  className="rounded border border-slate-200 px-2 py-1 hover:bg-slate-50 disabled:opacity-40"
                >
                  Nästa
                </button>
              </div>
            )}
          </div>
          </div>
        )}

        </div>
        <div className="flex shrink-0 flex-wrap items-center justify-between gap-2 border-t border-slate-200 bg-white py-3">
          <div className="flex items-center gap-2">
            <button
              onClick={() => fileInputRef.current?.click()}
              disabled={busy}
              className="flex items-center gap-2 px-3 py-2 rounded-lg text-xs font-medium bg-indigo-600 text-white hover:bg-indigo-700 disabled:opacity-40 disabled:cursor-not-allowed transition-colors"
            >
              <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
                <path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4" />
                <polyline points="17 8 12 3 7 8" />
                <line x1="12" y1="3" x2="12" y2="15" />
              </svg>
              Lägg till ljudfiler
            </button>
            <button
              onClick={() => folderInputRef.current?.click()}
              disabled={busy}
              className="flex items-center gap-2 px-3 py-2 rounded-lg text-xs font-medium bg-white text-indigo-700 border border-indigo-300 hover:bg-indigo-50 disabled:opacity-40 disabled:cursor-not-allowed transition-colors"
              title="Lägg till en hel mapp — undermapparnas struktur bevaras"
            >
              <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
                <path d="M22 19a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h5l2 3h9a2 2 0 0 1 2 2z" />
              </svg>
              Lägg till mapp
            </button>
          </div>
          <input
            ref={fileInputRef}
            type="file"
            accept="audio/*"
            multiple
            className="hidden"
            onChange={(e) => { void handleImport(e.target.files); e.target.value = ''; }}
          />
          <input
            ref={(el) => {
              folderInputRef.current = el;
              // webkitdirectory är ej i Reacts typdefinitioner — sätts via DOM
              el?.setAttribute('webkitdirectory', '');
              el?.setAttribute('directory', '');
            }}
            type="file"
            multiple
            className="hidden"
            onChange={(e) => { void handleImport(e.target.files); e.target.value = ''; }}
          />
          <button
            onClick={onClose}
            className="px-3 py-2 rounded-lg text-xs font-medium bg-slate-100 text-slate-700 hover:bg-slate-200 transition-colors"
          >
            Stäng
          </button>
        </div>
      </div>
    </div>
  );
}