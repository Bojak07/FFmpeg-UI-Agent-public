# FFmpeg-UI-Agent

En lokal, webbaserad ljudredigerare — en förenklad BandLab/Descript med FFmpeg som motor
och en AI-assistent som översätter svenska instruktioner till brainstorm-förslag eller
validerade redigeringssteg (`EditPlan`) som körs via FFmpeg.

## Funktioner

- **Import** av ljudfiler till projekt eller spår — normaliseras till `44100 Hz / stereo / PCM 16-bit`
- **Klippbaserad tidslinje med flera spår** (max 10 spår): drag & drop, trimma, dela,
  merga och ta bort klipp, snap till BPM-grid och klippekantar
- **Vågform i varje klippblock** — peaks ritas ur källfilen
- **Markeringar**: skapa, flytta och resize; välj intervall som AI-operationer och
  export kan rikta in sig på
- **Mixer per spår**: mute via högtalare-ikon/solo/volym, slå ihop spår, duplicera/döp om/radera projekt
- **BandLab-lik master-mätare i verktygsraden**: dragbar volymstång med live-nivåfyllning
  + dB-avläsning och master-mute — monitering som inte påverkar exporten
- **Manuell FFmpeg-verktygsrad**: trimma, klipp bort, volym, fade in/out, normalisera,
  hastighet, röstförbättring, ta bort tystnad
- **AI-assistent med en gemensam chatt per projekt** i två lägen:
  - **Brainstorming** — diskuterar och föreslår (med idé-knappar), ändrar inget
  - **Redigera** — översätter prompten till ett validerat `EditPlan` som körs via FFmpeg
    (AI:n kan även flytta klipp mellan spår och skapa nya spår)
  - Konversationsminne: AI:n minns de senaste turnerna oavsett läge och vilket spår
    turnen skedde i; aktivt spår är standardmål för operationer utan explicit spår
- **Tal-input till AI-chatten** — mikrofonknappen bredvid sänd-knappen spelar in rösten; Whisper
  (på ljudgeneratorn, körs på CPU) gör om talet till text i promptfältet
- **Ändringar-flik i AI-panelen** — separat ändringslogg över alla historiksteg (manuella
  och AI-turns) med tid och ångra-lägen, åtskild från chatten
- **Ångra/gör om på projektnivå** — fullständiga snapshots per steg
- **Globalt ljudbibliotek** (med mappstöd och sök på namn/mapp) — lägg som klipp vid
  playhead (+ -knapp per rad) eller låt AI:n placera och arrangera det på spåren
- **Export**: mixa alla hörbara spår till WAV/MP3/FLAC/OGG, eller exportera markeringar
  som zip (en klippt fil per intervall)
- **Uppspelning**: simultan uppspelning av alla spår, playhead, loop,
  spellhastighet 0.25–4×, zoom

## Krav

- **Python 3.11+**
- **Node 20+**
- **`ffmpeg` och `ffprobe` på PATH** (hanteras av `backend/ffmpeg_engine.py`)

## Komma igång

### Backend

```bash
cd backend
pip install -r requirements.txt
python -m uvicorn main:app --reload --port 8000
```

LLM:en konfigureras valfritt i UI:t: knappen med modellnamnet i AI-panelens header
öppnar inställningarna där valfri OpenAI-kompatibel leverantör (OpenAI, Anthropic,
Gemini, OpenRouter, Groq …) eller selfhosted modell (Ollama, LM Studio, vLLM …)
används. Miljövariabler fungerar också som fallback — skapa i så fall
`backend/.env` med `LLM_BASE_URL`, `LLM_API_KEY` och valfritt `LLM_MODEL`
(gitignorerat; se Utvecklarnoter).

API:t exponeras på `http://localhost:8000` (interaktiv docs på `/docs`).

### Frontend

```bash
cd frontend
npm install
npm run dev
```

Öppna `http://localhost:5173`. Vite proxar `/api` och `/files` till backend på port 8000,
så ingen CORS-konfiguration behövs i utveckling.

### Valfria ML-tillägg: ljudgenerator + tal-till-text

Appens kärna (import, tidslinje, redigering, export, bibliotek, AI-chatt mot valfri
LLM) fungerar helt utan ML-tjänster. Två frivilliga tillägg nås via den fristående
tjänsten `audio_server/` (setup och start: se `audio_server/README.md`):

- **Tal-till-text (Whisper, `faster-whisper`):** körs på CPU (int8) — ingen GPU
  behövs; modell `small` är ca 460 MB nedladdning. Driver mikrofonknappen i AI-chatten.
- **Ljudgenerator (Stable Audio Open Small):** text-till-ljud via `generate`.
  GPU rekommenderas (CPU blir mycket långsamt); modellen är gated på Hugging Face.

Konfigurera via miljövariabler (t.ex. `backend/.env`, gitignorerad):

| Variabel | Betydelse |
|---|---|
| `AUDIO_GEN_URL` | Ljudgeneratorns `/generate`-URL — utan den är `generate` avstängt |
| `AUDIO_STT_URL` | Tal-till-text-URL — leds annars från `AUDIO_GEN_URL` (samma värd/port) |

Tjänsten kan köras lokalt (`http://localhost:8001/…`) eller på en avlägsen nod
(t.ex. en GPU-maskin nådd via Tailscale). Utan konfiguration svarar `generate` och
`/api/transcribe` med 503 + konfigurationsbesked (ingen nätverksförsök); AI:n vet
tillståndet via systemprompten och `GET /api/services` rapporterar config-läget —
UI:t döljer mikrofonknappen när tal-till-text saknas. Resten av appen fungerar
oförändrat.

Uppdaterar du en befintlig nod: `git pull` och installera om beroenden om
`audio_server/requirements.txt` ändrats (`audio_server/.venv` →
`pip install -r requirements.txt`), starta om uvicorn-processen.

### Windows — om `python`/`uvicorn`/`npm` inte finns på PATH

- Använd modulformerna `py -m pip …`, `py -m uvicorn …`, `py -m pytest` (`py`-launchern
  ligger normalt på PATH) eller `python -m …` när Python ligger på PATH.
- venv är valfritt: `py -m venv .venv` i repo-roten (gitignorerat), aktivera det och
  installera `backend/requirements.txt` där.
- **FFmpeg**: `winget install Gyan.FFmpeg`, eller ladda ner ett build (t.ex. gyan.dev
  *essentials*), packa upp det och lägg `bin`-mappen på PATH (t.ex. `C:\ffmpeg\bin`).
  Starta om terminalen/Zed efter PATH-ändringen — annars ger backend ett tydligt fel
  om att ffmpeg/ffprobe saknas.
- **npm/node**: lägg Node's installationsmapp (t.ex. `C:\Program Files\nodejs`) på PATH,
  eller kör med full path till `npm.cmd`.

## Test och build

```bash
cd backend  && python -m pytest    # backend-test (90 st)
cd frontend && npm run build       # tsc -b + vite build
cd frontend && npm run lint        # oxlint
```

Backend-testerna körs parallellt som standard (pytest-xdist via `backend/pytest.ini`);
`py -m pytest -n 0` kör sekviellt vid felsökning. Testerna rör aldrig riktiga databaser — de
pekar `storage.py` mot en temporär fil via `isolated_db`-fixturen / `FFMPEG_UI_DB_PATH`.

## Säkerhet — lokalt verktyg, ingen inloggning

Appen är byggd för **lokal användning på din egen maskin** och har medvetet ingen
inloggning eller åtkomstkontroll:

- Kör backendn på `127.0.0.1`/`localhost` (default för `uvicorn` utan `--host`).
  **Portforwarda aldrig** port 8000 (eller 5173) till internet — vem som helst som
  når API:t kan läsa/redigera/radera alla projekt, ladda upp filer och se alla
  ljudfiler via `/files`.
- CORS tillåter alla origins (`allow_origins=["*"]`); i utveckling behövs det inte
  (Vite proxar `/api` och `/files`), men det understryker att backendn bara får
  exponeras lokalt.
- En LLM-nyckel som sparas i UI:t lagras **i klartext** i den lokala SQLite-DB:n
  (`backend/data/projects.db`, gitignorerad). `GET /api/llm/config` returnerar aldrig
  själva nyckeln, men DB:n ska behandlas som känslig och aldrig delas.
- `audio_server/` har likaså ingen autentisering: bind den till nodens Tailscale-IP
  (se `audio_server/README.md`) så den bara lyssnar på Tailnet — aldrig `0.0.0.0`.
- `backend/.env` (LLM-nyckel, `AUDIO_GEN_URL`) är gitignorerat. Använd
  `backend/.env.example` som mall; commita aldrig en riktig `.env`.

## Arkitektur

```mermaid
graph TD
    UI["React-app (Timeline, ClipBlock, AIPanel, TransportBar, dialoger)"] -->|"REST /api"| API["FastAPI (backend/main.py)"]
    API -->|"validerat EditPlan"| ENGINE["ffmpeg_engine.py — trim, rendera, mixa, export"]
    API --> STORAGE["storage.py — SQLite-persistence"]
    API --> LLM["OpenAI-kompatibelt LLM-API (chat.completions)"]
    API -->|"generate + tal→text"| AUDGEN["audio_server — Stable Audio (GPU) + Whisper (CPU)"]
    ENGINE --> WS["workspace/ — projektkataloger + library/"]
    WS -->|"/files statisk filservering"| UI
```

**Icke-destruktiv:** originalkällfiler rörs aldrig. Import normaliseras till
`src_{id}.wav`; process-renders ger `clip_{id}.wav`. Varje spårs ljudfil är en
**renderad blandning** (`mix.wav`) som renderas om vid ändringar. Ångra/gör om
använder per-steg-snapshots (`undo_steps.json`) och `history.json` i varje
projektkatalog; strukturen persistas i SQLite (`backend/data/projects.db`).

## API-översikt

| Område | Metod & sökväg | Beskrivning |
|---|---|---|
| Projekt | `POST /api/projects/import` | Multipart-uppladdning → nytt projekt (spår 1 + klipp vid 0) |
| | `POST /api/projects` | Skapa tomt projekt |
| | `GET /api/projects` · `GET/PATCH/DELETE /api/projects/{id}` | Lista, hämta state, döpa om, radera |
| | `POST /api/projects/{id}/duplicate` | Kopiera projekt (ångra-historik nollställs) |
| Spår | `POST /api/projects/{id}/tracks` | Lägg till spår (max 10) |
| | `DELETE` / `PATCH .../tracks/{tid}` | Ta bort spår; mixer (mute/solo/volym) |
| | `POST .../tracks/{tid}/import` | Lägg klipp på spår vid `start_sec` |
| | `POST .../tracks/merge` | Slå ihop valda spår (klipp behåller global starttid) |
| Klipp | `PATCH .../tracks/{tid}/clips/{cid}` | Flytta, trimma, gain, fade |
| | `POST .../tracks/{tid}/library-clip` | Biblioteksljud som klipp vid `start_sec` (refererar, ingen kopia) |
| | `POST .../tracks/{tid}/merge-clips` · `DELETE .../clips/{cid}` | Merga ≥2 klipp; ta bort klipp |
| AI & redigering | `POST .../tracks/{tid}/edit` | Manuellt `EditPlan` (verktygsraden) |
| | `POST /api/projects/{id}/prompt` | AI-prompt → `EditPlan` → tillämpas (global chatt; valfritt `track_id` = aktivt spår) |
| | `POST /api/projects/{id}/brainstorm` | AI-förslag (redigerar inget, loggas i chatten) |
| Tal→text | `POST /api/transcribe` | Mikrofon-inspelning (webm/opus) → text via Whisper på ljudgeneratorn |
| Historik | `POST /api/projects/{id}/undo` · `/redo` | Ångra/gör om på projektnivå |
| Export | `GET /api/projects/{id}/export?fmt=wav\|mp3\|flac\|ogg` | Mix av hörbara spår |
| | `POST .../tracks/{tid}/export-selections` | Zip: en klippt fil per intervall |
| Bibliotek | `GET /api/library` · `POST /api/library/import` · `DELETE /api/library/{id}` | Globalt ljudbibliotek |
| Filer | `GET /files/{…}` | Statisk filservering av workspace (ljud-URL:er) |

## EditPlan

```json
{
  "summary": "Kort svensk förklaring av vad som görs",
  "operations": [
    { "action": "trim", "start_sec": 0.0, "end_sec": 1.0 }
  ]
}
```

Giltiga `action`-värden: `trim`, `cut`, `volume`, `fade`, `normalize`, `speed`,
`voice_enhance`, `remove_silence`, `merge`, `place`, `move`, `pitch`, `reverse`,
`echo`, `modulation`, `distortion`, `stereo_width`, `denoise`, `deesser`,
`declick`, `channel`, `generate`. Ljudeffekterna (`pitch`, `reverse`, `echo`,
`modulation`, `distortion`, `stereo_width`, `denoise`, `deesser`, `declick`,
`channel`) processrenderar klippet till ny fil; `generate` skapar ljud via
ljudgeneratorn.

Varje operations **mål** (prioritet): `clip_id` (specifikt klipp) →
`start_sec`+`end_sec` (spårets lokala tid; alla klipp som överlappar) → inget
(alla klipp på det redigerade spåret). `volume` är additivt dB på klippets
`gain_db`; `place` lägger till ett biblioteksljud (`lib_id`, målspår eller
`new_<n>`, `start_sec`); `merge` måste vara enda operationen.

> Obs: LLM-ändpunkten använder **inte** `response_format` — svaret tolkas i
> `_parse_plan()` (tolkningsfel → 422). Fullständig semantik: se `AGENTS.md`.

## Utvecklarnoter

- **LLM-konfiguration:** `_llm_effective()` löser `(base_url, api_key, model)` —
  DB-inställningar (UI:t, `PUT /api/llm/config`) går före miljövariablerna
  `LLM_BASE_URL`/`LLM_API_KEY`/`LLM_MODEL` (gitignorerad `backend/.env` laddas vid
  start; python-dotenv). Modellen faller tillbaka till `DEFAULT_LLM_MODEL`.
  `_llm_client()` är OpenAI-kompatibel (valfri leverantör/selfhosted modell);
  saknade värden ger 503 med tydligt svenskt meddelande. `GET /api/llm/config`
  returnerar aldrig nyckeln (bara `has_api_key`); `GET /api/llm/models` proxar
  leverantörens modellista (nätverksfel → 502).
- **Persistence:** SQLite via `storage.py` (sökväg `backend/data/projects.db`,
  miljövariabeln `FFMPEG_UI_DB_PATH` overridar) + `history.json`/`undo_steps.json`
  i varje projektkatalog. Ljudfilerna ligger på disk i `workspace/` (relativt
  `backend/`). Båda mapparna är gitignorerade.
- **Kodregler, EditPlan-schema och tidslinje-/AI-panel-detaljer:** se `AGENTS.md`.