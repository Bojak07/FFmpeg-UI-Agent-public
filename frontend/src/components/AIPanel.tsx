import { useEffect, useMemo, useRef, useState } from 'react';
import type { KeyboardEvent } from 'react';
import type { ChatEntry, BrainstormMessage, LibraryJob, LlmConfig, Marker } from '../types';
import { LibraryJobStatus } from './LibraryJobStatus';
import { formatTime, splitTimeline, truncateQuotedNames } from '../historyView';
import type { ChatMode } from '../historyView';

/** Panelens flikar: Chatt (enbart konversation) / Ändringar (ändringslogg). */
type PanelTab = 'chatt' | 'changes';

const BRAINSTORM_CHIPS = [
  'Vad kan jag göra med det här spåret?',
  'Förslag på en bättre mix',
  'Hur kan AI:n hjälpa mig med tal?',
  'Vad kan jag göra manuellt?',
];

const USER_BUBBLE =
  'max-w-[85%] px-3 py-2 rounded-2xl rounded-br-sm bg-indigo-600 text-white text-xs leading-relaxed whitespace-pre-wrap';
const AI_BUBBLE =
  'max-w-[85%] px-3 py-2 rounded-2xl rounded-bl-sm bg-white border border-slate-200 text-slate-600 text-xs leading-relaxed whitespace-pre-wrap';

interface AIPanelProps {
  onSubmitPrompt: (prompt: string) => void;
  onSubmitBrainstorm: (prompt: string) => void;
  trackName: string;
  history: ChatEntry[];
  brainstorm: BrainstormMessage[];
  /** Undo_index från API:t (ProjectState.undo_index; −1 = inget tillämpat) —
   *  null är bara ett defensivt fallback om fältet saknas, då visas inga
   *  "Nu"/"Ångrad"-markeringar i Ändringar-fliken. */
  undoIndex: number | null;
  disabled: boolean;
  /** Gällande LLM-konfig (null = backendn otillgänglig/ej laddad) — visas i headerknappen */
  llmConfig: LlmConfig | null;
  onOpenLlmSettings: () => void;
  markers: Marker[];
  activeIds: string[];
  onToggleActive: (id: string) => void;
  onRemoveMarker: (id: string) => void;
  onJumpMarker: (t: number) => void;
  libraryJobs: LibraryJob[];
}

/** AI-panelen med två flikar: Chatt (en gemensam konversationstråd — behörighets-
 *  växlaren Brainstorming/Redigera styr AI:ns behörighet för nästa meddelande,
 *  precis som man i Zed växlars agenters behörigheter; manuella steg utan prompt
 *  ingår inte) och Ändringar (kronologisk ändringslogg över alla history-steg
 *  med läget ur undo_index). */
export function AIPanel({
  onSubmitPrompt,
  onSubmitBrainstorm,
  trackName,
  history,
  brainstorm,
  undoIndex,
  disabled,
  llmConfig,
  onOpenLlmSettings,
  markers,
  activeIds,
  onToggleActive,
  onRemoveMarker,
  onJumpMarker,
  libraryJobs,
}: AIPanelProps) {
  const [tab, setTab] = useState<PanelTab>('chatt');
  const [mode, setMode] = useState<ChatMode>('edit');
  // Förslagschipen är dolda som default — "Visa förslag" visar dem vid behov
  const [chipsVisible, setChipsVisible] = useState(false);
  // Tal-till-text är ett valfritt tillägg: null = okänt (visa knappen),
  // false = backendn saknar konfiguration (dölj knappen).
  const [sttConfigured, setSttConfigured] = useState<boolean | null>(null);
  const [prompt, setPrompt] = useState('');
  const [pending, setPending] = useState<string | null>(null);
  const chatRef = useRef<HTMLDivElement>(null);
  const changesRef = useRef<HTMLDivElement>(null);

  // Sammanslagen tidslinje (history + brainstorm, sorterad på tid) splittrad på
  // flikarna: Chatt = enbart konversation, Ändringar = alla history-steg.
  const { chat, changes } = useMemo(
    () => splitTimeline(history, brainstorm, undoIndex),
    [history, brainstorm, undoIndex],
  );

  // Pending-bubblan visas bara medan förfrågan pågår (disabled). Chatten är
  // projektgemensam, så den hänger kvar även om man växlar spår mitt i.
  const pendingText = pending !== null && disabled ? pending : null;

  // Auto-scrolla till senaste meddelandet / senaste ändringen
  useEffect(() => {
    if (chatRef.current) chatRef.current.scrollTop = chatRef.current.scrollHeight;
  }, [chat, pendingText, disabled]);
  useEffect(() => {
    if (changesRef.current) changesRef.current.scrollTop = changesRef.current.scrollHeight;
  }, [tab, changes]);

  const submit = (text: string) => {
    const trimmed = text.trim();
    if (!trimmed || disabled) return;
    setPending(trimmed);
    setPrompt('');
    if (mode === 'brainstorm') onSubmitBrainstorm(trimmed);
    else onSubmitPrompt(trimmed);
  };

  // Idé-knapp: växla behörigheten till Redigera och skicka idéns prompt som
  // edit-instruktion — AI:n utför det den föreslog i brainstorm-svar.
  const runIdea = (text: string) => {
    if (disabled) return;
    setMode('edit');
    setPending(text);
    onSubmitPrompt(text);
  };

  const handleKeyDown = (e: KeyboardEvent<HTMLTextAreaElement>) => {
    if (e.key === 'Enter' && !e.shiftKey) {
      e.preventDefault();
      submit(prompt);
    }
  };

  // ── Tal-till-text (mikrofon) ──────────────────────────────────────────────
  // Spelar in via MediaRecorder, skickar blobben till /api/transcribe (backendn
  // konverterar till 16 kHz WAV och frågar Whisper på CPU) och fogar in texten
  // i promptfältet. En mikrofonknapp bredvid sänd-knappen i composer-raden.
  const [recording, setRecording] = useState(false);
  const [transcribing, setTranscribing] = useState(false);
  const [sttError, setSttError] = useState<string | null>(null);
  const recorderRef = useRef<MediaRecorder | null>(null);
  const chunksRef = useRef<Blob[]>([]);
  const streamRef = useRef<MediaStream | null>(null);

  const stopMicStream = () => {
    streamRef.current?.getTracks().forEach((t) => t.stop());
    streamRef.current = null;
  };

  // Fråga backendn vilka ML-tillägg som är konfigurerade (ingen nätverksprobe).
  useEffect(() => {
    let alive = true;
    fetch('/api/services')
      .then((r) => (r.ok ? r.json() : null))
      .then((d) => {
        if (alive && d) setSttConfigured(Boolean(d.audio_stt));
      })
      .catch(() => undefined);
    return () => {
      alive = false;
    };
  }, []);

  // Stoppa pågående inspelning + mikrofon-stream om panelen unmountas
  useEffect(
    () => () => {
      if (recorderRef.current?.state === 'recording') recorderRef.current.stop();
      streamRef.current?.getTracks().forEach((t) => t.stop());
    },
    [],
  );

  const startRecording = async () => {
    setSttError(null);
    let stream: MediaStream;
    try {
      stream = await navigator.mediaDevices.getUserMedia({ audio: true });
    } catch (err) {
      // Visa den verkliga orsaken (DOMException.name) så att nekad behörighet,
      // saknad mikrofonenhet och upptagen enhet kan skiljas åt.
      const name = err instanceof Error ? err.name : '';
      if (name === 'NotAllowedError' || name === 'SecurityError') {
        setSttError(
          'Mikrofonen nekad. I webbläsaren: klicka på lås-/inställningsikonen ' +
            'i adressfältet → Webbplatsinställningar → Mikrofon: Tillåt. ' +
            'I Windows: Inställningar > Sekretess och säkerhet > Mikrofon — ' +
            'tillåt både åtkomst för appar och skrivbordsappar.',
        );
      } else if (name === 'NotFoundError' || name === 'OverconstrainedError') {
        setSttError(
          'Hittade ingen mikrofonenhet. Kontrollera Windows-ljudinställningarna ' +
            '(Inställningar > System > Ljud > Ingående enhet) och anslut ' +
            'en mikrofon om ingen finns.',
        );
      } else if (name === 'NotReadableError' || name === 'AbortError') {
        setSttError(
          'Mikrofonen är upptagen av ett annat program (Zoom, Teams, Discord m.fl.) ' +
            'eller svarar inte. Stäng andra program som använder mik och försök igen.',
        );
      } else {
        setSttError(
          `Kunde inte öppna mikrofonen${name ? ` (${name})` : ''} — kontrollera ` +
            'både webbläsarens och Windows behörigheter för mikrofon.',
        );
      }
      return;
    }
    streamRef.current = stream;
    const recorder = new MediaRecorder(stream);
    chunksRef.current = [];
    recorder.ondataavailable = (e) => {
      if (e.data.size > 0) chunksRef.current.push(e.data);
    };
    recorder.onstop = async () => {
      stopMicStream();
      setRecording(false);
      const blob = new Blob(chunksRef.current, { type: recorder.mimeType || 'audio/webm' });
      recorderRef.current = null;
      if (blob.size === 0) {
        setSttError('Inget ljud fångades — prova igen.');
        return;
      }
      setTranscribing(true);
      try {
        const form = new FormData();
        form.append('file', blob, 'inspelning.webm');
        const res = await fetch('/api/transcribe', { method: 'POST', body: form });
        if (!res.ok) {
          let msg = `Tal-till-text misslyckades (${res.status})`;
          try {
            const detail = (await res.json())?.detail;
            if (typeof detail === 'string' && detail.trim()) msg = detail;
          } catch {
            /* svaret var inte JSON — behåll statusmeddelandet */
          }
          setSttError(msg);
          return;
        }
        const text = ((await res.json())?.text ?? '') as string;
        const trimmed = text.trim();
        if (trimmed) setPrompt((prev) => (prev.trim() ? `${prev.trim()} ${trimmed}` : trimmed));
      } catch {
        setSttError('Kunde inte nå servern för tal-till-text.');
      } finally {
        setTranscribing(false);
      }
    };
    recorderRef.current = recorder;
    recorder.start();
    setRecording(true);
  };

  const toggleMic = () => {
    if (transcribing) return;
    if (recording) recorderRef.current?.stop();
    else void startRecording();
  };

  return (
    <aside className="flex flex-col h-full bg-white border-l border-slate-200 overflow-hidden">
      {/* Header: flik-växlare (Chatt/Ändringar) + spårbadge och behörighet i Chatt-fliken */}
      <div className="px-4 py-3 border-b border-slate-200 bg-slate-50">
        <div className="flex items-center gap-2 flex-wrap">
          <div className="flex gap-0.5 p-0.5 bg-slate-200/70 rounded-lg">
            {(
              [
                ['chatt', 'Chatt', null],
                ['changes', 'Ändringar', changes.length],
              ] as [PanelTab, string, number | null][]
            ).map(([t, label, count]) => (
              <button
                key={t}
                type="button"
                onClick={() => setTab(t)}
                className={`px-2.5 py-1 rounded-md transition-colors flex items-center gap-1.5 ${
                  tab === t
                    ? 'bg-white text-indigo-700 shadow-sm text-[11px] font-semibold'
                    : 'text-[11px] font-medium text-slate-500 hover:text-slate-700'
                }`}
              >
                {label}
                {count !== null && (
                  <span className="px-1.5 py-px rounded-full text-[10px] font-bold bg-indigo-100 text-indigo-700">
                    {count}
                  </span>
                )}
              </button>
            ))}
          </div>
          {tab === 'chatt' && mode === 'edit' && trackName && (
            <span
              className="px-1.5 py-0.5 rounded-full text-[10px] font-bold bg-indigo-100 text-indigo-700"
              title="Aktivt spår — AI:n redigerar detta som standard när en instruktion inte anger ett specifikt spår"
            >
              {trackName}
            </span>
          )}
          {/* Modell-/leverantörsknapp — visar aktiv modell, öppnar inställningarna */}
          <button
            type="button"
            onClick={onOpenLlmSettings}
            title={
              llmConfig?.configured
                ? `AI-modell: ${llmConfig.model} — klicka för leverantörsinställningar`
                : 'AI är inte konfigurerad — klicka för att ansluta en API-leverantör eller selfhosted modell'
            }
            className={`ml-auto flex items-center gap-1 max-w-36 px-2 py-1 rounded-md text-[10px] font-semibold transition-colors ${
              llmConfig === null
                ? 'bg-slate-100 text-slate-400'
                : llmConfig.configured
                  ? 'bg-white border border-slate-200 text-slate-600 hover:bg-slate-100'
                  : 'bg-amber-100 text-amber-700 border border-amber-300 hover:bg-amber-200'
            }`}
          >
            <svg width="11" height="11" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" className="shrink-0">
              <rect x="4" y="4" width="16" height="16" rx="2" />
              <rect x="9" y="9" width="6" height="6" />
              <path d="M9 1v3M15 1v3M9 20v3M15 20v3M1 9h3M1 15h3M20 9h3M20 15h3" />
            </svg>
            <span className="truncate">
              {llmConfig?.configured ? llmConfig.model : llmConfig === null ? 'AI' : 'AI ej konfigurerad'}
            </span>
          </button>
        </div>
        {tab === 'chatt' && (
          <>
            <div className="flex gap-0.5 mt-2 p-0.5 bg-slate-200/70 rounded-lg w-fit">
              {(
                [
                  ['brainstorm', 'Brainstorming'],
                  ['edit', 'Redigera'],
                ] as [ChatMode, string][]
              ).map(([m, label]) => (
                <button
                  key={m}
                  type="button"
                  onClick={() => setMode(m)}
                  className={`px-2.5 py-1 rounded-md transition-colors ${
                    mode === m
                      ? 'bg-white text-indigo-700 shadow-sm text-[11px] font-semibold'
                      : 'text-[11px] font-medium text-slate-500 hover:text-slate-700'
                  }`}
                >
                  {label}
                </button>
              ))}
            </div>
            <p className="text-xs text-slate-400 mt-1.5">
              {mode === 'brainstorm'
                ? 'Behörighet: läsning — AI:n diskuterar och föreslår idéer, men ändrar inget.'
                : `Behörighet: redigering — AI:n får ändra ljud. Chatten gäller hela projektet;${
                    trackName ? ` ${trackName} är standardmål` : ' ange spår i instruktionen'
                  }.`}
            </p>
          </>
        )}
      </div>

      {/* Chatt — en gemensam tråd, oavsett vilket läge meddelandena skickades i.
          Manuella steg (utan prompt) ingår inte — de finns i Ändringar-fliken. */}
      {tab === 'chatt' && (
        <div ref={chatRef} className="flex-1 overflow-y-auto px-4 py-3 space-y-3">
          {chat.length === 0 && pendingText === null && (
            <div className="text-center text-xs text-slate-400 italic leading-relaxed py-8 px-4">
              Ingen konversation än. Fråga AI:n om idéer eller be den göra något —
              växla ovan för att välja om den får redigera ljudet.
            </div>
          )}
          {chat.map((item, i) => (
            <div key={i} className="space-y-1.5">
              <div className="flex justify-end items-end gap-1">
                <span className="text-[9px] font-medium text-slate-400 pr-1 select-none">
                  {item.mode === 'brainstorm' ? 'Brainstorming' : 'Redigera'}
                </span>
                <div className={USER_BUBBLE}>{item.prompt}</div>
              </div>
              <div className="flex justify-start">
                {/* AI-edit-turnens summary får trunkerade klippnamn — brainstorm-
                    svar lämnas orörda (trunkering är ren visning) */}
                <div className={AI_BUBBLE}>
                  {item.mode === 'edit' ? truncateQuotedNames(item.reply) : item.reply}
                </div>
              </div>
              {item.ideas !== undefined && item.ideas.length > 0 && (
                <div className="flex flex-wrap gap-1.5">
                  {item.ideas.map((idea, j) => (
                    <button
                      key={j}
                      type="button"
                      disabled={disabled}
                      onClick={() => runIdea(idea.prompt)}
                      title={`Utför i Redigera-läget: ${idea.prompt}`}
                      className="px-2.5 py-1 rounded-lg text-[11px] font-medium bg-white border border-indigo-300 text-indigo-700 hover:bg-indigo-50 disabled:opacity-40 disabled:cursor-not-allowed transition-colors"
                    >
                      {idea.label}
                    </button>
                  ))}
                </div>
              )}
            </div>
          ))}
          {pendingText !== null && (
            <div className="space-y-1.5">
              <div className="flex justify-end">
                <div className={USER_BUBBLE}>{pendingText}</div>
              </div>
              <div className="flex justify-start">
                <div className="px-3 py-2.5 rounded-2xl rounded-bl-sm bg-white border border-slate-200 flex items-center gap-1">
                  <span className="w-1.5 h-1.5 rounded-full bg-slate-300 animate-bounce [animation-delay:0ms]" />
                  <span className="w-1.5 h-1.5 rounded-full bg-slate-300 animate-bounce [animation-delay:150ms]" />
                  <span className="w-1.5 h-1.5 rounded-full bg-slate-300 animate-bounce [animation-delay:300ms]" />
                </div>
              </div>
            </div>
          )}
        </div>
      )}

      {/* Ändringar — kronologisk ändringslogg över alla history-steg (manuella
          och AI-turns). Läget kommer från index mot undo_index: det aktuella
          steget markeras med "Nu", ångrade/gör om-steg dämpas med "Ångrad". */}
      {tab === 'changes' && (
        <div ref={changesRef} className="flex-1 overflow-y-auto px-4 py-3">
          {changes.length === 0 && (
            <div className="text-center text-xs text-slate-400 italic leading-relaxed py-8 px-4">
              Inga ändringar ännu.
            </div>
          )}
          <ul className="space-y-2">
            {changes.map((c) => {
              const time = formatTime(c.ts);
              return (
                <li key={c.step} className="flex items-start gap-2">
                  <span className="w-9 shrink-0 text-right text-[10px] text-slate-400 tabular-nums pt-px">
                    {time ?? ''}
                  </span>
                  <span
                    className={`min-w-0 flex-1 text-xs leading-relaxed break-words ${
                      c.state === 'undone'
                        ? 'text-slate-400'
                        : c.state === 'current'
                          ? 'text-slate-700 font-medium'
                          : 'text-slate-600'
                    }`}
                  >
                    {truncateQuotedNames(c.text)}
                  </span>
                  {c.state === 'current' && (
                    <span className="shrink-0 flex items-center gap-1 px-1.5 py-0.5 rounded-full text-[10px] font-semibold bg-indigo-100 text-indigo-700">
                      <span className="w-1.5 h-1.5 rounded-full bg-indigo-500" />
                      Nu
                    </span>
                  )}
                  {c.state === 'undone' && (
                    <span className="shrink-0 px-1.5 py-0.5 rounded-full text-[10px] font-medium text-slate-400 bg-slate-100 border border-slate-200">
                      Ångrad
                    </span>
                  )}
                </li>
              );
            })}
          </ul>
        </div>
      )}

      {tab === 'chatt' && libraryJobs.length > 0 && (
        <div className="border-t border-slate-200 px-3 py-2 max-h-40 overflow-y-auto">
          <LibraryJobStatus jobs={libraryJobs} max={3} />
        </div>
      )}

      {/* Inputfält nertill (endast Chatt): förslag (Brainstorming, döljbar) +
          markeringar (Redigera) + textarea */}
      {tab === 'chatt' && (
        <div className="border-t border-slate-200 px-3 py-2.5 space-y-2">
          {mode === 'brainstorm' && (
            <div className="flex flex-wrap items-center gap-1.5">
              {chipsVisible &&
                BRAINSTORM_CHIPS.map((chip) => (
                  <button
                    key={chip}
                    onClick={() => submit(chip)}
                    disabled={disabled}
                    className="px-2.5 py-1 rounded-full text-[11px] font-medium bg-indigo-50 text-indigo-700 border border-indigo-200 hover:bg-indigo-100 disabled:opacity-40 disabled:cursor-not-allowed transition-colors"
                  >
                    {chip}
                  </button>
                ))}
              <button
                type="button"
                onClick={() => setChipsVisible((v) => !v)}
                title={chipsVisible ? 'Dölj förslagsknapparna' : 'Visa förslagsknapparna'}
                className="px-2 py-0.5 rounded-full text-[10px] font-medium text-slate-400 hover:text-slate-600 hover:bg-slate-100 transition-colors"
              >
                {chipsVisible ? 'Dölj förslag' : 'Visa förslag'}
              </button>
            </div>
          )}
          {mode === 'edit' && markers.length > 0 && (
            <div className="space-y-1">
              {markers.map((m, i) => {
                const active = activeIds.includes(m.id);
                return (
                  <div
                    key={m.id}
                    className={`flex items-stretch text-xs border rounded transition-colors ${
                      active ? 'bg-emerald-100 border-emerald-300' : 'bg-slate-50 border-slate-200'
                    }`}
                  >
                    <button
                      type="button"
                      onClick={() => onToggleActive(m.id)}
                      title="Klicka för att (av-)markera — aktiva markeringar gäller som standard"
                      className={`flex flex-1 min-w-0 items-center gap-1.5 px-2 py-1 text-left ${
                        active ? 'text-emerald-800 font-medium' : 'text-slate-600'
                      }`}
                    >
                      <svg width="11" height="11" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" className="shrink-0">
                        {active
                          ? <polyline points="20 6 9 17 4 12" />
                          : <circle cx="12" cy="12" r="9" />}
                      </svg>
                      <span className="min-w-0 leading-4">
                        Markering {i + 1}: {m.start.toFixed(2)}s – {m.end.toFixed(2)}s ({(m.end - m.start).toFixed(1)} s)
                        {active && ' (aktiv)'}
                      </span>
                    </button>
                    <button
                      type="button"
                      onClick={() => onJumpMarker(m.start)}
                      title="Hoppa till markeringens början"
                      className="px-1.5 text-slate-400 hover:text-indigo-600 transition-colors"
                    >
                      <svg width="11" height="11" viewBox="0 0 24 24" fill="currentColor" className="shrink-0">
                        <polygon points="6 4 20 12 6 20" />
                      </svg>
                    </button>
                    <button
                      type="button"
                      onClick={() => onRemoveMarker(m.id)}
                      title="Ta bort markeringen"
                      className="px-1.5 text-slate-400 hover:text-rose-600 transition-colors"
                    >
                      <svg width="11" height="11" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.5" className="shrink-0">
                        <path d="M18 6L6 18M6 6l12 12" />
                      </svg>
                    </button>
                  </div>
                );
              })}
            </div>
          )}
          <div className="flex items-end gap-2">
            <textarea
              value={prompt}
              onChange={(e) => setPrompt(e.target.value)}
              onKeyDown={handleKeyDown}
              placeholder={
                mode === 'brainstorm'
                  ? 'Fråga om idéer och förslag… (Enter skickar)'
                  : markers.length > 0
                    ? 'Aktiva markeringar gäller som standard — skriv din instruktion (Enter skickar)…'
                    : "T.ex. 'Ta bort tystnaden i början och lägg till fade in'… (Enter skickar)"
              }
              rows={2}
              disabled={disabled}
              className="flex-1 min-w-0 px-3 py-2 text-sm rounded-xl border border-slate-200 bg-slate-50 text-slate-700 placeholder-slate-400 focus:outline-none focus:ring-2 focus:ring-indigo-400 focus:border-transparent resize-none disabled:opacity-40"
            />
            {sttConfigured !== false && (
            <button
              type="button"
              onClick={toggleMic}
              disabled={transcribing || (disabled && !recording)}
              title={recording ? 'Stoppa inspelning' : 'Prata — skriv via röst'}
              className={`shrink-0 w-9 h-9 flex items-center justify-center rounded-xl transition-colors ${
                recording
                  ? 'bg-rose-600 text-white hover:bg-rose-700'
                  : 'bg-slate-100 text-slate-500 hover:bg-slate-200 hover:text-slate-700 disabled:opacity-40 disabled:cursor-not-allowed'
              }`}
            >
              {recording ? (
                <svg width="12" height="12" viewBox="0 0 24 24" fill="currentColor" className="shrink-0">
                  <rect x="5" y="5" width="14" height="14" rx="2" />
                </svg>
              ) : transcribing ? (
                <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" className="shrink-0 animate-spin">
                  <path d="M21 12a9 9 0 1 1-6.219-8.56" strokeLinecap="round" />
                </svg>
              ) : (
                <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" className="shrink-0">
                  <rect x="9" y="2" width="6" height="12" rx="3" />
                  <path d="M5 10a7 7 0 0 0 14 0M12 17v4M8 21h8" strokeLinecap="round" />
                </svg>
              )}
            </button>
            )}
            <button
              type="button"
              onClick={() => submit(prompt)}
              disabled={!prompt.trim() || disabled}
              title="Skicka till AI (Enter)"
              className="shrink-0 w-9 h-9 flex items-center justify-center rounded-xl bg-indigo-600 text-white hover:bg-indigo-700 disabled:opacity-40 disabled:cursor-not-allowed transition-colors"
            >
              <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" className="translate-x-px">
                <path d="M22 2L11 13M22 2l-7 20-4-9-9-4 20-7z" strokeLinejoin="round" />
              </svg>
            </button>
          </div>
          {sttError && (
            <p className="px-1 text-[11px] leading-snug text-rose-600">{sttError}</p>
          )}
        </div>
      )}
    </aside>
  );
}