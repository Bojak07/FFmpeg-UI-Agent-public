import type { LibraryJob } from '../types';

interface LibraryJobStatusProps {
  jobs: LibraryJob[];
  max?: number;
}

const STATUS_TEXT: Record<LibraryJob['status'], string> = {
  pending: 'Väntar',
  running: 'Bearbetar',
  completed: 'Klar',
  failed: 'Misslyckades',
};

const EFFECT_LABELS: Record<string, string> = {
  volume: 'Volym',
  normalize: 'Normalisera',
  speed: 'Hastighet',
  voice_enhance: 'Förbättra tal',
  remove_silence: 'Ta bort tystnad',
  pitch: 'Tonhöjd',
  reverse: 'Baklänges',
  echo: 'Eko',
  distortion: 'Bitcrusher',
  stereo_width: 'Stereobredd',
  denoise: 'Brusreducering',
  deesser: 'De-esser',
  declick: 'Avklickning',
};

function outputFormat(output: string): string {
  const extension = output.split('.').pop();
  return extension && extension !== output ? extension.toUpperCase() : '';
}

function effectDescription(job: LibraryJob): string {
  return (job.operations ?? []).map((operation) => {
    if (operation.action === 'fade') return operation.fade_type === 'out' ? 'Fade out' : 'Fade in';
    if (operation.action === 'modulation') return `Modulation (${operation.modulation_type ?? 'chorus'})`;
    if (operation.action === 'channel') return `Kanaler (${operation.channel_mode ?? 'stereo'})`;
    return EFFECT_LABELS[operation.action] ?? operation.action;
  }).join(' → ');
}

/** Kompakt status för biblioteksjobb — används både i biblioteksdialogen och AI-panelen. */
export function LibraryJobStatus({ jobs, max = 3 }: LibraryJobStatusProps) {
  const active = jobs.filter((job) => job.status === 'pending' || job.status === 'running');
  const finished = jobs.filter((job) => job.status !== 'pending' && job.status !== 'running');
  const visible = [...active, ...finished].slice(0, max);
  if (visible.length === 0) return null;

  return (
    <div className="space-y-2" aria-live="polite">
      {visible.map((job) => {
        const processed = job.completed + job.failed;
        const remaining = Math.max(job.total - processed, 0);
        const progress = job.total > 0 ? Math.round((processed / job.total) * 100) : 0;
        const files = job.files ?? [];
        const completedFiles = files.filter((file) => file.status === 'completed');
        const hasOriginalFormats = job.format === 'original';
        const format = hasOriginalFormats ? '' : job.format?.toUpperCase() ?? '';
        const isEffect = job.kind === 'effect';
        return (
          <div key={job.id} className="rounded-lg border border-slate-200 bg-slate-50 px-2.5 py-2 text-[11px] text-slate-600">
            <div className="flex items-center justify-between gap-2">
              <span className="font-medium text-slate-700">
                {STATUS_TEXT[job.status]} · {processed}/{job.total} bearbetade
                {job.failed > 0 ? ` · ${job.failed} misslyckade` : ''}
              </span>
              {job.download_url && (
                <a
                  href={job.download_url}
                  download
                  className="shrink-0 font-semibold text-indigo-600 hover:text-indigo-800 hover:underline"
                >
                  Hämta ZIP{hasOriginalFormats ? ' (originalformat)' : format ? ` (${format})` : ''}
                </a>
              )}
            </div>
            {isEffect && (
              <div className="mt-1 text-[10px] text-slate-500">
                Effekt: <span className="font-semibold text-slate-700">{effectDescription(job) || 'okänd'}</span>
              </div>
            )}
            {format && (
              <div className="mt-1 text-[10px] text-slate-500">
                Målformat: <span className="font-semibold text-slate-700">{hasOriginalFormats ? 'Originalformat per fil' : format}</span>
              </div>
            )}
            {(job.status === 'pending' || job.status === 'running') && (
              <div className="mt-1.5 h-1 overflow-hidden rounded-full bg-slate-200">
                <div className="h-full rounded-full bg-indigo-500 transition-[width]" style={{ width: `${progress}%` }} />
              </div>
            )}
            {files.length > 0 && (
              <details className="mt-2">
                <summary className="cursor-pointer text-[10px] font-medium text-indigo-600 hover:text-indigo-800">
                  Filresultat · {completedFiles.length} i ZIP{format ? ` (${format})` : ''} · {remaining} kvar att bearbeta · {job.failed} misslyckade
                </summary>
                <div className="mt-1.5 max-h-48 space-y-1 overflow-y-auto pr-1">
                  {files.map((file) => {
                    const fileFormat = outputFormat(file.output) || format;
                    return (
                    <div key={file.output} className="rounded border border-slate-200 bg-white px-2 py-1.5">
                      <div className="flex items-start justify-between gap-2">
                        <span className="min-w-0 break-all font-medium text-slate-700" title={file.output}>
                          {file.output}
                        </span>
                        <span
                          className={`shrink-0 ${
                            file.status === 'completed'
                              ? 'text-emerald-600'
                              : file.status === 'failed'
                                ? 'text-rose-600'
                                : 'text-slate-400'
                          }`}
                        >
                          {file.status === 'completed'
                            ? `I ZIP${fileFormat ? ` · ${fileFormat}` : ''}`
                            : STATUS_TEXT[file.status]}
                        </span>
                      </div>
                      <div className="mt-0.5 break-all text-[10px] text-slate-400" title={file.source}>
                        Källa: {file.source}
                      </div>
                      {file.error && (
                        <p className="mt-1 break-words leading-snug text-rose-600">{file.error}</p>
                      )}
                    </div>
                    );
                  })}
                </div>
              </details>
            )}
            {job.error && <p className="mt-1 leading-snug text-rose-600">{job.error}</p>}
          </div>
        );
      })}
    </div>
  );
}
