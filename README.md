# FFmpeg-UI-Agent

En lokal, webbaserad ljudredigerare — en förenklad BandLab/Descript med FFmpeg som motor
och en AI-assistent som översätter svenska instruktioner till brainstorm-förslag eller
validerade redigeringssteg (`EditPlan`) som körs via FFmpeg.

## Skärmbilder

![Tidslinjen med klipp, vågform och AI-panel](docs/screenshots/01-editor.png)

| Ljudbiblioteket | AI-chatten i arbete |
| --- | --- |
| ![Ljudbiblioteket med sök och mappstöd](docs/screenshots/02-library.png) | ![AI-chatten: prompten har sänkt volymen och lagt till ljud på ett nytt spår](docs/screenshots/03-ai-chat.png) |

AI-chatten i rörelse — Brainstorming- och Redigera-lägena i AI-panelen:

![AI-chatten i arbete — Brainstorming och Redigera-lägena i AI-panelen](docs/screenshots/04-ai-chat-panel.gif)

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
- **Manuell FFmpeg-verktygsrad**: trimma till markering, klipp bort markering,
  normalisera, fade in/out och röstförbättring (volym, hastighet och ta bort tystnad
  görs via AI-prompten eller bibliotekseffekter, inte via verktygsraden)
- **AI-assistent med en gemensam chatt per projekt** i två lägen:
  - **Brainstorming** — diskuterar och föreslår (med idé-knappar), ändrar inget
  - **Redigera** — översätter prompten till ett validerat `EditPlan` som körs via FFmpeg
    (AI:n kan även flytta klipp mellan spår och skapa nya spår)
  - Konversationsminne: AI:n minns de senaste turnerna oavsett läge och vilket spår
    turnen skedde i; aktivt spår är standardmål för operationer utan explicit spår
- **Tal-input till AI-chatten** — mikrofonknapp som spelar in rösten och fyller promptfältet
  med text (valfritt tillägg via Whisper; se nedan)
- **Ändringar-flik i AI-panelen** — separat ändringslogg över alla historiksteg (manuella
  och AI-turns) med tid och ångra-lägen, åtskild från chatten
- **Ångra/gör om på projektnivå** — fullständiga snapshots per steg
- **Globalt ljudbibliotek** (med mappstöd och sök på namn/mapp) — lägg som klipp vid
  playhead (+ -knapp per rad), låt AI:n placera och arrangera det på spåren, eller
  konvertera/applicera effekter på hela biblioteket eller ett filtrerat urval i bakgrunden
  (resultatet hämtas som ZIP; konverteringens standardformat i UI:t är MP3 och
  effekternas är WAV — båda kan välja MP3/FLAC/OGG/OPUS/M4A, effekter kan också behålla
  varje fils originalformat; originalen ändras inte)
- **Export**: mixa alla hörbara spår till WAV/MP3/FLAC/OGG/OPUS/M4A (AAC), eller
  exportera markeringar som zip (en klippt fil per intervall)
- **Uppspelning**: simultan uppspelning av alla spår, playhead, loop,
  spellhastighet 0.25–4×, zoom

## Krav

- **Python 3.11+**
- **Node 20+**
- **`ffmpeg` och `ffprobe` på PATH** (hanteras av `backend/ffmpeg_engine.py`)
- **GPU med CUDA** — bara om du vill använda de valfria ML-tilläggen (`audio_server`, se nedan)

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

### Valfria ML-tillägg: Stable Audio + Whisper

Appens kärna (import, tidslinje, redigering, export, bibliotek, AI-chatt mot valfri
LLM) fungerar helt utan ML-tjänster. De två tilläggen bor i samma fristående tjänst
`audio_server/` (setup och start: se `audio_server/README.md`) — klienten behöver
bara veta dess URL. Vad du vill ha avgör vilka miljövariabler du sätter i
`backend/.env` (gitignorerad; mall: `backend/.env.example`):

| Vill du ha … | Sätt | Vad som händer |
|---|---|---|
| **Inget av dem** | Ingenting — starta inte `audio_server` | Allt utom `generate` och mikrofonknappen fungerar. `generate` ger 503 och mikrofonknappen döljs. |
| **Bara Whisper** (tal → text i chatten) | `AUDIO_STT_URL=http://<värd>:8001/transcribe` | Mikrofonknappen visas; `generate` förblir avstängt. |
| **Båda** | `AUDIO_GEN_URL=http://<värd>:8001/generate` | Tal-till-text leds automatiskt från samma värd/port, så båda slås på med en variabel. |
| **Bara Stable Audio** | `AUDIO_GEN_URL` (som ovan) | Går inte att skilja från Whisper via miljövariabler i dag — samma tjänst laddar Whisper på CPU, så mikrofonknappen visas också. |

**Förutsättningar (gäller båda tilläggen):** `audio_server` startar inte utan en
CUDA-GPU — Stable Audio laddas först (gated på Hugging Face, kräver `HF_TOKEN`),
Whisper därefter på CPU (int8). Tjänsten kan köras lokalt
(`http://localhost:8001/…`) eller på en avlägsen GPU-nod nådd via Tailscale.
Uppdaterar du en befintlig nod: `git pull`, installera om beroenden om
`audio_server/requirements.txt` ändrats, och starta om uvicorn-processen.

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
cd backend  && python -m pytest    # backend-test (pytest, parallellt via -n auto)
cd frontend && npm run build       # tsc -b + vite build
cd frontend && npm run test        # vitest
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
| | `POST .../tracks/{tid}/clips/{cid}/split` · `POST .../tracks/{tid}/merge-clips` · `DELETE .../clips/{cid}` | Dela klipp vid `at_sec`; merga ≥2 klipp; ta bort klipp |
| AI & redigering | `POST .../tracks/{tid}/edit` | Manuellt `EditPlan` (verktygsraden) |
| | `POST /api/projects/{id}/prompt` | AI-prompt → `EditPlan` → tillämpas (global chatt; valfritt `track_id` = aktivt spår) |
| | `POST /api/projects/{id}/brainstorm` | AI-förslag (redigerar inget, loggas i chatten) |
| Tal→text | `POST /api/transcribe` | Mikrofon-inspelning (webm/opus) → text via Whisper på ljudgeneratorn |
| Historik | `POST /api/projects/{id}/undo` · `/redo` | Ångra/gör om på projektnivå |
| Export | `GET /api/projects/{id}/export?fmt=wav\|mp3\|flac\|ogg\|opus\|m4a` | Mix av hörbara spår |
| | `POST .../tracks/{tid}/export-selections` | Zip: en klippt fil per intervall |
| Bibliotek | `GET /api/library` · `POST /api/library/import` · `DELETE /api/library/{id}` | Globalt ljudbibliotek |
| | `POST /api/library/convert` · `POST /api/library/effects` · `GET /api/library/jobs` | Bakgrundsjobb (202) för konvertering/effekter |
| | `GET /api/library/jobs/{job_id}` · `GET /api/library/jobs/{job_id}/zip` | Jobbstatus; ZIP-nedladdning när jobbet är klart |
| LLM & tjänster | `GET /api/llm/config` · `PUT /api/llm/config` · `GET /api/llm/models` | Leverantör/model (nyckeln läses aldrig tillbaka); proxar modellistan |
| | `GET /api/services` | Config-läge för `audio_gen`/`audio_stt` (ingen nätverksprobe) |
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
`declick`, `channel`, `generate`, `convert_library`. Ljudeffekterna (`pitch`, `reverse`, `echo`,
`modulation`, `distortion`, `stereo_width`, `denoise`, `deesser`, `declick`,
`channel`) processrenderar klippet till ny fil; `generate` skapar ljud via
ljudgeneratorn.

Varje operations **mål** (prioritet): `clip_id` (specifikt klipp) →
`start_sec`+`end_sec` (spårets lokala tid; alla klipp som överlappar) → inget
(alla klipp på det redigerade spåret). `volume` är additivt dB på klippets
`gain_db`; `place` lägger till ett biblioteksljud (`lib_id`, målspår eller
`new_<n>`, `start_sec`); `merge` måste vara enda operationen. `convert_library`
konverterar biblioteksfiler i bakgrunden (samma bakgrundsjobb som
`POST /api/library/convert`) — måste också vara enda operationen, har inget
klipp-/spårmål och ändrar varken original eller tidslinje; `target_format`
(standard `mp3`), valfritt `lib_ids` eller `folder` (inte båda; utan båda:
hela biblioteket).

> Obs: LLM-ändpunkten använder **inte** `response_format` — svaret tolkas i
> `_parse_plan()` (tolkningsfel → 422). Fullständig semantik: se `AGENTS.md`.

## Utvecklarnoter

- **LLM-konfiguration:** se Komma igång → Backend. Teknisk detalj: DB-inställningar
  (UI:t) går före miljövariablerna, och `GET /api/llm/config` returnerar aldrig
  själva nyckeln (bara `has_api_key`).
- **Persistence:** SQLite via `storage.py` (sökväg `backend/data/projects.db`,
  miljövariabeln `FFMPEG_UI_DB_PATH` overridar) + `history.json`/`undo_steps.json`
  i varje projektkatalog. Ljudfilerna ligger på disk i `workspace/` (relativt
  `backend/`). Båda mapparna är gitignorerade.
- **Kodregler, EditPlan-schema och tidslinje-/AI-panel-detaljer:** se `AGENTS.md`.

## Licens

Projektets egen kod är under **MIT** — se `LICENSE` (© 2026 Jakob Ternström).

FFmpeg, Stable Audio och Whisper ingår **inte** i repot och omfattas inte av
MIT-licensen: FFmpeg installeras separat (LGPL v2.1+/GPL v2+ beroende på build),
Stable Audio Open Small är gated under Stability AI Community License (se
modellkortet på Hugging Face för kommersiell användning), och Whisper /
`faster-whisper` är MIT. Detaljer och vad som krävs vid distribution: se
`THIRD_PARTY_LICENSES.md`.