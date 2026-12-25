import { useEffect, useState } from 'react';
import type { LlmConfig } from '../types';

interface LlmSettingsDialogProps {
  onClose: () => void;
  /** Anropas efter lyckad sparning så att App kan hämta den nya konfigen */
  onSaved: () => void;
}

/** Presets för OpenAI-kompatibla API:er — väljs en preset fylls Base URL i
 *  (och kan sedan redigeras fritt). "Annan" = egen URL (t.ex. vLLM, LocalAI, Jan). */
const PROVIDER_PRESETS: { id: string; label: string; base_url: string }[] = [
  { id: 'openai', label: 'OpenAI', base_url: 'https://api.openai.com/v1' },
  { id: 'anthropic', label: 'Anthropic (Claude)', base_url: 'https://api.anthropic.com/v1' },
  { id: 'gemini', label: 'Google Gemini', base_url: 'https://generativelanguage.googleapis.com/v1beta/openai' },
  { id: 'openrouter', label: 'OpenRouter', base_url: 'https://openrouter.ai/api/v1' },
  { id: 'groq', label: 'Groq', base_url: 'https://api.groq.com/openai/v1' },
  { id: 'ollama', label: 'Ollama (selfhosted)', base_url: 'http://localhost:11434/v1' },
  { id: 'lmstudio', label: 'LM Studio (selfhosted)', base_url: 'http://localhost:1234/v1' },
  { id: 'custom', label: 'Annan (egen URL)…', base_url: '' },
];

// Backendns fel-svar innehåller en "detail"-text som är mer användbar än en
// generisk statusrad (samma konvention som LibraryDialog).
async function detailOf(res: Response, fallback: string): Promise<string> {
  try {
    const data = await res.json();
    if (typeof data?.detail === 'string' && data.detail.trim()) return data.detail;
  } catch {
    // bodyn var inte JSON — falla tillbaka på fallback
  }
  return fallback;
}

const INPUT_CLASS =
  'w-full px-2.5 py-1.5 text-xs rounded-lg border border-slate-200 bg-slate-50 text-slate-700 placeholder-slate-400 focus:outline-none focus:ring-2 focus:ring-indigo-400 focus:border-transparent';

/** Modal för LLM-leverantörskonfig — valfri OpenAI-kompatibel API eller
 *  selfhosted modell (Ollama, LM Studio, vLLM …). Sparas i backendns DB och
 *  gäller direkt för AI-chatten; miljövariablerna (backend/.env) är fallback. */
export function LlmSettingsDialog({ onClose, onSaved }: LlmSettingsDialogProps) {
  const [config, setConfig] = useState<LlmConfig | null>(null);
  const [baseUrl, setBaseUrl] = useState('');
  const [model, setModel] = useState('');
  const [apiKey, setApiKey] = useState('');
  const [models, setModels] = useState<string[]>([]);
  const [modelsInfo, setModelsInfo] = useState<string | null>(null);
  const [modelsError, setModelsError] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loadFailed, setLoadFailed] = useState(false);
  const [busy, setBusy] = useState(false);
  const [modelsBusy, setModelsBusy] = useState(false);

  // Ladda gällande konfig en gång vid öppning
  useEffect(() => {
    void (async () => {
      try {
        const res = await fetch('/api/llm/config');
        if (!res.ok) {
          setLoadFailed(true);
          return;
        }
        const cfg: LlmConfig = await res.json();
        setConfig(cfg);
        setBaseUrl(cfg.base_url);
        setModel(cfg.model);
      } catch {
        // backendn otillgänglig — formuläret förblir tomt och vi signalerar det
        setLoadFailed(true);
      }
    })();
  }, []);

  // Aktuell preset baseras på URL:en — om URL:en redigeras fritt visas "Annan"
  const providerValue =
    PROVIDER_PRESETS.find((p) => p.base_url && p.base_url === baseUrl.trim())?.id ?? 'custom';

  // Varning om inskrivet modell-id inte finns i den hämtade listan — vanligt misstag
  // är att skriva in ett namn som inte är ett giltigt modell-id hos leverantören
  const modelNotInList =
    model.trim() !== '' && models.length > 0 && !models.includes(model.trim());

  const handleProviderChange = (id: string) => {
    const preset = PROVIDER_PRESETS.find((p) => p.id === id);
    if (preset && preset.base_url) setBaseUrl(preset.base_url);
  };

  /** PUT:ar formulärets värden till backend. Tom api_key = behåll nuvarande nyckel;
   *  tomt modellnamn rensar det sparade namnet (fallback till miljö/default). */
  const putConfig = () =>
    fetch('/api/llm/config', {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        base_url: baseUrl.trim(),
        api_key: apiKey.trim(),
        model: model.trim(),
      }),
    });

  /** Validerar och sparar formuläret. Modellnamn krävs här (chat-anrop behöver
   *  det) — "Hämta modeller" kräver det inte. Returnerar true vid framgång. */
  const save = async (): Promise<boolean> => {
    const url = baseUrl.trim();
    if (!url) {
      setError('Base URL krävs — t.ex. https://api.openai.com/v1.');
      return false;
    }
    if (!/^https?:\/\//i.test(url)) {
      setError('Base URL måste börja med http:// eller https://.');
      return false;
    }
    if (!model.trim()) {
      setError('Modellnamn krävs — hämta listan och välj ett id, eller skriv ett modell-id.');
      return false;
    }
    setError(null);
    setBusy(true);
    try {
      const res = await putConfig();
      if (!res.ok) throw new Error(await detailOf(res, `Kunde inte spara (${res.status})`));
      return true;
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Kunde inte spara inställningarna.');
      return false;
    } finally {
      setBusy(false);
    }
  };

  const handleSave = async () => {
    if (await save()) {
      onSaved();
      onClose();
    }
  };

  // "Hämta modeller" kräver INGET modellnamn — listningen behöver bara Base URL +
  // nyckel, och knappen finns just för att upptäcka giltiga modell-id:n —
  // annars blir det ett hönan-och-ägget-problem. Formvalideringen för Spara kräver fortfarande ett namn.
  const handleFetchModels = async () => {
    const url = baseUrl.trim();
    if (!url) {
      setError('Base URL krävs — t.ex. https://openrouter.ai/api/v1.');
      return;
    }
    if (!/^https?:\/\//i.test(url)) {
      setError('Base URL måste börja med http:// eller https://.');
      return;
    }
    setError(null);
    setModelsBusy(true);
    setModelsError(null);
    setModelsInfo(null);
    try {
      // Spara URL/nyckel först så anropet använder de visade värdena — det fungerar
      // dessutom som anslutningstest mot leverantören.
      const saveRes = await putConfig();
      if (!saveRes.ok) {
        throw new Error(await detailOf(saveRes, `Kunde inte spara (${saveRes.status})`));
      }
      const res = await fetch('/api/llm/models');
      if (!res.ok) throw new Error(await detailOf(res, `Kunde inte hämta modeller (${res.status})`));
      const data = await res.json();
      const list: string[] = Array.isArray(data?.models) ? data.models : [];
      setModels(list);
      setModelsInfo(
        list.length > 0
          ? `${list.length} modeller tillgängliga — välj i listan eller skriv ett eget namn.`
          : 'Leverantören listar inga modeller — skriv modellnamnet för hand.',
      );
    } catch (err) {
      setModelsError(err instanceof Error ? err.message : 'Kunde inte hämta modellistan.');
    } finally {
      setModelsBusy(false);
    }
  };

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/40 p-4"
      onClick={onClose}
    >
      <div
        className="w-full max-w-md rounded-lg bg-white shadow-xl border border-slate-200 p-4 max-h-[90vh] overflow-y-auto"
        onClick={(e) => e.stopPropagation()}
      >
        <h2 className="text-sm font-semibold text-slate-700">AI-modell & leverantör</h2>
        <p className="mt-1 text-xs text-slate-500 leading-relaxed">
          Använd valfri OpenAI-kompatibel API (OpenAI, Anthropic, Gemini, OpenRouter, Groq …)
          eller en selfhosted modell (Ollama, LM Studio, vLLM …). Inställningen sparas i backend
          och gäller direkt för AI-chatten. Miljövariablerna i <code>backend/.env</code> är
          fallback när inget sparats här.
        </p>

        {loadFailed && (
          <p className="mt-2 px-2.5 py-2 rounded-lg text-[11px] text-amber-700 bg-amber-50 border border-amber-200">
            Kunde inte läsa den sparade konfigurationen — fälten är tomma. Fyll i dem nedan
            och spara, så blir de kvar mellan öppningar.
          </p>
        )}

        <div className="mt-3 space-y-3">
          <div>
            <label className="block text-[11px] font-semibold text-slate-500 mb-1" htmlFor="llm-provider">
              Leverantör
            </label>
            <select
              id="llm-provider"
              value={providerValue}
              onChange={(e) => handleProviderChange(e.target.value)}
              className={INPUT_CLASS}
            >
              {PROVIDER_PRESETS.map((p) => (
                <option key={p.id} value={p.id}>
                  {p.label}
                </option>
              ))}
            </select>
          </div>

          <div>
            <label className="block text-[11px] font-semibold text-slate-500 mb-1" htmlFor="llm-base-url">
              Base URL
            </label>
            <input
              id="llm-base-url"
              value={baseUrl}
              onChange={(e) => setBaseUrl(e.target.value)}
              placeholder="https://api.openai.com/v1"
              className={INPUT_CLASS}
            />
            <p className="mt-1 text-[10px] text-slate-400">
              OpenAI-kompatibel endpoint — selfhostade servrar körs ofta på localhost.
            </p>
          </div>

          <div>
            <label className="block text-[11px] font-semibold text-slate-500 mb-1" htmlFor="llm-api-key">
              API-nyckel
            </label>
            <input
              id="llm-api-key"
              type="password"
              value={apiKey}
              onChange={(e) => setApiKey(e.target.value)}
              placeholder={
                config?.has_api_key
                  ? 'Sparad — lämna tomt för att behålla'
                  : 'API-nyckel (valfri för selfhosted, t.ex. "ollama")'
              }
              className={INPUT_CLASS}
              autoComplete="off"
            />
            <p className="mt-1 text-[10px] text-slate-400">
              Nyckeln sparas lokalt i backendns DB och skickas aldrig till UI:t efter sparning.
            </p>
          </div>

          <div>
            <label className="block text-[11px] font-semibold text-slate-500 mb-1" htmlFor="llm-model">
              Modell
            </label>
            <div className="flex items-center gap-2">
              <input
                id="llm-model"
                value={model}
                onChange={(e) => setModel(e.target.value)}
                list="llm-model-list"
                placeholder="t.ex. gpt-4o-mini, claude-sonnet-4-5, qwen4-35b-a3b"
                className={INPUT_CLASS}
              />
              <button
                type="button"
                onClick={() => void handleFetchModels()}
                disabled={busy || modelsBusy}
                className="shrink-0 px-2.5 py-1.5 rounded-lg text-[11px] font-medium bg-white text-indigo-700 border border-indigo-300 hover:bg-indigo-50 disabled:opacity-40 disabled:cursor-not-allowed transition-colors"
                title="Sparar inställningarna och hämtar leverantörens modellista — fungerar som anslutningstest"
              >
                {modelsBusy ? 'Hämtar…' : 'Hämta modeller'}
              </button>
            </div>
            <datalist id="llm-model-list">
              {models.map((m) => (
                <option key={m} value={m} />
              ))}
            </datalist>
            {modelsInfo && <p className="mt-1 text-[10px] text-emerald-600">{modelsInfo}</p>}
            {modelsError && <p className="mt-1 text-[10px] text-rose-600">{modelsError}</p>}
            {modelNotInList && (
              <p className="mt-1 text-[10px] text-amber-600">
                Modellen &quot;{model.trim()}&quot; finns inte i leverantörens lista — välj ett giltigt id från listan.
              </p>
            )}
          </div>
        </div>

        {error && (
          <p className="mt-3 px-2.5 py-2 rounded-lg text-[11px] text-rose-700 bg-rose-50 border border-rose-200">
            {error}
          </p>
        )}

        <div className="mt-4 flex items-center justify-end gap-2">
          <button
            onClick={onClose}
            className="px-3 py-2 rounded-lg text-sm font-medium bg-slate-100 text-slate-700 hover:bg-slate-200 transition-colors"
          >
            Stäng
          </button>
          <button
            onClick={() => void handleSave()}
            disabled={busy || modelsBusy}
            className="px-3 py-2 rounded-lg text-sm font-medium bg-indigo-600 text-white hover:bg-indigo-700 disabled:opacity-40 disabled:cursor-not-allowed transition-colors"
          >
            {busy ? 'Sparar…' : 'Spara'}
          </button>
        </div>
      </div>
    </div>
  );
}