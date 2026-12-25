"""Hämtar tal-till-text (Whisper) från ljudgeneratorn (audio_server) via HTTP.

Samma mönster som audio_gen.py: ingen ML på klienten, bara httpx. Mål-URL styrs
av AUDIO_STT_URL; utan den leds URL:en från AUDIO_GEN_URL (samma värd/port) så
att en enda konfiguration räcker. Timeout via AUDIO_STT_TIMEOUT.
"""

import os
from pathlib import Path

try:
    import httpx2 as httpx  # httpx-efterträdaren som starlette 1.x använder — samma API
except ModuleNotFoundError:  # pragma: no cover
    import httpx  # pyright: ignore[reportMissingImports]

DEFAULT_TIMEOUT = 60.0


class AudioSttError(RuntimeError):
    """Nätverksfel eller ogiltigt svar från tal-till-text-tjänsten."""


NOT_CONFIGURED_MSG = (
    "Tal-till-text är inte konfigurerat — det är ett valfritt tillägg. "
    "Sätt AUDIO_STT_URL (eller AUDIO_GEN_URL) till en körbar audio_server "
    "(se audio_server/README.md), t.ex. http://localhost:8001/transcribe."
)


class AudioSttNotConfigured(AudioSttError):
    """Tal-till-text är ett valfritt tillägg och INTE konfigurerat — egen klass
    så att anroparen kan svara 503 (config) i stället för 502 (nätverksfel)."""


def is_configured() -> bool:
    """Sant när AUDIO_STT_URL eller AUDIO_GEN_URL är satt (ingen nätverksprobe)."""
    return bool(
        os.environ.get("AUDIO_STT_URL", "").strip()
        or os.environ.get("AUDIO_GEN_URL", "").strip()
    )


def _url() -> str:
    explicit = os.environ.get("AUDIO_STT_URL", "").strip()
    if explicit:
        return explicit
    gen = os.environ.get("AUDIO_GEN_URL", "").strip()
    if gen:
        base = gen[: -len("/generate")] if gen.endswith("/generate") else gen
        return base.rstrip("/") + "/transcribe"
    raise AudioSttNotConfigured(NOT_CONFIGURED_MSG)


def _timeout() -> httpx.Timeout:
    try:
        total = float(os.environ.get("AUDIO_STT_TIMEOUT", DEFAULT_TIMEOUT))
    except ValueError:
        total = DEFAULT_TIMEOUT
    return httpx.Timeout(total, connect=10.0)


def transcribe(wav_path: Path) -> str:
    """POSTar en 16 kHz mono WAV till ljudgeneratorns /transcribe och returnerar
    texten. Kastar AudioSttError vid nätverksfel eller ogiltigt svar."""
    url = _url()
    try:
        with open(wav_path, "rb") as fh:
            resp = httpx.post(
                url,
                files={"file": ("audio.wav", fh, "audio/wav")},
                timeout=_timeout(),
            )
    except httpx.HTTPError as exc:
        raise AudioSttError(
            f"Kunde inte nå tal-till-text-tjänsten ({url}): {exc}. Kontrollera att "
            "Tailscale-noden är på och att audio_server lyssnar på port 8001."
        ) from exc
    if resp.status_code != 200:
        raise AudioSttError(f"Tal-till-text svarade {resp.status_code}: {resp.text[:200]}")
    try:
        payload = resp.json()
    except ValueError:
        raise AudioSttError("Tal-till-text gav ett svar som inte var JSON.")
    text = payload.get("text") if isinstance(payload, dict) else None
    if not isinstance(text, str):
        raise AudioSttError("Tal-till-text-svaret saknade 'text'-fält.")
    return text.strip()