import { useRef, useState } from 'react';
import type { ProjectSummary } from '../types';

interface TopBarProps {
  onImport: (file: File) => void;
  onOpenLibrary: () => void;
  onUndo: () => void;
  onRedo: () => void;
  onExport: (format: 'wav' | 'mp3' | 'flac' | 'ogg' | 'opus' | 'm4a') => void;
  canUndo: boolean;
  canRedo: boolean;
  hasProject: boolean;
  isBusy: boolean;
  projectName: string | null;
  currentProjectId: string | null;
  onRenameProject: (name: string) => void;
  onNewProject: () => void;
  onLoadProject: (id: string) => void;
  onDuplicateProject: (name: string) => void;
  onProjectDeleted: (id: string) => void;
  soloActive: boolean;
}

export function TopBar({
  onImport,
  onOpenLibrary,
  onUndo,
  onRedo,
  onExport,
  canUndo,
  canRedo,
  hasProject,
  isBusy,
  projectName,
  currentProjectId,
  onRenameProject,
  onNewProject,
  onLoadProject,
  onDuplicateProject,
  onProjectDeleted,
  soloActive,
}: TopBarProps) {
  const fileInputRef = useRef<HTMLInputElement>(null);
  const [exportOpen, setExportOpen] = useState(false);
  const [isDragOver, setIsDragOver] = useState(false);
  const [projectOpen, setProjectOpen] = useState(false);
  const [projects, setProjects] = useState<ProjectSummary[]>([]);

  const handleFile = (file: File | undefined) => {
    if (file) onImport(file);
  };

  const refreshProjects = async () => {
    try {
      const res = await fetch('/api/projects');
      if (res.ok) setProjects(await res.json());
    } catch {
      // backendn otillgänglig — listan förblir tom
    }
  };

  const toggleProjectMenu = () => {
    const next = !projectOpen;
    setProjectOpen(next);
    if (next) void refreshProjects();
  };

  const handleDelete = async (p: ProjectSummary) => {
    if (!window.confirm(`Radera projektet "${p.name}"? Ljudfilerna tas bort permanent.`)) return;
    try {
      const res = await fetch(`/api/projects/${p.id}`, { method: 'DELETE' });
      if (!res.ok) throw new Error();
      onProjectDeleted(p.id);
      void refreshProjects();
    } catch {
      window.alert('Kunde inte radera projektet.');
    }
  };

  const handleDuplicate = () => {
    const name = window.prompt('Namn på kopian:', `${projectName ?? 'Projekt'} (kopia)`);
    if (name && name.trim()) onDuplicateProject(name.trim());
  };

  const commitRename = (value: string) => {
    const trimmed = value.trim();
    if (trimmed && trimmed !== projectName) onRenameProject(trimmed);
  };

  return (
    <header className="relative z-50 flex items-center gap-2 px-4 py-3 bg-white border-b border-slate-200 shadow-sm flex-wrap">
      {/* Upload button / dropzone */}
      <div
        onDragOver={(e) => { e.preventDefault(); setIsDragOver(true); }}
        onDragLeave={() => setIsDragOver(false)}
        onDrop={(e) => {
          e.preventDefault();
          setIsDragOver(false);
          handleFile(e.dataTransfer.files[0]);
        }}
        onClick={() => fileInputRef.current?.click()}
        className={`flex items-center gap-2 px-4 py-2 rounded-lg border-2 border-dashed cursor-pointer transition-colors text-sm font-medium ${
          isDragOver
            ? 'border-indigo-500 bg-indigo-50 text-indigo-700'
            : 'border-slate-300 bg-slate-50 text-slate-600 hover:border-indigo-400 hover:text-indigo-600'
        }`}
        title={hasProject ? 'Importerar till det aktiva spåret' : 'Skapar ett nytt projekt'}
      >
        <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
          <path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4" />
          <polyline points="17 8 12 3 7 8" />
          <line x1="12" y1="3" x2="12" y2="15" />
        </svg>
        Ladda upp ljud
        <input
          ref={fileInputRef}
          type="file"
          accept="audio/*"
          className="hidden"
          onChange={(e) => { handleFile(e.target.files?.[0]); e.target.value = ''; }}
        />
      </div>

      {/* Ljudbibliotek */}
      <button
        onClick={onOpenLibrary}
        className="flex items-center gap-1.5 px-3 py-2 rounded-lg text-sm font-medium bg-slate-100 text-slate-700 hover:bg-slate-200 transition-colors"
        title="Det globala ljudbiblioteket — AI:n kan arrangera ljud från filerna här"
      >
        <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
          <path d="M9 18V5l12-2v13" />
          <circle cx="6" cy="18" r="3" />
          <circle cx="18" cy="16" r="3" />
        </svg>
        Ljudbibliotek
      </button>

      {/* Nytt projekt */}
      <button
        onClick={onNewProject}
        className="px-3 py-2 rounded-lg text-sm font-medium bg-slate-100 text-slate-700 hover:bg-slate-200 transition-colors"
        title="Börja ett tomt projekt (det gamla sparas i projektlistan)"
      >
        Nytt projekt
      </button>

      {/* Projektmeny */}
      <div className="relative">
        <button
          onClick={toggleProjectMenu}
          className="flex items-center gap-1.5 px-3 py-2 rounded-lg text-sm font-medium bg-slate-100 text-slate-700 hover:bg-slate-200 transition-colors"
          title="Sparade projekt — öppna, duplicera eller radera"
        >
          Projekt
          <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
            <polyline points="6 9 12 15 18 9" />
          </svg>
        </button>
        {projectOpen && (
          <>
            <div className="fixed inset-0 z-10" onClick={() => setProjectOpen(false)} />
            <div className="absolute left-0 top-full mt-1 z-20 bg-white border border-slate-200 rounded-lg shadow-lg py-1 w-72">
              <div className="px-3 py-1.5 text-[10px] font-semibold text-slate-400 uppercase tracking-wide">
                Sparade projekt
              </div>
              <div className="max-h-64 overflow-y-auto">
                {projects.length === 0 ? (
                  <p className="px-3 py-3 text-xs text-slate-400 italic">Inga sparade projekt ännu.</p>
                ) : (
                  projects.map((p) => (
                    <div
                      key={p.id}
                      className={`flex items-center gap-2 px-3 py-2 hover:bg-indigo-50 group ${
                        p.id === currentProjectId ? 'bg-indigo-50/60' : ''
                      }`}
                    >
                      <button
                        onClick={() => { onLoadProject(p.id); setProjectOpen(false); }}
                        className="flex-1 text-left min-w-0"
                        title="Öppna projektet"
                      >
                        <div className="text-sm text-slate-700 truncate group-hover:text-indigo-700">{p.name}</div>
                        <div className="text-[10px] text-slate-400">
                          {p.track_count} {p.track_count === 1 ? 'spår' : 'spår'} · {p.id}
                        </div>
                      </button>
                      <button
                        onClick={() => void handleDelete(p)}
                        className="opacity-0 group-hover:opacity-100 px-1.5 py-1 text-xs text-slate-400 hover:text-rose-600 transition-opacity"
                        title="Radera projektet"
                      >
                        ✕
                      </button>
                    </div>
                  ))
                )}
              </div>
              {hasProject && (
                <button
                  onClick={handleDuplicate}
                  className="w-full text-left px-3 py-2 text-sm text-indigo-700 hover:bg-indigo-50 border-t border-slate-100 transition-colors"
                >
                  Spara som kopia…
                </button>
              )}
            </div>
          </>
        )}
      </div>

      {/* Projekt-namn (omouldaterad; key = ny draft när projektet byter namn) */}
      {projectName && (
        <input
          key={projectName}
          defaultValue={projectName}
          onBlur={(e) => commitRename(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === 'Enter') (e.target as HTMLInputElement).blur();
            if (e.key === 'Escape') (e.target as HTMLInputElement).value = projectName;
          }}
          className="px-2 py-1.5 text-sm rounded border border-transparent hover:border-slate-200 focus:border-indigo-400 focus:outline-none bg-transparent text-slate-700 w-40"
          title="Projektets namn — tryck Enter för att spara"
        />
      )}

      {/* Undo */}
      <button
        onClick={onUndo}
        disabled={!canUndo || isBusy}
        className="flex items-center gap-1.5 px-3 py-2 rounded-lg text-sm font-medium bg-slate-100 text-slate-700 hover:bg-slate-200 disabled:opacity-40 disabled:cursor-not-allowed transition-colors ml-auto"
        title="Ångra (det aktiva spåret)"
      >
        <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
          <polyline points="9 14 4 9 9 4" />
          <path d="M20 20v-7a4 4 0 0 0-4-4H4" />
        </svg>
        Ångra
      </button>

      {/* Redo */}
      <button
        onClick={onRedo}
        disabled={!canRedo || isBusy}
        className="flex items-center gap-1.5 px-3 py-2 rounded-lg text-sm font-medium bg-slate-100 text-slate-700 hover:bg-slate-200 disabled:opacity-40 disabled:cursor-not-allowed transition-colors"
        title="Gör om (det aktiva spåret)"
      >
        <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
          <polyline points="15 14 20 9 15 4" />
          <path d="M4 20v-7a4 4 0 0 1 4-4h12" />
        </svg>
        Gör om
      </button>

      {/* Solo-varning: solo vinner vid export — bara soloade spår kommer med */}
      {soloActive && hasProject && (
        <span
          className="flex items-center gap-1.5 px-2.5 py-1.5 rounded-lg text-xs font-medium bg-amber-100 text-amber-700 border border-amber-300"
          title="Solo är aktivt — exporten (och uppspelningen) innehåller bara soloade spår. Stäng av solo (S) för att exportera hela mixen."
        >
          <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
            <path d="M10.29 3.86 1.82 18a2 2 0 0 0 1.71 3h16.94a2 2 0 0 0 1.71-3L13.71 3.86a2 2 0 0 0-3.42 0z" />
            <line x1="12" y1="9" x2="12" y2="13" />
            <line x1="12" y1="17" x2="12.01" y2="17" />
          </svg>
          Solo aktivt — bara soloade spår exporteras
        </span>
      )}

      {/* Export dropdown */}
      <div className="relative">
        <button
          onClick={() => setExportOpen((o) => !o)}
          disabled={!hasProject || isBusy}
          className="flex items-center gap-1.5 px-4 py-2 rounded-lg text-sm font-medium bg-indigo-600 text-white hover:bg-indigo-700 disabled:opacity-40 disabled:cursor-not-allowed transition-colors"
          title="Exporterar en mix av alla hörbara spår"
        >
          <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
            <path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4" />
            <polyline points="7 10 12 15 17 10" />
            <line x1="12" y1="15" x2="12" y2="3" />
          </svg>
          Exportera
          <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
            <polyline points="6 9 12 15 18 9" />
          </svg>
        </button>

        {exportOpen && (
          <>
            <div className="fixed inset-0 z-10" onClick={() => setExportOpen(false)} />
            <div className="absolute right-0 top-full mt-1 z-20 bg-white border border-slate-200 rounded-lg shadow-lg py-1 min-w-35">
              {(['wav', 'mp3', 'flac', 'ogg', 'opus', 'm4a'] as const).map((fmt) => (
                <button
                  key={fmt}
                  onClick={() => { onExport(fmt); setExportOpen(false); }}
                  className="w-full text-left px-4 py-2 text-sm text-slate-700 hover:bg-indigo-50 hover:text-indigo-700 transition-colors"
                >
                  {fmt.toUpperCase()}
                </button>
              ))}
            </div>
          </>
        )}
      </div>
    </header>
  );
}