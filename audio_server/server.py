"""Fristående ljudgenerator (Stable Audio Open) — körs på GPU-noden, aldrig på klientmaskinen.

Klientens backend (backend/audio_gen.py) POSTar hit med JSON och får tillbaka en
färdig WAV. Tunga ML-beroenden (torch/stable-audio-tools) finns bara här.

Kör (på GPU-noden, bakom Tailscale):
    HF_TOKEN="$(hf auth token)" .venv/bin/python -m uvicorn server:app --host <tailscale-ip> --port 8001

Modellen är gated på HuggingFace — acceptera licensen på modellkortet och logga in
med `hf auth login` innan servern startas.

Beroenden (torch/stable-audio-tools/soundfile) finns bara i GPU-nodens miljö, inte här på
klientmaskinen — saknade imports är därför förväntade.
"""

# pyright: reportMissingImports=false

import io
import os
import tempfile
import threading
import traceback
from contextlib import asynccontextmanager

import soundfile as sf
import torch
from fastapi import FastAPI, File, HTTPException, UploadFile
from fastapi.responses import Response
from faster_whisper import WhisperModel
from huggingface_hub import get_token
from pydantic import BaseModel, Field
from stable_audio_tools import get_pretrained_model
from stable_audio_tools.inference.generation import generate_diffusion_cond

MODEL_ID = os.environ.get("AUDIO_GEN_MODEL", "stabilityai/stable-audio-open-small")
DEFAULT_STEPS = 8  # få steg räcker för Small-modellen; åsidosätt per request om kvaliteten kräver det
DEFAULT_GUIDANCE = 1.0
MAX_DURATION_S = 11.0  # modellen genererar upp till ungefär 11 sekunder

# Tal-till-text (Whisper) körs på CPU — se lifespan. 'sv' ger bäst svensk precision;
# tom sträng (AUDIO_STT_LANGUAGE="") aktiverar auto-detektering av språk.
STT_MODEL = os.environ.get("AUDIO_STT_MODEL", "small")
STT_LANGUAGE = os.environ.get("AUDIO_STT_LANGUAGE", "sv")

_pipe = None
_model_config: dict | None = None
_lock = threading.Lock()  # GPU:n gör bara ett anrop i taget
_whisper = None
_whisper_lock = threading.Lock()  # egen lås — Whisper körs på CPU, inte på GPU:n


@asynccontextmanager
async def lifespan(app: FastAPI):
    global _pipe, _model_config, _whisper
    if not (os.environ.get("HF_TOKEN") or get_token()):
        print("Varning: HF_TOKEN saknas — en gated modell nekas nedladdning.")
    if not torch.cuda.is_available():
        raise RuntimeError("CUDA finns inte — tjänsten behöver en GPU (torch med CUDA-build).")
    print(f"Laddar {MODEL_ID} …")
    # Stable Audio checkpoints use Stable Audio Tools format, not a Diffusers pipeline.
    _pipe, _model_config = get_pretrained_model(MODEL_ID)
    _pipe = _pipe.to("cuda").to(torch.float16).eval().requires_grad_(False)
    print("Modell klar — redo för anrop.")
    # Whisper (tal-till-text) laddas på CPU (int8) så att den aldrig delar VRAM med
    # Stable Audio — båda modellerna kan då bo på samma maskin utan minneskonflikt.
    # Om laddningen misslyckas blockeras inte /generate; /transcribe svarar 503.
    try:
        print(f"Laddar Whisper ({STT_MODEL}, cpu/int8) …")
        _whisper = WhisperModel(STT_MODEL, device="cpu", compute_type="int8")
        print("Whisper klar — redo för anrop.")
    except Exception:
        traceback.print_exc()
        _whisper = None
        print("Varning: kunde inte ladda Whisper — /transcribe svarar 503.")
    yield
    _pipe = None
    _model_config = None
    _whisper = None


app = FastAPI(title="Ljudgenerator (Stable Audio)", lifespan=lifespan)


class GenerateRequest(BaseModel):
    prompt: str = Field(..., min_length=1, max_length=400)
    duration: float = Field(8.0, ge=1.0, le=MAX_DURATION_S, description="Längd i sekunder")
    seed: int | None = Field(None, description="Frö för reproducerbar generering")
    steps: int | None = Field(None, ge=1, le=200,
                              description=f"Override for num_inference_steps (default {DEFAULT_STEPS})")
    guidance: float | None = Field(None, ge=0.0, le=20.0,
                                   description=f"Override for guidance_scale (default {DEFAULT_GUIDANCE})")
    negative_prompt: str | None = None


@app.get("/health")
def health() -> dict:
    return {"status": "ok", "model": MODEL_ID, "loaded": _pipe is not None}


def _fail(exc: Exception, context: str) -> HTTPException:
    """Skriver hela tracebacken till nodens terminal (stderr) och returnerar 500 med
    undantagets typ + meddelande — annars blir alla icke-RuntimeError ett generiskt
    'Internal Server Error' som omöjligt går att felsöka på distans. Klienten
    (backend/audio_gen.py) visar de första ~200 tecknen av svaret, så detail hålls kort."""
    traceback.print_exc()
    return HTTPException(500, f"{context}: {type(exc).__name__}: {exc}"[:160])


@app.post("/generate")
def generate(req: GenerateRequest) -> Response:
    if _pipe is None or _model_config is None:
        raise HTTPException(503, "Modellen är inte laddad ännu.")
    guidance = DEFAULT_GUIDANCE if req.guidance is None else req.guidance
    try:
        with _lock:
            audio = generate_diffusion_cond(
                _pipe,
                steps=req.steps or DEFAULT_STEPS,
                cfg_scale=guidance,
                conditioning=[{
                    "prompt": req.prompt,
                    "seconds_start": 0,
                    "seconds_total": req.duration,
                }],
                negative_conditioning=([{
                    "prompt": req.negative_prompt,
                    "seconds_start": 0,
                    "seconds_total": req.duration,
                }] if req.negative_prompt else None),
                sample_size=int(req.duration * _model_config["sample_rate"]),
                seed=req.seed if req.seed is not None else -1,
                device="cuda",
                sampler_type="pingpong",
            )
    except Exception as exc:  # RuntimeError (inkl. cuda OOM) omfattas — alla undantag ska bli synliga
        raise _fail(exc, "Genereringen misslyckades") from exc
    try:
        wav = audio.squeeze(0).transpose(0, 1).detach().cpu().float()
        peak = wav.abs().max()
        if peak > 0:
            wav = wav / peak
        wav = wav.clamp(-1, 1)
        buf = io.BytesIO()
        # format="WAV" krävs: en BytesIO har inget filnamn att gissa containerformat av
        sf.write(buf, wav.numpy(), _model_config["sample_rate"], format="WAV", subtype="PCM_16")
    except Exception as exc:
        raise _fail(exc, "Kunde inte koda ljudet till WAV") from exc
    return Response(content=buf.getvalue(), media_type="audio/wav")


@app.post("/transcribe")
async def transcribe(file: UploadFile = File(...)) -> dict:
    """Tal-till-text: tar emot en 16 kHz mono WAV (konverterad av backendn), kör
    Whisper på CPU och returnerar {text, language}. Språket styrs av
    AUDIO_STT_LANGUAGE (default 'sv'; tom sträng = auto-detektera)."""
    if _whisper is None:
        raise HTTPException(503, "Whisper-modellen är inte laddad ännu.")
    data = await file.read()
    if not data:
        raise HTTPException(400, "Tom ljudfil.")
    with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as tmp:
        tmp.write(data)
        tmp_path = tmp.name
    try:
        arr, _ = sf.read(tmp_path, dtype="float32")
        if arr.ndim > 1:  # extra mono-säkerhet — backendn konverterar redan till mono
            arr = arr.mean(axis=1)
        with _whisper_lock:
            # condition_on_previous_text=False + VAD hindrar Whisper från att fastna
            # i upprepande loopar och hallucinera på korta/tysta inspelningar
            # ("Ja. Ja. Ja …"). onnxruntime (VAD) följer med faster-whisper.
            segments, info = _whisper.transcribe(
                arr,
                language=STT_LANGUAGE or None,
                condition_on_previous_text=False,
                vad_filter=True,
            )
        text = "".join(seg.text for seg in segments).strip()
        return {"text": text, "language": info.language}
    except Exception as exc:
        raise _fail(exc, "Transkriptionen misslyckades") from exc
    finally:
        os.unlink(tmp_path)
