# Projektinstruktioner: AI-driven Ljudredigerare

## Mål & Scope
Lokal, webbaserad ljudredigerare (likt en förenklad BandLab/Descript) med AI-assisterad
redigering via prompt.
- **Ingår:** importera ljud, klippbaserad tidslinje (flera klipp per spår, drag & drop),
  vågform per klippblock (peaks ur källfilen), markeringar, manuell FFmpeg-redigering,
  AI-prompt → validerat JSON-EditPlan
  (global chatt per projekt; AI:n kan även flytta klipp mellan spår), ångra/gör om, export,
  globalt ljudbibliotek (manuell placering vid playhead + AI:ns place).
- **Ute (senare):** moln-DB (SQLite kvar), MIDI, VST, dedikerad AI-`split`-action via prompt
  (manuell delning finns via split-endpointen; region-volym och `cut` delar klipp som biverkan).

## Tech Stack
- **Backend (`/backend`):** Python 3.11+, FastAPI, Uvicorn, Pydantic v2, `subprocess` mot lokal
  `ffmpeg`/`ffprobe`. Beroenden i `backend/requirements.txt`.
- **Ljudgenerator (`/audio_server`):** fristående FastAPI-tjänst på en GPU-nod nådd via
  Tailscale — Stable Audio Open Small (`torch` + `stable-audio-tools`, inte diffusers,
  `/generate`) **och** Whisper
  (`faster-whisper`, `/transcribe`, körs på **CPU**/int8 så den aldrig delar VRAM med
  Stable Audio). Klienten har aldrig ML-beroenden, bara `httpx2` (med `httpx`-fallback)
  mot `AUDIO_GEN_URL` / `AUDIO_STT_URL`. Egna requirements; se `audio_server/README.md`.
- **Frontend (`/frontend`):** TypeScript, React (Vite), Tailwind CSS v4 (via `@tailwindcss/vite`),
  `wavesurfer.js` (v8 — dold ljudmotor per spår; `RegionsPlugin` används inte).

## Arkitektur- & Kodregler
1. **Icke-destruktiv filhantering:** originalkällfiler rörs aldrig. Import normaliseras med
   `normalize_import` (44100 Hz, stereo, PCM 16-bit) till `src_{uuid8}.wav`; process-renders till
   `clip_{uuid8}.wav`. Klippets `source_path` är **workspace-relativ** (t.ex. `library/lib_x.wav`
   eller `{pid}/tr_xy/src_x.wav`) — library-filer löses via `LIBRARY_DIR`, övriga via `WORKSPACE`.
2. **Säker FFmpeg-körning:** alltid `subprocess.run([...], shell=False, check=True)`. LLM:n får
   aldrig generera råa kommandon — endast validerade JSON-objekt enligt `EditPlan`-schemat.
3. **Klippbaserad tidslinje:** ett spår innehåller N klipp (källfil + `start_sec` i
   spårets lokala tid + trim/gain/fade). Spårets ljudfil är en **renderad blandning** (`mix.wav`)
   som renderas om vid varje ändring (`render_track_mix`: per klipp `-ss/-t`-trim → fade →
   volume → `adelay`; `amix …:normalize=0`).
4. **Verifiering:** `pytest` i `/backend` och `npm run build` + `npm run test` i
   `/frontend` efter kodändringar.
   Backend-pytest körs parallellt som standard (`backend/pytest.ini` + pytest-xdist; `-n 0` för
   sekventiell körning).
5. **Arbetsyta:** `WORKSPACE = Path("workspace")` relativ — rör den aldrig i git.

## LLM-integration (global AI-chatt)
LLM:en körs via OpenAI-kompatibelt API (`client.chat.completions.create`).
- **Använd ALDRIG `response_format`** (qwengine svarar 400 för `json_schema`/`json_object`).
- **Konfigurering (valfri leverantör/selfhosted modell):** `_llm_effective()` löser
  `(base_url, api_key, model)` — DB-inställningar (`settings`-tabellen via storage:
  `llm_base_url`/`llm_api_key`/`llm_model`, sparade från UI:t via `PUT /api/llm/config`)
  går före miljövariablerna `LLM_BASE_URL`/`LLM_API_KEY`/`LLM_MODEL` (gitignorerad
  `backend/.env` laddas vid start, python-dotenv). Modellen faller tillbaka till
  `DEFAULT_LLM_MODEL` (`qwen4-35b-a3b`). `_llm_client()` returnerar
  `(OpenAI-klient, modell)` — klienten är OpenAI-kompatibel så OpenAI/Anthropic/Gemini/
  OpenRouter/Groq/Ollama/LM Studio/vLLM m.fl. fungerar. Saknade värden ger 503 med
  tydligt svenskt meddelande. `GET /api/llm/config` returnerar aldrig själva nyckeln
  (bara `has_api_key`); tom `api_key` vid PUT behåller nuvarande nyckel; `GET
  /api/llm/models` proxar leverantörens `GET {base_url}/models` (nätverksfel/ogiltigt
  svar → 502). Båda chat-anrop går via `_llm_chat_content`; SDK-fel översätts av
  `_llm_error_to_http` (400/401/402/404/429 passas igenom med svensk handledning,
  nätverksfel → 502, timeout → 504 — annars blir alla leverantörsavvisningar opaka
  500) och klient-timeout är 120 s. UI: AIPanel-headerknappen (modellnamn, amber "AI ej konfigurerad" när
  okonfigurerad) → `LlmSettingsDialog` — leverantörspresets fyller Base URL, "Hämta
  modeller" sparar först och proxar listan (= anslutningstest, datalist i modellfältet).
  Testerna sätter LLM-miljövariablerna med setdefault INNAN `import main` (annars hinner
  `load_dotenv` sätta riktiga `.env`-värden) och de som assertar specifika värden
  använder monkeypatch.setenv.
- **Beskriv `EditPlan`-schemat i systemprompten** i stället; `ExamplePlan` i `main.py` är mallen.
- **Tolkningen sker i `_parse_plan()`**: strippar ```-fences och kör `EditPlan.model_validate()`;
  icke-tolkbart svar ger 422, inte 500.
- **Chatten är projektgemensam (en tråd):** `_conversation_context(proj, limit=6)` samlar de
  senaste ≤6 turnerna ur **båda** loggarna (`history` med prompt + `chat`[brainstorm]) — UTAN
  spårfilter — i kronologisk ordning (sorterad på `ts`) och skickas som kontextmeddelanden
  **i båda** endpoints — följdfrågor hänger ihop oavsett läge och vilket spår turnen skedde i.
  Prompten lagras i history-posten (`prompt`), båda loggarnas entries bär `ts = time.time()`
  (gamla entries saknar ts → hamnar först); state speglar **toppnivån**
  `history: [{summary, prompt, ts}]` och `chat: [{prompt, reply, ideas?, ts}]` (gamla chat-
  entries kan bära `track_id` — UI:t ignorerar det) — grund för den enda tråden i AIPanel.
  Spårnivåns `history` är borta ur TrackState.
- **Två behörigheter, en chatt:** Redigera = `POST /api/projects/{pid}/prompt`
  (`PromptRequest`: prompt + **valfritt `track_id` = aktivt spår i UI:t** — standardmål för
  operationer utan track_id; EditPlan ovan). Brainstorming = `POST /api/projects/{pid}/brainstorm`
  (`BrainstormRequest`: prompt) — systemprompten ber om
  vanligt svenskt svar (ingen JSON/plan) med förslag på vad AI:n (i Redigera) eller
  användaren manuellt kan göra, med roster+bibliotek som kontext via
  `_roster_and_library_info(proj, active_track_id)` (delas med /prompt; båda använder
  `_llm_client()`). Svaret loggas i projektets `chat` UTAN history-steg/ångra-snapshot och
  persisteras i history.json. Båda endpoints delar konversationsminnet (`_conversation_context`),
  så UI:t visar **en** tråd och segmented controlen väljer bara AI:ns behörighet för
  nästa meddelande. **Idé-knappar:** systemprompten ber AI:n avsluta konkreta svar med ett
  ```json-block (`{"ideas": [{label, prompt}]}`, max 4); `_split_ideas()` plockar ut
  blocket (trasig JSON → texten behålls, inga knappar). Idéns prompt måste vara
  självständig (nämn exakta id:n/tider). I UI:t växlar ett klick på en idé-knapp
  behörigheten till Redigera och skickar prompten via /prompt.
- **Frågor utan ny redigering:** systemprompten ber modellen svara `operations: []` + svaret
  i `summary` på frågor om redan utförda åtgärder (t.ex. "har du gjort det?") — ingen ny
  plan tillämpas (annars tillämpas gamla gain-operationer igen). Tomma planer får fortfarande
  ett history-steg (turnen ska synas i chatten) men rör inga klipp. Svaret ska grundas på
  rosten (inkl. gain) och konversationshistoriken, inte antas — och `summary` skrivs i dåtid
  ("Sänkte volymen…"), eftersom planen tillämpas direkt efter svaret; aldrig som förslag.

### EditPlan v3 (klippmodell)
Giltiga actions: `trim, cut, volume, fade, normalize, speed, voice_enhance, remove_silence,
merge, place, move, pitch, reverse, echo, modulation, distortion, stereo_width, denoise,
deesser, declick, channel, generate, convert_library`. Varje operationens **mål** (prioritet): `clip_id` (specifikt klipp ur klipp-listan
i systemprompten) → `start_sec`+`end_sec` (spårets lokala tid; alla klipp som overlappar) →
inget (alla klipp på aktivt spår). **Valfritt `track_id` per operation** anger vilket spår
region-/overall-målet gäller (place/move: målsårets spår, befintligt id eller `new_<n>`); utan
track_id gäller aktivt spår — har varken operation eller prompt något track_id ger
`_target_clips` 422 ("Operationen har inget mål"). Semantik: `volume` additivt dB på klippets `gain_db` —
utan region (eller om regionen täcker hela klippet) gäller gain hela klippet; täcker regionen
bara en del delas klippet vid regionens kanter och gain gäller endast mittbiten (så en
region-operation rör bara ljudet inom regionen);
`fade` sätter klippets fade; `trim` skär klippens regioner till intervallet; `cut` delar klipp
vid intervallets kanter och tar bort mittregionen;
`speed`/`voice_enhance`/`remove_silence`/`normalize` och ljudeffekterna `pitch`
(rubberband, tempo=1, ±12 halva toner — kräver librubberband), `reverse` (areverse), `echo`
(aecho; svansen på ≈ fördröjningen efter källan gör klippet något längre — längden räknas om),
`modulation` (modulation_type: chorus/flanger/aphaser/vibrato/tremolo; chorus/aphaser får
explicita gains så att torrsignalen behålls), `distortion` (acrusher med mix=0:aa=0 —
annars blandar acrusher:s defaults in torrsignal/brus; crush_bits default 6; valfritt
sample_rate ger decimering → lo-fi/gameboy-karaktär, upp till 44100 igen efter crush),
`stereo_width` (extrastereo; stereo_factor >1 bredare, <1 smalare, default 2.0), `denoise`
(afftdn), `deesser` (i=0.5 — default 0 är passivt), `declick` (adeclick+adeclip) och `channel`
processrenderar klippets region till ny fil (`_PROCESS_RENDER_ACTIONS` i main.py;
filterkedjorna i `ffmpeg_engine._run_single_op`). För effekterna väljer start_sec/end_sec
**vilka klipp** som påverkas — effekten gäller hela klippet. `channel` (`channel_mode`:
mono/stereo via aformat ned/upmix, swap byter plats L/R, extract plockar ut en 0-baserad
`channel_index` som mono) läser kanalantalet med ffprobe (`get_audio_channels`); utanför
kanalantalet eller saknat index ger 422 — motorns ValueError konverteras till 422 i
`_apply_plan_to_project`; oförändrat läge (t.ex. swap på mono) är en no-op-kopia; `place` lägger biblioteksklipp
(`lib_id`, `track_id` befintligt eller `new_<n>`, `start_sec`, `gain_db`, valfri fade) — hamnar
platseringen ovanpå befintliga klipp **mergas de tyst** till ett klipp (ingen bekräftelse för
AI-handlingar; manuella överlapp frågas i stället om i UI:t, se klipp-endpoints);
`generate` skapar nytt ljud via ljudgeneratorn (`audio_server/`, Stable Audio): `gen_prompt`
(engelska ger bäst resultat) + `duration_sec` (1–11 s, default 8; klampas i `audio_gen`) +
`start_sec`/`track_id`/`new_<n>`/`gain_db` — samma målregel som place (utan track_id → `new_1`,
ingen tyst merge — klippet läggs bara till). `backend/audio_gen.py` (endast httpx2/httpx) POSTar till
`AUDIO_GEN_URL` (valfritt tillägg — utan URL: kastar `AudioGenNotConfigured` → 503 med
konfigurationsbesked, inget nätverksförsök; timeout `AUDIO_GEN_TIMEOUT`, default 180 s),
sparar till `{pid}/gen_{uuid8}.wav` och normaliserar med `normalize_import`;
nätverksfel → 502 med tydligt svenskt meddelande och hela planens rollback (atomär);
`convert_library` startar ett bakgrundskonverteringsjobb för biblioteket (samma
`library_jobs.start_conversion` som `POST /api/library/convert`) — måste vara enda
operationen i planen, har inget klipp-/spårmål och rör varken original eller tidslinje;
`target_format` (standard `mp3`), valfritt `lib_ids` ELLER `folder` (inte båda; utan
båda konverteras hela biblioteket). Den skapar inget ångra-steg — svaret loggas i
`chat` med `mode: "edit"` (`_apply_library_conversion`); `merge` måste vara enda
operationen (flyttar klipp, se nedan);
`move` flyttar **ett** klipp (`clip_id` + `track_id` befintligt eller `new_<n>`, valfri ny
`start_sec`) — utan start_sec behålls klippets **lokala** starttid (samma regel som manuellt
drag); destinationsspår i `new_<n>` skapas med `MAX_TRACKS`-skydd och namnges "Spår N" efter
projektordningen (AI:n döper aldrig spår). Överlapp i destinationen mergas tyst som vid place.
Operationer tillämpas i ordning — move före operationer som ska gälla det nya spåret. Ett
`new_<n>` som place/move skapat kan refereras som `track_id` av **senare operationer i samma
plan** (`_resolve_target_track` + en `new_tracks`-mapp i `_apply_plan_to_project` — t.ex.
fade på det nya spåret efter place). Planen är **atomär**: fallerar ett steg tillämpas
hela pre-snapshoten igen och inget persistas — en halvtillämpad plan kan annars lämna
spår/klipp utan renderad mix och utan ångra-steg (tysta spår med `audio_url: null`).

## Klipp & spår
- **Spår (max 10):** `id, dir, offset, muted, solo, volume, source_name, clips`. Spår 1:s dir =
  `""` (projektkatalogen), övriga `tr_{uuid8}/`. Spår-ID:n globalt unika (`tr_{uuid8}`).
- **Klipp:** `id, track_id, position, source_path, source_name, start_sec, trim_in, trim_out,
  gain_db, fade_type, fade_sec, duration`. `trim_out = 0` betyder "källans slut"; längd =
  `min(trim_out eller källängd, källängd) − trim_in`. `trim_out` klampas alltid till källängden
  (både i `patch_clip` och i frontendns högerkant-drag, som läser källängden ur avkodcachen) —
  annars blir blocket visuellt längre än det renderade ljudet.
- **Klipp-endpoints:** `PATCH .../tracks/{tid}/clips/{cid}` (start/track/trim/gain/fade;
  `track_id` = flytt till annat spår), `POST .../tracks/{tid}/library-clip`
  (`LibraryClipRequest`: `lib_id` + `start_sec` — manuellt biblioteksklipp vid given lokal tid,
  **refererar** till `library/{filename}` utan kopia; okänt lib → 404), `POST .../split`
  (`at_sec` strikt inuti klippet),
  `POST .../merge-clips` (`{clip_ids}` ≥2 på spåret — renderar klippens ljud till en ny
  källfil (`_merge_clips_into_one`: trim/gain/fade bevarat, förskjutet relativt gruppens
  början) och ersätter klippen med ett, namn "A + B"), `DELETE .../clips/{cid}`.
  Omrendera berörda spår + ångra-steg för varje.
- **Import:** `POST /api/projects/import` skapar projekt + spår 1 + klipp vid 0.
  `POST .../tracks/{tid}/import` med formfältet `start_sec` lägger klipp vid given lokal tid —
  **ingen 409 längre** (ett spår kan alltid ta flera klipp). Frontend skickar playhead − offset.
- **Startrutin (tomt projekt):** `POST /api/projects` skapar ett tomt projekt (namn "Nytt
  projekt") med ett tomt spår — App.tsx kör det en gång vid start: återanvänd senaste tomma
  utkast (1 tomt spår, ingen history/chatt) bland de 5 senaste projekten, annars skapa nytt.
  AI-chatten är därmed användbar direkt; `/prompt` ger **ingen 400** på tomt spår längre
  (place kan lägga biblioteksljud; längd/nivå-kontext blir bara tom).
- **Merge:** `POST .../tracks/merge` `{track_ids}` (≥2 distinkta). Survivor = första spåret i
  projektordningen; övriga spårens klipp flyttas dit med bevarad **global** starttid
  (`(other.offset + clip.start) − survivor.offset`); survivor nollställer offset; övriga spår
  tas bort (filer lämnas på disk).
- **Duplicera:** kopierar träd + klipp; klippens **id:n förnyas** (global PK) och projektägda
  `source_path` byter projektprefix; ångra-historiken nollställs i kopian.

## Ångra/gör om (projektnivå)
- Projektdict: `history` (lista av `{summary, track_ids, prompt?}` — AI-turns lagrar
  användarens prompt så chat-vyn kan visa dem) + `undo_index` (senaste tillämpade steg,
  −1 = inget). `undo_steps.json` i projektkatalogens rot lagrar per steg `pre:<i>`
  (tillstånd FÖRE steget) och `post:<i>` (efter) — fullständiga snapshots av alla spår incl.
  klipp och mixer. Anroparen (`_record_step(..., pre)`) måste fånga `pre = _snapshot(proj)`
  INNAN mutation. Registreras ett steg efter ångra **trunkeras redo-grenen**: historiken
  klips till `undo_index + 1` innan det nya steget läggs till, och de föräldralösa
  `pre:`/`post:`-snapshots tas bort ur `undo_steps.json` — ångra kan aldrig hoppa in i en
  övergiven gren.
- Manuella steg loggar **specifika** sammanfattningar (inte "Ändrade klipp"): `patch_clip`
  diffar mot gamla klippfältet — flytt (spår +/tid), trim, gain, fade — och sätter ihop
  delarna med " · "; frontendn skickar hela klippstate vid varje drag, så endast fält som
  faktiskt ändrat värde bidrar (trim_out = 0 ≡ källans slut räknas oförändrat). `split`,
  `merge-clips`, `delete` och spår-import nämner klippnamn/antal resp. filnamn + starttid.
  Ångra påverkas inte — snapshots bär historiken, inte summaries.
- Undo vid `i`: tillämpa `pre:i`, `undo_index = i−1` (guard `i < 0` → 400). Redo vid `j = i+1`:
  tillämpa `post:j` (guard `j ≥ len(history)` → 400). Efter att snapshoten tillämpats **omrenderas
  alla spårs mix.wav** (`_render_track` per spår) — annars spelar transporten fortfarande ljudet
  från det steget som ångrades eller gjordes om, särskilt tydligt för effekter som byter
  klippets källfil. `can_undo = undo_index ≥ 0`, `can_redo = undo_index + 1 < len(history)` —
  projektnivå, kopierat in i varje TrackState. Project state-svar exponerar även
  toppnivån `undo_index` (int, −1 = inget tillämpat) — positionen går inte att gissa ur
  can_undo/can_redo när båda är sanna (vanligt efter ångra).
- Endpoints: `POST /api/projects/{pid}/undo|redo` (ingen spårdel i vägen längre).
- `history.json` i projektkatalogens rot speglar history + undo_index + chat (brainstorm-logg)
  för återhämtning.
- Process-renders lämnas som föråldrade filer på disk vid undo (städas senare).
- **Persistens:** `storage.py` äger allt SQL (projekt, spår, klipp, library). Klipp via
  `replace_clips`; spår via `replace_tracks` (utan versionskolumner). DB: `backend/data/projects.db`;
  env `FFMPEG_UI_DB_PATH` overridar (testerna använder `isolated_db`-fixturen — rör aldrig riktiga DB:n).
  Återhämtning (`_recover_project`) bygger från DB + `history.json`; inga migrations.

## Ljudbibliotek & AI-arrangering (place)
- Globalt bibliotek `workspace/library/` (`LIBRARY_DIR`): `POST /api/library/import` (form-fältet
  "files", multi; valfritt "paths" = webkitRelativePath per fil, samma ordning — bevarar
  mappstrukturen vid mappuppladdning; `_library_folder` sanerar och plockar bort filnamnet),
  `GET /api/library`, `DELETE /api/library/{lib_id}`. Import konverterar med `normalize_import`
  till `lib_{uuid8}.wav` (i undermapp om given); >50 MB/fil → 400, ej läsbar ljudfil → 400.
  DB-tabell `library` med `filename` (biblioteksrelativ sökväg, kan innehålla undermapp — så
  att radering, /files-URL:er och klipps source_path fungerar oförändrade) och `folder`
  (visningsmapp, tom utan mappimport). UI: TopBar-knapp "Ljudbibliotek" → LibraryDialog
  (knappar "Lägg till ljudfiler" + "Lägg till mapp" via webkitdirectory-input; mappbadge per rad;
  **sökfält** som filtrerar på ljud- och mappnamn — ett mappnamn ger alla ljud i mappen;
  **+ -knapp per rad** (`onAddToProject`, syns vid hover) → `library-clip` på aktivt spår vid
  playhead — undefined när inget projekt/spår finns, då döljs knappen).
- **AI:ns direktiv:** `_roster_and_library_info` listar varje fil med "i mapp '<folder>'" och ber
  AI:n använda enbart lib_id:n från den mappen när användaren nämner en specifik mapp.
- `place` = lägg till klipp (ingen bakning): källan pekar på `library/{filename}`; nytt spår via
  `new_<n>`; `MAX_TRACKS` gäller (10). Systemprompten listar bibliotekets filer (id + namn +
  längd) och varje spårs klipp (id, namn, start, längd, gain om gain ≠ 0).
- **Bakgrundsjobb (konvertering/effekter):** `POST /api/library/convert`
  (`LibraryConvertRequest`: obligatoriskt `format`, valfritt `lib_ids`/`folder`) och
  `POST /api/library/effects` (`LibraryEffectsRequest`: `operations` + `format`
  (standard `wav`, eller `"original"` = behåll varje fils format), valfritt
  `lib_ids`/`folder`) returnerar 202 med jobbet; `GET /api/library/jobs`,
  `GET /api/library/jobs/{job_id}` (status) och `GET /api/library/jobs/{job_id}/zip`
  (409 tills jobbet är klart). Jobben bor i `backend/library_jobs.py` (trådar, ingen
  ML/klient-påverkan) och rör aldrig originalen. Effekter gäller **hela filer** —
  bara `LIBRARY_EFFECT_ACTIONS` (volume/fade/normalize/speed/voice_enhance/
  remove_silence + ljudeffekterna) och inga mål-/regionfält (`clip_id`, `track_id`,
  `start_sec`/`end_sec` m.fl. avvisas med 422). Flera operationer i ett anrop
  körs sekventiellt (kedja). De flesta effekter tar valfria parametrar
  (`loudness_i`, `echo_decay`, `modulation_rate/depth`, `noise_reduction`, …;
  `None` = motorns förval). UI: `LibraryDialog` (konvertering,
  UI-standard `mp3`) + `LibraryEffectsPanel`/`LibraryJobStatus` — panelen bygger
  en kedja (lägg till/redigera/flytta/ta bort steg) och exponerar parametrarna;
  kedjelista-beskrivningar i `libraryEffects.ts`. `App` pollar
  `/api/library/jobs` var 1 s medan ett jobb är aktivt. AI-vägen är `convert_library`
  ovan (effekter via AI går bara genom tidslinjen, inte som bibliotekseffekt).
- **Tester:** isolera biblioteket med `monkeypatch.setattr(main, "LIBRARY_DIR", tmp_path/…)`;
  klippens library-sökvägar löses via `LIBRARY_DIR` så en enda patch räcker.

## Tal-till-text (röst-input till AI-chatten)
- **Flyt:** mikrofonknapp i AIPanel:s composer → `MediaRecorder` (webm/opus-blob) →
  `POST /api/transcribe` → backendn konverterar till 16 kHz mono WAV (`normalize_for_stt`
  i ffmpeg_engine; ffmpeg läser innehållet, inte filändelsen) → `audio_stt.transcribe`
  (`httpx2`/`httpx`) → ljudgeneratorns `/transcribe` (Whisper på CPU) → `{text}` fogas in i
  promptfältet. Kräver secure context (localhost/https) för `getUserMedia`.
- **`backend/audio_stt.py`** speglar `audio_gen.py`: URL via `AUDIO_STT_URL` (annars ledd
  från `AUDIO_GEN_URL` — samma värd/port), timeout `AUDIO_STT_TIMEOUT` (default 60 s).
  Varken explicit URL eller `AUDIO_GEN_URL` → `AudioSttNotConfigured` → 503 (guard före
  ffmpeg-konverteringen); nätverksfel/ogiltigt svar → `AudioSttError` → 502; tomt/ej läsbart
  ljud → 400. Båda tilläggen är valfria: `GET /api/services` rapporterar config-läget
  (`audio_gen`/`audio_stt`, ingen nätverksprobe) och AIPanel döljer mikrofonknappen när
  `audio_stt` är false; systemprompterna bär `_services_availability()` så AI:n aldrig
  lovar generate/tal-till-text som inte är konfigurerade.
- **audio_server `/transcribe`:** `AUDIO_STT_MODEL` (default `small`) + `AUDIO_STT_LANGUAGE`
  (default `sv`; tom sträng = auto-detektera). Whisper laddas på CPU (int8) i lifespan —
  misslyckas laddningen svarar `/transcribe` 503 utan att blockera `/generate`.
- **Frontend:** `AIPanel` äger inspelningen (recorder-/chunks-/stream-refs, stängs vid
  unmount); nekad mik, nod nere eller tomt ljud visas som svenskt `sttError` under
  composer. Record-then-transcribe (ingen live interim-text) — medvetet val framför
  webbläsarens Web Speech API (privat + ingen VRAM-konflikt med Stable Audio).

## Frontend: DAW-tidslinje (BandLab-lik layout)
- **Timeline.tsx** äger hela editorn: en scrollcontainer med `sticky left-0` spårhuvuden
  (`TrackHeader`: namn, högtalare-ikon (klick = mute; M-knapp borta), S, volym, ta bort +
  dold AudioHost) och `sticky top-0`
  linjal (klick/dra = seek via `onSeek`=seekAll). Gemensam tidsskala:
  `pxPerSec = zoom * laneWidth / maxDuration`. Playhead som lodrät linje i content-koordinat.
  Radhöjden anpassas till skärmen (`rowH` 64–150 px efter containerhöjd/antal spår).
  Fördröjning/offset är borttagen ur UI:t (modelfältet finns kvar, alltid 0).
  AI-panelen till höger är togglebar ("Dölj AI »" / "AI"-knapp i App) **med dragbar bredd**
  (handtag i vänsterkant: dra = 280 px–(fönstret−320 px), dubbelklick = 320 px) och har två
  flikar i headern — **Chatt** och **Ändringar** (badge med antal history-steg) — samt en
  modell-/leverantörsknapp i högerkant (aktivt modellnamn, amber "AI ej konfigurerad") som
  öppnar LlmSettingsDialog (se LLM-integration); aktiv flik
  sparas i AIPanel local state (återställs inte vid projektbyte). Chatt-fliken är utformad
  som en chatt (AIPanel) med **en gemensam tråd per projekt**: projektets `history` och
  `chat` (brainstorm) slås ihop och sorteras på `ts` (gamla entries utan ts först, stabil
  sorts ordning history-före-chat vid lika tid) — hela merge/split-logiken ligger i
  `historyView.ts` (`splitTimeline`, ren + testad). Segmented controlen (endast Chatt)
  växlar bara AI:ns **behörighet** för nästa meddelande: Brainstorming (diskuterar/föreslår,
  redigerar inget; idé-knappar under svaret — klick växlar behörigheten till Redigera och
  kör idéns prompt) / Redigera (får ändra ljud; det aktiva spårets namn visas som badge **endast
  i Redigera-läget**, med tooltip om att det är standardmål). Varje user-bubbla bär en liten
  badge (Brainstorming/Redigera) som visar vilket läge den skickades i; subtitle under
  controlen beskriver behörigheten (Redigera nämner att chatten gäller hela projektet +
  aktivt spår som standardmål). Användarprompts som indigobubblor till höger, AI-svar som
  vita bubblor till vänster, förslag-chips (endast Brainstorming, döljbara via
  "Dölj/Visa förslag"-växlare) + markeringsrader (endast Redigera) ovan textarea nertill;
  Enter = skicka (Shift+Enter = radbryt). Manuella steg (utan prompt) ritas **inte** i
  Chatt-fliken — de finns i **Ändringar**: kronologisk lista över alla history-steg
  (manuella och AI-turns) med tid (HH:MM; entries utan ts saknar tidsetikett), namn i
  '…'-citat trunkerade till ~30 tecken + "…" (`truncateQuotedNames` — även på AI-edit-
  turnens chatt-svar, aldrig brainstorm-svar; ren visning, lagrad data rör aldrig) och
  stegets läge ur undo_index (`stepState`: i === undo_index → punkt + "Nu", i > undo_index
  → dämpat + "Ångrad"-tagg). undo_index läses direkt av App från API:et (toppnivå i
  project state) och skickas till AIPanel — ingen härlett gissning ur can_undo/can_redo
  längre. I Ändringar-läget döljs composer och segmented controlen.
  Pending-bubbla + typindikator medan förfrågan pågår —
  ren text (`string | null`), hänger kvar över spårbyte; härledd ur `disabled` (ingen mode),
  inga state-rensningar i effects.
- Rader: klippblock vid `x = (clip.start + offset)*px` (ingen scroll-subtraktion — scrollen
  ägs av containern). Spårets slut = streckad lodrät linje; BPM-grid som bakgrundsgradienter.
  Markeringar = **genomskinliga rutor över hela radhöjden** (`z-30`, över klippen;
  playhead har `z-40`) — aktiva emerald, inaktiva grå — dra = flytta/resiza (kanter w-2 med
  hover-bakgrund), dubbelklick på en markering = ta bort, klick/Ctrl-klick = aktivera.
  Markördrag använder
  **window-lyssnare** (inte pointer-capture — capture misslyckas tyst med syntetisk CDP-input,
  och drag som lämnar elementet tappar annars kontrollen). MergeDialog behållen.
  **Markeringsläge:** TransportBar-knapp med rutig ikon (streckad ruta — matchar
  markeringarnas utseende) bredvid loop-knappen (`markerMode` i
  App → Timeline; emerald när PÅ). På = klick/dra **var som helst i raden — även över klipp**
  (klippdrag undertrycks i läget) skapar ny markering (live-preview som grön ruta; snap via
  `snapTime`; klick utan drag = 1 s-markering; Escape avbryter). Av = tidigare beteende.
  Markeringar skapas endast i markeringsläget — dubbelklick-skapande på tom yta är borttaget.
  Bredvid knappen sitter formatväljare + "Exportera markeringar" grupperade i en ruta —
  gruppen visas endast när det aktiva spåret har markeringar.
- **ClipBlock.tsx**: färgade block (palett per spår) med vågform inuti — peaks ritas ur
  **källfilen** (`/files/{source_path}`, `_clip_state` skickar `source_path`) via `wavePeaks.ts`
  (delad AudioContext + promise-cache per URL), inte ur mixen. Drag/trim/snap ärvt från den
  gamla ClipLane:n: pointer events, live-preview, en PATCH vid släpp, Escape/utanför = avbryt,
  snap BPM-grid + klippekantar + 0 (tröskel ≈ 35 % av intervallet, kapad vid 12 px).
- **Optimistiska klipp-patches:** `handleClipPatch` i App speglar backendns `patch_clip`
  lokalt (`applyLocalClipPatch`: start/trim/track_id; `start_sec` behålls oförändrat vid
  spårbyte, samma regel som backend) så draget känns direkt; serversvaret ersätter tillståndet,
  vid fel rullas det optimistiska läget tillbaka.
- **Överlappdialog:** när ett *manuellt* klipp hamnar ovanpå andra (efter drag/PATCH eller
  import vid playhead) detekterar `overlappingClipIds` (10 ms-tröskel) överlapp och visar en
  bekräftelsedialog ("Merga till ett klipp" / "Behåll båda") — godkännande kallar
  `merge-clips`. AI:ns `place` mergar tyst i backend istället (ingen dialog).
- Klick väljer klipp (`selectedClipId` i App); EditToolbar skickar `clip_id` med manuella
  operationer när klipp valt; "Dela klipp" splittar vid playhead (global tid − offset);
  "Ta bort klipp" tar bort valt klipp. Markeringsläget växlas i TransportBar (se Rader ovan).
- **Fallgrop (fixad):** `main` måste ha `min-w-0` — annars kan tidslinjens contentbredd
  via flex-row (`min-width:auto`) göra containern bredare, och Timelines ResizeObserver
  mäter den bredare lane:n → feedback-loop där raderna växer okontrollerat (och canvasen
  blir tusentals px => låsning). Canvas i ClipBlock får inte `height:auto` (element med inbyggt 2:1-förhållande
  element med 2:1-inkvadrat) — höjd sätts med calc().
- **Stacking:** TopBar har `relative z-50` (egen stacking context) så projekt-/export-
  dropdowns målas över tidslinjens innehåll (markörer/radlinjal z-30, playhead z-40);
  modulerna (LibraryDialog, MergeDialog, klipp-merge-dialog) ligger i `z-50` över allt
  (lika z-index som TopBar — DOM-ordningen avgör: modulerna målas över headern).

## Export & transport
- Export = mix av alla *hörbara* spår (solo vinner om något är soloat, annars ej mutede) med
  varje spårs volym; källa = spårets `mix.wav`. `mix_export` med `amix=…:normalize=0`;
  längd = max(offset+längd). Inga hörbara spår → 400.
- **Exportera markeringar (klipp):** `POST .../export-selections` med `{intervals, fmt}` ger zip
  med en klippt fil per intervall (spårets lokala tid; spåret rörs inte). Frontend har två
  knappar i gruppen: "Exportera markeringar" skickar de **aktiva** (inaktiverad när inget är
  markerat) och "Exportera alla" skickar alla markeringar oavsett urval.
- Uppspelning: en dold WaveSurfer per spår spelas simultant mot `mix.wav`; seek görs via
  linjal-klick/dra (`seekAll`). Fördröjning per spår via timers + `adelay` i export/merge.
  Loop i TransportBar. Playbäckrate 0.25×–4× via `setPlaybackRate(rate, true)`.
- **Spår utan laddat media hoppas över av transporten:** AudioHost rapporterar laddning via
  `onLoadState` → `loadedIdsRef` i App; `handlePlayPause`/`seekAll` filtrerar på det. Utan
  det utlöser `play()` på en oladdad motor (audio_url null / misslyckad laddning) ett spöke-
  'play' som aldrig rensas (ingen media att pausa/spela klart) → isPlaying fastnar på
  "spelar" och playhead/klockan desynkas.

## WaveSurfer 8 — vad som gäller
- WaveSurfer är numera **dold ljudmotor** (AudioHost, 1 px opacity 0) per spår — ingen
  vågforms-UI per spår (WaveformEditor/TrackLane/ClipLane är raderade). Scroll/zoom/px ägs
  av Timeline; `ws.zoom()`/`getScroll()`/RegionsPlugin används inte längre.
- Transport lyssnar på `timeupdate`/`audioprocess`/`play`/`pause`/`finish`; styrning via
  `play/pause/seekTo/setTime/setVolume/setPlaybackRate(rate, true)`.
- **Cache-bust:** backendns `audio_url` innehåller redan `?v=<filens mtime>` — frontend laddar
  URL:en oförändrat (ingen egen `?v=`-append); reload-effekten nycklas på `audioUrl + duration`.
- Källfilers vågform (inne i klippblocken) hämtas via `/files/{source_path}` (StaticFiles på
  WORKSPACE — även `library/…`) och avkodas klient-side i `wavePeaks.ts`.
- **Master-mätare (BandLab-lik):** `audioMeter.ts` äger en delad AudioContext — varje spårs
  WaveSurfer-mediaelement kopplas in vid första spelningen (då har användaren klickat —
  context kan resume:as) via `ensureTrackConnected`: källa → masterGain → analysator →
  destination. Master-volym/mute är **monitering** (påverkar inte export/render) och sparas
  i localStorage (`ffmpeg-ui-master-volume`/`-muted`) av `MasterMeterWidget` i
  TransportBar: högtalare = tysta allt (dra på stången medan muteat väcker ljudet), stång =
  dragbar volym (handtag = volym, fyllning = live-nivå) + dB-avläsning. Analysatorn
  avmixar stereo till mono — en mätarrad. Nivån läses med `readMasterLevel` i widgetens
  rAF-loop och skrivs direkt till DOM via ref (ingen React-state per rAF); tyst/under
  −50 dB = −∞. Spårens egen volym (mute/solo/slider) gäller före avtagningen, så mätaren
  visar den faktiska uppspelningsnivån.
