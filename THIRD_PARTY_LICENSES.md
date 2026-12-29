# Tredjepartslicenser och upphovsrätt

Detta dokument beskriver vad som gäller för programvara och modeller som
**används** av projektet men inte är skrivna av projektets författare.
Det är inte juridisk rådgivning — läs alltid den ursprungliga licenstexten
och modellkortet innan du distribuerar eller använder något kommersiellt.

## Huvudpunkten: ingenting är inbäddat i repot

Repot innehåller **ingen** FFmpeg-binär, inga modellvikter och ingen kod från
Whisper/Stable Audio. Allt hämtas/installeras separat vid körning:

- `ffmpeg`/`ffprobe` installeras av användaren och anropas som processer
  (`backend/ffmpeg_engine.py`, `subprocess`, aldrig länkad kod).
- Stable Audio- och Whisper-vikterna laddas ner från Hugging Face vid första
  start av `audio_server/` (gated för Stable Audio).
- Python- och JavaScript-bibliotek installeras via `pip`/`npm` från de
  respektive `requirements.txt`/`package.json`.

Därför gäller `LICENSE` (MIT) i repots rot **bara för projektets egen kod**
(`backend/`, `frontend/`, `audio_server/server.py`, dokumentation och
skärmdumpar). Den omlicensierar inte något av nedanstående — varje
tredjepartskomponent behåller sin egen licens och upphovsrätt. Om du själv
packar och distribuerar binärer, modellvikter eller en byggd bundle måste du
medfölja respektive licenstekster (se nedan) precis som om du vore
distributör av dem.

## FFmpeg / ffprobe (obligatoriskt, externt verktyg)

- **Licens:** FFmpeg är i grunden under GNU LGPL v2.1 eller senare. Byggs det
  med `--enable-gpl` eller med GPL-bibliotek (t.ex. `libx264`, `libx265`,
  `librubberband`) blir den binära byggen GPL v2 eller senare.
- Detta projekt **länkar inte** mot FFmpeg och distribuerar det inte — det
  anropar bara det binär som redan finns på användarens `PATH`. Den LGPL/GPL-
  skyldigheten fäster på den som distribuerar FFmpeg-byggen, inte på denna
  källkod, men den som installerar ett GPL-bygge (t.ex. Gyan.dev full-build,
  som krävs för `pitch`-effekten via `rubberband`-filtret) accepterar den
  byggens villkor.
- **Att göra:** installera via eget paketverktyg (t.ex. `winget install
  Gyan.FFmpeg`), behåll byggens egna `LICENSE`/`COPYING`-filer, och kontrollera
  med `ffmpeg -version` vilken licens som gäller för just din build. Lägg
  **aldrig** en FFmpeg-binär i repot utan att medfölja dess fullständiga
  licenstekst (och för GPL-byggen källkodsåterkoppling enligt GPL).

Export-codecerna (`libmp3lame`, `libvorbis`, `libopus`, inbyggd `aac` osv.)
tillhör FFmpeg-byggen, inte detta repo.

## Stable Audio Open Small (valfritt ML-tillägg, modell)

- **Licens:** Stability AI Community License — så står det på modellkortet för
  `stabilityai/stable-audio-open-small` på Hugging Face, där modellen är
  **gated**: du måste godkänna villkoren på kortet och logga in med ett
  `HF_TOKEN` innan den laddas ner.
- **Kommersiell användning:** enligt modellkortet ska du hänvisa till
  <https://stability.ai/license> — community-licensen är inte en fri
  kommersiell licens i alla fall. Acceptera inte automatiskt att licensen
  täcker din användning.
- Vikterna ingår inte i repot. Den genererade ljudets rättigheter styrs av
  Stability AIs licens/villkor, inte av detta repos MIT-licens.
- `stable-audio-tools` (Python-biblioteket som kör modellen, installeras via
  `pip`) är separat under **MIT**, © 2023 Stability AI. PyTorch/torchaudio är
  under **BSD-3-Clause**.

## Whisper / faster-whisper (valfritt ML-tillägg, tal → text)

- **Original:** OpenAI Whisper, **MIT**, © 2022 OpenAI.
- **Wrapper som används här:** `faster-whisper` (SYSTRAN), **MIT**,
  © 2023 SYSTRAN — ett CT2-baserat återimplementering, inte OpenAIs kod.
- Vikterna (`small` etc.) hämtas från Hugging Face (`Systran/faster-whisper-*`)
  och är inte med i repot; de omfattas av samma MIT-villkor som Whisper.
  Transkriptionerna är användarens egna inspelningar.

## Övriga direktberoenden (pip / npm)

Dessa installeras från registren och behåller sina licenser; deras
licenstekster följer med paketinstallationen och behöver inte kopieras in
här, men de är inte MIT-licensierade av detta repo:

| Paket | Licens |
|---|---|
| FastAPI, Pydantic, pytest, pytest-xdist | MIT |
| Uvicorn, python-dotenv, httpx2 | BSD-3-Clause |
| OpenAI Python SDK, python-multipart | Apache-2.0 |
| PyTorch, torchaudio, soundfile, numpy | BSD-3-Clause |
| pytorch-lightning, huggingface_hub | Apache-2.0 |
| React, react-dom, Tailwind CSS, Vite, Vitest, @tailwindcss/vite, @vitejs/plugin-react, @types/*, oxlint | MIT |
| wavesurfer.js | BSD-3-Clause |
| TypeScript | Apache-2.0 |

Transitiva beroenden (t.ex. allt i `frontend/package-lock.json`) omfattas av
sina respektive licenser. Vid distribution av en färdig byggd bundle bör
listan genereras om från låsfilerna, t.ex. med `pip-licenses` / ett npm-
licensverktyg, i stället för att lita på tabellen ovan.

## LLM-leverantörer

Projektet anropar bara OpenAI-kompatibla HTTP-API:er med användarens egen
nyckel. Inga LLM-modeller, vikter eller kod ingår i repot, och varje
leverantörs villkor gäller för användarens eget konto.

## Användarens ljud

Ljudfiler som importeras, biblioteket och exporterade filer ägs av den som
laddar upp dem. Projektet ger ingen licens till eller anspråk på användarnas
innehåll — utöver det som sägs ovan om Stable Audio-genererat ljud.
