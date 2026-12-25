# Ljudgenerator (Stable Audio) + tal-till-text (Whisper)

Fristående FastAPI-tjänst som (1) genererar ljud från text med
[stabilityai/stable-audio-open-small](https://huggingface.co/stabilityai/stable-audio-open-small)
och (2) gör om tal till text med [Whisper](https://github.com/SYSTRAN/faster-whisper)
(`faster-whisper`). Körs på en GPU-nod (t.ex. RTX 5090) nådd via Tailscale — klientens
backend har inga ML-beroenden och POSTar hit via `backend/audio_gen.py` / `backend/audio_stt.py`.

**Whisper körs medvetet på CPU (int8)** så att den aldrig delar VRAM med Stable Audio —
båda modellerna kan därmed bo på samma maskin utan minneskonflikt. Men tjänsten
startar inte utan en CUDA-GPU: Stable Audio laddas först, Whisper därefter.

Tjänsten är ett **valfritt tillägg** — se rot-README:n för vad som händer utan
konfiguration.

## Setup (på GPU-noden)

```bash
python3.10 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
pip install torch==2.7.1 torchaudio==2.7.1 --index-url https://download.pytorch.org/whl/cu128
pip install -r requirements.txt
```

Modellen är **gated** på Hugging Face: acceptera villkoren på modellkortet och
logga in med `hf auth login`. Modellen omfattas av **Stability AI Community
License** — inte av repots MIT-licens — och kommersiell användning kräver
kontroll mot <https://stability.ai/license>. Se `../THIRD_PARTY_LICENSES.md`
(Whisper/`faster-whisper` är däremot MIT).

## Kör

```
HF_TOKEN="$(hf auth token)" python -m uvicorn server:app --host <tailscale-ip> --port 8001
```

Bind till nodens Tailscale-IP så tjänsten bara lyssnar på Tailnet. Nås via
`http://<tailscale-ip>:8001`. Miljövariabler:

| Variabel | Default | Betydelse |
|---|---|---|
| `HF_TOKEN` | — | Åtkomst till den gateda Stable Audio-modellen |
| `AUDIO_GEN_MODEL` | `stabilityai/stable-audio-open-small` | Stable Audio-modell-id |
| `AUDIO_STT_MODEL` | `small` | Whisper-modell (`tiny`/`base`/`small`/`medium`) |
| `AUDIO_STT_LANGUAGE` | `sv` | Transkriptionsspråk; tom sträng = auto-detektera |

## Anrop

```
curl -X POST http://<tailscale-ip>:8001/generate `
  -H "Content-Type: application/json" `
  -d "{\"prompt\": \"lo-fi rain loop with distant thunder\", \"duration\": 8}" `
  -o rain.wav
```

Fält: `prompt` (obligatoriskt, max 400 tecken), `duration` (1–11 s, default 8),
`seed` (valfritt frö), `steps` (default 8), `guidance` (default 1.0),
`negative_prompt`. Svaret är en WAV (44100 Hz, PCM 16) direkt i HTTP-svaret.
`GET /health` returnerar status.

## Tal → text (`/transcribe`)

Multipart-uppladdning av en **16 kHz mono WAV** — backendn (`normalize_for_stt` via ffmpeg)
konverterar webm/opus-bloben från webbläsarens MediaRecorder hit — och returnerar
`{"text": …, "language": …}`.

```
curl -X POST http://<tailscale-ip>:8001/transcribe -F "file=@inspelning.wav"
```

Whisper `small` laddas ner från Hugging Face vid första start (~150 MB, **icke-gated** —
ingen `hf auth login` behövs) och cachas sedan lokalt. Om nedladdningen eller laddningen
misslyckas svarar `/transcribe` 503 medan `/generate` fortsätter fungera.

## Klientkoppling

Klientens `backend/audio_gen.py` pekar mot `AUDIO_GEN_URL` (obligatorisk —
utan URL är `generate` avstängt) med timeout `AUDIO_GEN_TIMEOUT`
(default 180 s). AI:ns `generate`-action i EditPlan matas via `/api/projects/{pid}/prompt`.

Tal-till-text: `backend/audio_stt.py` pekar mot `AUDIO_STT_URL`; utan den leds URL:en
från `AUDIO_GEN_URL` (samma värd/port + `/transcribe`) med timeout `AUDIO_STT_TIMEOUT`
(default 60 s). Därför: bara `AUDIO_STT_URL` = Whisper utan `generate`; bara
`AUDIO_GEN_URL` = båda. Exponeras mot UI:t via `POST /api/transcribe` (mikrofonknappen
i AI-panelens composer).
