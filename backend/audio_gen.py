"""Hämtar AI-genererat ljud från den fristående ljudgeneratorn (audio_server) via HTTP.

Tunga ML-beroenden (torch/stable-audio-tools) finns aldrig i klienten — bara HTTP
(httpx2, med httpx-fallback). URL och timeout styrs av miljövariablerna AUDIO_GEN_URL / AUDIO_GEN_TIMEOUT.
"""

import os
import subprocess
import tempfile
from pathlib import Path

try:
    import httpx2 as httpx  # httpx-efterträdaren som starlette 1.x använder — samma API
except ModuleNotFoundError:  # pragma: no cover
    import httpx  # pyright: ignore[reportMissingImports]

from ffmpeg_engine import normalize_import

DEFAULT_TIMEOUT = 180.0
MAX_DURATION = 11.0  # Stable Audio klarar ~12 s; 11 s ger marginal


class AudioGenError(RuntimeError):
    """Nätverksfel eller ogiltigt svar från ljudgeneratorn."""


NOT_CONFIGURED_MSG = (
    "Ljudgeneratorn är inte konfigurerad — det är ett valfritt tillägg. "
    "Sätt AUDIO_GEN_URL till en körbar audio_server (se audio_server/README.md), "
    "t.ex. http://localhost:8001/generate."
)


class AudioGenNotConfigured(AudioGenError):
    """Ljudgeneratorn är ett valfritt tillägg och INTE konfigurerad — egen klass
    så att anroparen kan svara 503 (config) i stället för 502 (nätverksfel)."""


def is_configured() -> bool:
    """Sant när AUDIO_GEN_URL pekar på en ljudgenerator (ingen nätverksprobe)."""
    return bool(os.environ.get("AUDIO_GEN_URL", "").strip())


def _url() -> str:
    url = os.environ.get("AUDIO_GEN_URL", "").strip()
    if not url:
        raise AudioGenNotConfigured(NOT_CONFIGURED_MSG)
    return url


def _timeout() -> httpx.Timeout:
    try:
        total = float(os.environ.get("AUDIO_GEN_TIMEOUT", DEFAULT_TIMEOUT))
    except ValueError:
        total = DEFAULT_TIMEOUT
    return httpx.Timeout(total, connect=10.0)


def generate_wav(prompt: str, duration: float, dest: Path, seed: int | None = None) -> float:
    """POSTar en genereringsförfrågan till ljudgeneratorn och sparar svaret som
    44100 Hz stereo PCM16 i dest (via normalize_import). Returnerar klippets längd.

    Kastar AudioGenError vid nätverksfel eller ogiltigt svar — EditPlan-tillämpningen
    är atomär, så hela planen rullas tillbaka när felet propageras.
    """
    duration = min(max(duration, 1.0), MAX_DURATION)
    url = _url()
    try:
        resp = httpx.post(url, json={"prompt": prompt, "duration": duration, "seed": seed},
                          timeout=_timeout())
    except httpx.HTTPError as exc:
        raise AudioGenError(
            f"Kunde inte nå ljudgeneratorn ({url}): {exc}. Kontrollera att "
            "Tailscale-noden är på och att audio_server lyssnar på port 8001."
        ) from exc
    if resp.status_code != 200:
        raise AudioGenError(f"Ljudgeneratorn svarade {resp.status_code}: {resp.text[:200]}")
    if not resp.content:
        raise AudioGenError("Ljudgeneratorn gav tomt svar.")
    with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as tmp:
        tmp.write(resp.content)
        tmp_path = Path(tmp.name)
    try:
        return normalize_import(tmp_path, dest)
    except subprocess.CalledProcessError as exc:
        raise AudioGenError("Det genererade ljudet kunde inte läsas/normaliseras (ffmpeg).") from exc
    finally:
        tmp_path.unlink(missing_ok=True)