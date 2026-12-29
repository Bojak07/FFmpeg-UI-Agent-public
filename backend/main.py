"""FastAPI-backend för den AI-drivena ljudredigeraren (Stadie 3 — klippmodell).

Ett spår innehåller N klipp (referens till en ljudfil + placering i spårets lokala
tid). Spårets ljudfil är en renderad blandning (mix.wav) som renderas om vid varje
ändring. Ångra/gör om är projektnivå med snapshots i undo_steps.json.
"""

import copy
import io
import json
import logging
import os
import re
import shutil
import subprocess
import tempfile
import time
import uuid
import zipfile
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal

from dotenv import load_dotenv

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from openai import (
    APIConnectionError,
    APITimeoutError,
    APIStatusError,
    OpenAI,
    OpenAIError,
)
from openai.types.chat import ChatCompletionMessageParam
from pydantic import BaseModel, Field, ValidationError

import audio_gen
import audio_stt
import library_jobs
import storage
from ffmpeg_engine import (
    EditOperation,
    EditPlan,
    ExportFormat,
    FFmpegMissingError,
    apply_edit_plan,
    export_audio,
    get_audio_duration,
    measure_track_levels,
    mix_export,
    normalize_for_stt,
    normalize_import,
    render_track_mix,
    trim_clip,
)

# httpx används för att prox:a leverantörens modellista (/api/llm/models).
try:
    import httpx2 as httpx  # httpx-efterträdaren som starlette 1.x använder — samma API
except ModuleNotFoundError:  # pragma: no cover
    import httpx  # pyright: ignore[reportMissingImports]

# Lokal .env (t.ex. LLM_BASE_URL/LLM_API_KEY) — no-op om filen saknas;
# redan satta miljövariabler sätts aldrig om.
load_dotenv(Path(__file__).resolve().parent / ".env")

WORKSPACE = Path("workspace")
WORKSPACE.mkdir(exist_ok=True)
# Globalt ljudbibliotek: filer väljs en gång och kan sedan återanvändas i alla projekt.
LIBRARY_DIR = WORKSPACE / "library"
LIBRARY_MAX_FILE_BYTES = 50 * 1024 * 1024

MAX_TRACKS = 10

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    yield


app = FastAPI(title="AI Audio Editor API", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)
app.mount("/files", StaticFiles(directory=str(WORKSPACE)), name="files")


@app.exception_handler(FFmpegMissingError)
async def ffmpeg_missing_handler(request: Request, exc: FFmpegMissingError):
    """Saknas ffmpeg/ffprobe blir ett läsbart 503 i stället för ett kryptiskt 500."""
    logger.error("ffmpeg/ffprobe saknas i PATH: %s", exc)
    return JSONResponse(status_code=503, content={"detail": str(exc)})


# In-memory projektcache: {"name": str, "tracks": [track, ...], "history": [...], "undo_index": int}
# track = {"id", "dir", "offset", "muted", "solo", "volume", "source_name", "clips": [clip, ...]}
# clip  = {"id", "track_id", "position", "source_path", "source_name", "start_sec",
#          "trim_in", "trim_out", "gain_db", "fade_type", "fade_sec", "duration"}
# history = [{"summary": str, "track_ids": [str, ...]}, ...]; undo_index = senaste tillämpade steget (-1 = ingen).
projects: dict[str, dict] = {}


class SelectionInterval(BaseModel):
    start: float
    end: float


class PromptRequest(BaseModel):
    prompt: str
    # Aktivt spår i UI:t — standardmål för operationer utan track_id (chatten är global)
    track_id: str | None = None
    selection_start: float | None = None
    selection_end: float | None = None
    # Alla markeringar som finns i vågformen (numreras i systemprompten så att
    # användaren kan hänvisa till "markering 1/2/…" utan att namnge tider).
    selections: list[SelectionInterval] = []
    # De markeringar användaren aktivt valt (Ctrl/CMD-klick); dessa gäller som
    # standard när prompten inte refererar till specifika markeringar.
    active: list[SelectionInterval] = []


class BrainstormRequest(BaseModel):
    prompt: str


class MergeRequest(BaseModel):
    track_ids: list[str] = Field(..., min_length=2)


class ExportSelectionsRequest(BaseModel):
    intervals: list[SelectionInterval] = Field(..., min_length=1)
    fmt: ExportFormat = "wav"


class ClipPatch(BaseModel):
    # Ingen ge=0 här: drag till början kan ge ett negativt flytpunktstal (-1e-9) som
    # ska klampas till 0 i endpointen (max(0.0, …)), inte avvisas med 422.
    start_sec: float | None = None
    track_id: str | None = None
    trim_in: float | None = Field(None, ge=0)
    trim_out: float | None = Field(None, ge=0)
    gain_db: float | None = Field(None, ge=-30, le=30)
    fade_type: Literal["in", "out"] | None = None
    fade_sec: float | None = Field(None, ge=0)


class SplitRequest(BaseModel):
    at_sec: float = Field(..., ge=0)


class MergeClipsRequest(BaseModel):
    clip_ids: list[str]


class LibraryClipRequest(BaseModel):
    lib_id: str
    start_sec: float = Field(0.0, ge=0)


class LibraryConvertRequest(BaseModel):
    format: ExportFormat
    lib_ids: list[str] | None = None
    folder: str | None = None


class LibraryEffectsRequest(BaseModel):
    operations: list[EditOperation] = Field(..., min_length=1)
    format: ExportFormat | Literal["original"] = "wav"
    lib_ids: list[str] | None = None
    folder: str | None = None


class MixerPatch(BaseModel):
    muted: bool | None = None
    solo: bool | None = None
    volume: float | None = Field(None, ge=0.0, le=1.0)
    # Fördröjning (sekunder) är inte mixerläge men delar PATCH-endpointen
    offset: float | None = Field(None, ge=0.0)


class RenameRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=80)


class DuplicateRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=80)


# Exempelplan som visas i systemprompten så att modellen känner till EditPlans form.
ExamplePlan = {
    "summary": "Kort svensk förklaring i dåtid av vad som utförts",
    "operations": [
        {"action": "volume", "clip_id": None, "start_sec": 0.0, "end_sec": 1.0,
         "gain_db": -3.0, "fade_type": None, "duration_sec": None,
         "speed_factor": None, "pitch_semitones": None, "echo_delay_ms": None,
         "modulation_type": None, "crush_bits": None, "stereo_factor": None,
         "channel_mode": None, "channel_index": None, "track_ids": None,
         "lib_id": None, "target_format": "mp3", "lib_ids": None, "folder": None,
         "gen_prompt": None, "track_id": None}
    ],
}

# Actions som processrenderar klippets region till en ny fil (ffmpeg-filter).
_PROCESS_RENDER_ACTIONS = frozenset({
    "speed", "voice_enhance", "remove_silence", "normalize",
    "pitch", "reverse", "echo", "modulation", "distortion",
    "stereo_width", "denoise", "deesser", "declick", "channel",
})


# Fraser som tydligt ber om att ändringen ska gälla hela klippet — då ska
# säkerhetsnätet i _scope_volume_ops inte ingripa.
_WHOLE_CLIP_HINTS = ("hela", "allt", "överallt", "globalt")

# Explicita hänvisningar till markeringar — då litar vi på modellens egna
# start_sec/end_sec istället för säkerhetsnätet.
_MARKER_REF_RE = re.compile(
    r"markering\s*\d|alla markering|den första|den andra|den sista"
    r"|första markeringen|sista markeringen",
    re.IGNORECASE,
)


# ── Hjälpare: spår, klipp, state, persistens ─────────────────────────────────

def _new_track(directory: str) -> dict:
    return {
        "id": f"tr_{uuid.uuid4().hex[:8]}",
        "dir": directory,
        "offset": 0.0,
        "muted": False,
        "solo": False,
        "volume": 1.0,
        "source_name": "",
        "clips": [],
    }


def _new_clip(
    source_path: str,
    source_name: str,
    start_sec: float,
    duration: float,
    track_id: str,
    position: int,
) -> dict:
    return {
        "id": f"cl_{uuid.uuid4().hex[:8]}",
        "track_id": track_id,
        "position": position,
        "source_path": source_path,
        "source_name": source_name,
        "start_sec": max(0.0, start_sec),
        "trim_in": 0.0,
        "trim_out": 0.0,
        "gain_db": None,
        "fade_type": None,
        "fade_sec": None,
        "duration": max(0.0, duration),
    }


def _track_dir(project_id: str, track: dict) -> Path:
    if track["dir"]:
        return WORKSPACE / project_id / track["dir"]
    return WORKSPACE / project_id


def _clip_source_abs(clip: dict) -> Path:
    rel = clip["source_path"]
    # Biblioteksfiler löses via LIBRARY_DIR (samma plats som WORKSPACE/library i
    # produktion, men test kan isolera biblioteket med en enda patch)
    if rel.startswith("library/"):
        return LIBRARY_DIR / rel[len("library/"):]
    return WORKSPACE / rel


def _clip_trim_end(clip: dict) -> float:
    """Källans sluttid för klippet: trim_out om satt, annars källans längd."""
    if clip.get("trim_out") and clip["trim_out"] > 0:
        return min(clip["trim_out"], get_audio_duration(_clip_source_abs(clip)))
    return get_audio_duration(_clip_source_abs(clip))


def _refresh_clip(clip: dict) -> None:
    """Uppdaterar klippets lagrade längd utifrån trim och källfil."""
    clip["duration"] = max(0.0, _clip_trim_end(clip) - max(0.0, clip.get("trim_in") or 0.0))


def _renumber(track: dict) -> None:
    for i, c in enumerate(track["clips"]):
        c["position"] = i
        c["track_id"] = track["id"]


def _overlap_groups(clips: list[dict]) -> list[list[dict]]:
    """Grupperar klipp vars tidsinterval överlappar varandra (kedjeöverlappning:
    A överlappar B, B överlappar C → en grupp)."""
    ordered = sorted(clips, key=lambda c: (c["start_sec"], c.get("position", 0)))
    groups: list[list[dict]] = []
    ends: list[float] = []
    for c in ordered:
        cs = c["start_sec"]
        if groups and cs < ends[-1] - 1e-6:
            groups[-1].append(c)
            ends[-1] = max(ends[-1], cs + c["duration"])
        else:
            groups.append([c])
            ends.append(cs + c["duration"])
    return groups


def _merge_clips_into_one(project_id: str, track: dict, clips: list[dict]) -> dict:
    """Slår ihop klipp till ett: klippens ljud — trim/gain/fade bevarat, förskjutet
    relativt gruppens början — renderas till en ny källfil som ersätter klippen."""
    start = min(c["start_sec"] for c in clips)
    pseudo = [
        {
            "source_path": str(_clip_source_abs(c)),
            "start_sec": max(0.0, c["start_sec"] - start),
            "trim_in": c.get("trim_in") or 0.0,
            "trim_out": c.get("trim_out") or 0.0,
            "gain_db": c.get("gain_db"),
            "fade_type": c.get("fade_type"),
            "fade_sec": c.get("fade_sec") or 0.0,
        }
        for c in clips
    ]
    tdir = _track_dir(project_id, track)
    tdir.mkdir(parents=True, exist_ok=True)
    dst = tdir / f"clip_{uuid.uuid4().hex[:8]}.wav"
    length = render_track_mix(pseudo, dst)
    rel = (f"{project_id}/{track['dir']}/{dst.name}" if track["dir"]
           else f"{project_id}/{dst.name}")
    name = " + ".join(dict.fromkeys(c["source_name"] for c in clips))
    for c in clips:
        track["clips"].remove(c)
    merged = _new_clip(rel, name, start, length, track["id"], 0)
    track["clips"].append(merged)
    _renumber(track)
    _refresh_clip(merged)
    return merged


def _track_duration(track: dict) -> float:
    return max((c["start_sec"] + c["duration"] for c in track["clips"]), default=0.0)


def _track_mix(project_id: str, track: dict) -> Path | None:
    """Spårets renderade blandning, None om spåret saknar klipp/renderfil."""
    if not track["clips"]:
        return None
    mix = _track_dir(project_id, track) / "mix.wav"
    return mix if mix.exists() else None


def _render_track(project_id: str, track: dict) -> None:
    tdir = _track_dir(project_id, track)
    tdir.mkdir(parents=True, exist_ok=True)
    mix = tdir / "mix.wav"
    if not track["clips"]:
        mix.unlink(missing_ok=True)
        return
    clips = [{**c, "source_path": str(_clip_source_abs(c))} for c in track["clips"]]
    render_track_mix(clips, mix)


def _audio_url(project_id: str, track: dict) -> str | None:
    mix = _track_mix(project_id, track)
    if mix is None:
        return None
    parts = [project_id]
    if track["dir"]:
        parts.append(track["dir"])
    parts.append("mix.wav")
    # Cache-bust på filens mtime — samma ?v=-regel som för versionsfilerna
    return "/files/" + "/".join(parts) + f"?v={int(mix.stat().st_mtime)}"


def _clip_state(clip: dict) -> dict:
    return {
        "id": clip["id"],
        "track_id": clip["track_id"],
        "name": clip["source_name"],
        # Workspace-relativ sökväg — frontendn ritar vågform ur källfilen (/files/…)
        "source_path": clip["source_path"],
        "start": clip["start_sec"],
        "trim_in": clip.get("trim_in") or 0.0,
        "trim_out": clip.get("trim_out") or 0.0,
        "duration": clip["duration"],
        "gain_db": clip.get("gain_db"),
        "fade_type": clip.get("fade_type"),
        "fade_sec": clip.get("fade_sec"),
    }


def _track_state(project_id: str, position: int, track: dict, proj: dict) -> dict:
    return {
        "id": track["id"],
        "name": f"Spår {position + 1}",
        "source_name": track.get("source_name", ""),
        "offset": float(track.get("offset", 0.0)),
        "can_undo": proj["undo_index"] >= 0,
        "can_redo": proj["undo_index"] + 1 < len(proj["history"]),
        "duration": _track_duration(track),
        "audio_url": _audio_url(project_id, track),
        "clips": [_clip_state(c) for c in track["clips"]],
        "muted": track["muted"],
        "solo": track["solo"],
        "volume": track["volume"],
    }


def _state_response(project_id: str) -> dict:
    proj = projects[project_id]
    return {
        "project_id": project_id,
        "name": proj["name"],
        # Senaste tillämpade steget i history (-1 = inget) — en gemensam
        # position som annars får gissas ur can_undo/can_redo (tvetydigt när
        # båda är sanna, dvs. efter en ångra).
        "undo_index": proj["undo_index"],
        "tracks": [_track_state(project_id, i, t, proj) for i, t in enumerate(proj["tracks"])],
        # Global chatt: hela historiken (alla spår) + brainstorm-loggen
        "history": [
            {"summary": h["summary"], "prompt": h.get("prompt"), "ts": h.get("ts")}
            for h in proj["history"]
        ],
        "chat": proj.get("chat", []),
    }


def _persist(project_id: str) -> None:
    """Skriv historik/ångra till disk + spegla struktur och klipp till DB:n."""
    proj = projects[project_id]
    root = WORKSPACE / project_id
    root.mkdir(parents=True, exist_ok=True)
    (root / "history.json").write_text(
        json.dumps(
            {
                "history": proj["history"],
                "undo_index": proj["undo_index"],
                "chat": proj.get("chat", []),
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    storage.upsert_project(project_id, proj["name"])
    storage.replace_tracks(
        project_id,
        [
            {
                "id": t["id"],
                "position": i,
                "dir": t["dir"],
                "muted": t["muted"],
                "solo": t["solo"],
                "volume": t["volume"],
                "source_name": t.get("source_name", ""),
                "offset": t.get("offset", 0.0),
            }
            for i, t in enumerate(proj["tracks"])
        ],
    )
    flat: list[dict] = []
    for t in proj["tracks"]:
        for c in t["clips"]:
            flat.append(c)
    storage.replace_clips(project_id, flat)


# ── Ångra/gör om (projektnivå) ───────────────────────────────────────────────

def _undo_steps_path(project_id: str) -> Path:
    return WORKSPACE / project_id / "undo_steps.json"


def _load_undo_steps(project_id: str) -> dict[str, dict]:
    f = _undo_steps_path(project_id)
    if not f.exists():
        return {}
    try:
        data = json.loads(f.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return {}
    return data if isinstance(data, dict) else {}


def _snapshot(proj: dict) -> dict:
    """Fullständigt arrangemangstillstånd före ett steg (spår + klipp + mixer)."""
    keys = ("id", "dir", "offset", "muted", "solo", "volume", "source_name", "clips")
    return {"tracks": [{k: copy.deepcopy(t[k]) for k in keys} for t in proj["tracks"]]}


def _apply_snapshot(proj: dict, snap: dict) -> None:
    proj["tracks"] = [{k: copy.deepcopy(t[k]) for k in t} for t in snap["tracks"]]


def _record_step(
    project_id: str,
    summary: str,
    track_ids: list[str],
    pre: dict,
    prompt: str | None = None,
) -> None:
    """Registrerar ett steg: snapshot FÖRE (pre, fångad av anroparen innan mutation)
    och snapshot EFTER steget. pre/post per index gör att både ångra och gör om
    även för det sista steget har något att tillämpa.
    Registreras ett steg efter ångra kasseras redo-grenen: historiken klips till
    undo_index+1 innan det nya steget läggs till, och de föräldralösa pre/post-
    snapshots tas bort — ångra kan aldrig hoppa in i en övergiven gren."""
    proj = projects[project_id]
    f = _undo_steps_path(project_id)
    data = _load_undo_steps(project_id)
    # Redo-grenen efter undo_index: klipp den och ta bort dess snapshots.
    cut = proj["undo_index"] + 1
    if cut < len(proj["history"]):
        for i in range(cut, len(proj["history"])):
            data.pop(f"pre:{i}", None)
            data.pop(f"post:{i}", None)
        del proj["history"][cut:]
    s = len(proj["history"])
    data[f"pre:{s}"] = pre
    data[f"post:{s}"] = _snapshot(proj)
    f.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    entry: dict = {
        "summary": summary,
        "track_ids": list(dict.fromkeys(track_ids)),
        "ts": time.time(),
    }
    if prompt:
        entry["prompt"] = prompt
    proj["history"].append(entry)
    proj["undo_index"] = s


def _project_name_from_filename(filename: str | None) -> str:
    stem = re.sub(r"\s+", " ", Path(filename or "").stem).strip()
    return stem[:80] or "Nytt projekt"


def _recover_project(project_id: str) -> dict | None:
    """Återskapar ett projekt efter t.ex. --reload: DB + undo-filer på disk."""
    row = storage.get_project(project_id)
    if row is None:
        return None
    tracks = storage.get_tracks(project_id)
    if not tracks:
        return None
    by_track: dict[str, list[dict]] = {}
    for c in storage.get_clips(project_id):
        by_track.setdefault(c["track_id"], []).append(c)
    for t in tracks:
        t["clips"] = by_track.get(t["id"], [])
    history: list[dict] = []
    chat: list[dict] = []
    undo_index = -1
    hf = WORKSPACE / project_id / "history.json"
    if hf.is_file():
        try:
            d = json.loads(hf.read_text(encoding="utf-8"))
            if isinstance(d.get("history"), list):
                history = [h for h in d["history"] if isinstance(h, dict) and "summary" in h]
            if isinstance(d.get("chat"), list):
                # track_id krävs inte längre — brainstorm-poster är globala från och med Stadie 3
                chat = [
                    m for m in d["chat"]
                    if isinstance(m, dict) and {"prompt", "reply"} <= m.keys()
                ]
            if isinstance(d.get("undo_index"), int):
                undo_index = d["undo_index"]
        except (json.JSONDecodeError, OSError):
            pass
    undo_index = max(-1, min(undo_index, len(history) - 1))
    proj = {
        "name": row["name"],
        "tracks": tracks,
        "history": history,
        "undo_index": undo_index,
        "chat": chat,
    }
    projects[project_id] = proj
    return proj


def _require_project(project_id: str) -> dict:
    proj = projects.get(project_id)
    if proj is None:
        proj = _recover_project(project_id)
    if proj is None:
        raise HTTPException(404, "Projektet hittades inte")
    return proj


def _require_track(proj: dict, track_id: str) -> tuple[int, dict]:
    for i, t in enumerate(proj["tracks"]):
        if t["id"] == track_id:
            return i, t
    raise HTTPException(404, "Spåret hittades inte")


def _find_clip(proj: dict, clip_id: str) -> tuple[dict, dict]:
    for t in proj["tracks"]:
        for c in t["clips"]:
            if c["id"] == clip_id:
                return t, c
    raise HTTPException(404, "Klippet hittades inte")


# ── AI-hjälpare ───────────────────────────────────────────────────────────────

def _scope_volume_ops(plan: EditPlan, req: "PromptRequest") -> None:
    """Säkerhetsnät: med markeringar och ingen explicit hänvisning till
    specifika markeringar ska volymändringar gälla de AKTIVA markeringarna
    (Audacity-lik semantik). En volym-operation expanderas till en operation
    per aktivt intervall. Hel-klipp-text och explicita markeringhänvisningar
    lämnar modellens plan orörd.
    """
    has_selection = bool(req.selections) or (
        req.selection_start is not None and req.selection_end is not None)
    if not has_selection:
        return
    prompt_lower = req.prompt.lower()
    if any(h in prompt_lower for h in _WHOLE_CLIP_HINTS) or _MARKER_REF_RE.search(prompt_lower):
        return
    if req.active:
        active = [(s.start, s.end) for s in req.active]
    elif req.selection_start is not None and req.selection_end is not None:
        active = [(req.selection_start, req.selection_end)]
    else:
        active = [(s.start, s.end) for s in req.selections]
    volume_ops = [op for op in plan.operations if op.action == "volume"]
    if len(volume_ops) != 1:
        return  # tvetydigt (t.ex. flera gain-värden) — låt modellens plan stå
    target = volume_ops[0]
    new_ops: list[EditOperation] = []
    for op in plan.operations:
        if op is target:
            new_ops.extend(
                target.model_copy(update={"start_sec": s, "end_sec": e})
                for s, e in active
            )
        else:
            new_ops.append(op)
    plan.operations = new_ops


_JSON_RETRY_INSTRUCTION = (
    "Ditt svar kunde inte tolkas som en EditPlan. Svara nu ENDAST med ett JSON-objekt "
    "enligt formatet ovan — ingen prose, ingen förklaring, inga code fences."
)


def _extract_json_object(text: str) -> str | None:
    """Plockar ut det första balanserade {…}-objektet ur text — små modeller
   ibland blandar in prose ('Här är planen: …') eller efterkommentarer runt JSON:en.
    Strängar och escapade citationstecken följs så att klammer inuti strängen
    inte räknas som objektgränser."""
    start = text.find("{")
    if start < 0:
        return None
    depth = 0
    in_str = False
    esc = False
    for i in range(start, len(text)):
        ch = text[i]
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return text[start : i + 1]
    return None


def _parse_plan(raw: str) -> EditPlan:
    """Tolkar modellens svar till en EditPlan. Modellerna ibland blandar in code fences
    eller prose runt JSON:en — det första balanserade {…}-objektet extraheras
    då. Tomt svar och otolkbart svar får respektive tydliga felmeddelanden
    (råsvaret fogas in i felet så att det går att felsöka utan modell-loggar)."""
    text = raw.strip()
    if text.startswith("```"):
        text = text.strip("`")
        if text.startswith("json"):
            text = text[len("json"):]
    candidates = [text]
    extracted = _extract_json_object(text)
    if extracted is not None and extracted != text:
        candidates.append(extracted)
    last_exc: json.JSONDecodeError | ValidationError | None = None
    for candidate in candidates:
        try:
            return EditPlan.model_validate(json.loads(candidate))
        except (json.JSONDecodeError, ValidationError) as exc:
            last_exc = exc
    if not text:
        raise HTTPException(
            422,
            "AI:n gav tomt svar — ingen redigering tillämpades. Försök igen; "
            "händer det upprepade gånger bör du välja en starkare modell.",
        )
    raise HTTPException(
        422,
        f"AI:s svar kunde inte tolkas som en EditPlan: {last_exc}. "
        f"Råsvar (första 200 tecken): {raw.strip()[:200]!r}",
    )


# LLM-leverantörskonfig: DB-inställningar (sparade från UI:t) går före;
# miljövariablerna LLM_BASE_URL / LLM_API_KEY / LLM_MODEL (backend/.env) är fallback.
LLM_SETTING_BASE_URL = "llm_base_url"
LLM_SETTING_API_KEY = "llm_api_key"
LLM_SETTING_MODEL = "llm_model"
DEFAULT_LLM_MODEL = "qwen4-35b-a3b"


class LlmConfigRequest(BaseModel):
    """LLM-leverantörskonfig från UI:t. Tom api_key = behåll nuvarande nyckel;
    tomt base_url/model = rensa DB-värdet (fall tillbaka till miljövariabler)."""
    base_url: str = ""
    api_key: str = ""
    model: str = ""


def _llm_effective() -> tuple[str, str, str]:
    """Gällande LLM-konfig (base_url, api_key, model): DB-värde vinner,
    miljövariabel är fallback. Model faller tillbaka till DEFAULT_LLM_MODEL."""
    def pick(setting_key: str, env_var: str) -> str:
        value = (storage.get_setting(setting_key) or "").strip()
        return value or (os.environ.get(env_var) or "").strip()

    model = pick(LLM_SETTING_MODEL, "LLM_MODEL") or DEFAULT_LLM_MODEL
    return (
        pick(LLM_SETTING_BASE_URL, "LLM_BASE_URL"),
        pick(LLM_SETTING_API_KEY, "LLM_API_KEY"),
        model,
    )


def _llm_client() -> tuple[OpenAI, str]:
    """OpenAI-klient mot valfri OpenAI-kompatibel API (OpenAI, Anthropic, Gemini,
    OpenRouter, Groq, Ollama, LM Studio, vLLM …) + valt modellnamn. Konfig kommer
    från DB (UI:t) eller miljövariabler (backend/.env)."""
    base_url, api_key, model = _llm_effective()
    if not base_url or not api_key:
        raise HTTPException(
            status_code=503,
            detail="LLM är inte konfigurerat — öppna modellinställningarna i AI-chatten "
                   "(eller sätt LLM_BASE_URL och LLM_API_KEY i miljövariabler/"
                   "backend/.env).",
        )
    # timeout=120 s — SDK:ns default (600 s) hänger UI:t i onödan vid ett hang
    return OpenAI(base_url=base_url, api_key=api_key, timeout=120.0), model


def _llm_error_to_http(exc: OpenAIError) -> HTTPException:
    """Översätter ett OpenAI-SDK-fel till ett tydligt svenskt HTTP-fel.

    Utan översättning blir alla leverantörsavvisningar (ogiltig nyckel, okänt
    modell-id, rate limit, nätverksfel) opaka 500:er i UI:t.
    """
    if isinstance(exc, APITimeoutError):
        return HTTPException(
            504, "LLM-leverantören timeoutade — försök igen eller välj en mindre modell."
        )
    if isinstance(exc, APIConnectionError):
        return HTTPException(
            502, f"Kunde inte nå LLM-leverantören — kontrollera Base URL och nätverk: {exc}"
        )
    if isinstance(exc, APIStatusError):
        status = exc.status_code
        # Leverantörens felmeddelande (OpenAI-kompatibelt format: {"error": {"message": …}})
        detail = ""
        body = exc.body
        if isinstance(body, dict):
            err = body.get("error")
            if isinstance(err, dict) and isinstance(err.get("message"), str):
                detail = err["message"][:300]
            elif isinstance(err, str):
                detail = err[:300]
        if not detail:
            detail = str(exc)[:300]
        hints = {
            401: "API-nyckeln nekades — kontrollera den i modellinställningarna.",
            402: "Leverantören kräver kredit — gratis-modeller hos vissa leverantörer "
                 "(t.ex. OpenRouter-id:n som slutar på ':free') fungerar utan kredit.",
            404: "Modellen eller endpointen finns inte hos leverantören — kontrollera "
                 "modellnamnet (välj ett från den hämtade listan) och Base URL.",
            429: "Rate limit från leverantören — vänta en stund (free-tier har gränser "
                 "per minut och per dag; ':free'-modeller är delade resurser — "
                 "försök igen om en stund eller välj en annan gratis-modell).",
        }
        hint = hints.get(status)
        message = f"LLM-leverantören svarade {status}: {detail}" + (f" {hint}" if hint else "")
        # Kundfel (4xx) genomförs med leverantörens status — 5xx blir 502 (gateway-fel)
        return HTTPException(status if status in (400, 401, 402, 404, 429) else 502, message)
    return HTTPException(500, f"LLM-anrop misslyckades: {str(exc)[:300]}")


def _llm_chat_content(
    client: OpenAI, model: str, messages: list[ChatCompletionMessageParam]
) -> str:
    """Anropar leverantörens chat completions och returnerar svarstexten.
    SDK-fel översätts via _llm_error_to_http — annars skulle alla
    leverantörsavvisningar bli opaka 500:er."""
    try:
        completion = client.chat.completions.create(model=model, messages=messages)
    except OpenAIError as exc:
        raise _llm_error_to_http(exc) from exc
    return completion.choices[0].message.content or ""


# ── LLM-leverantörskonfig (global — valfri API-leverantör/selfhosted modell) ──

@app.get("/api/llm/config")
def get_llm_config() -> dict:
    """Gällande konfig — returnerar aldrig själva API-nyckeln (bara om den finns)."""
    base_url, api_key, model = _llm_effective()
    return {
        "base_url": base_url,
        "model": model,
        "has_api_key": bool(api_key),
        "configured": bool(base_url and api_key),
    }


@app.put("/api/llm/config")
def put_llm_config(req: LlmConfigRequest) -> dict:
    base_url, model = req.base_url.strip(), req.model.strip()
    if base_url and not base_url.startswith(("http://", "https://")):
        raise HTTPException(422, "Base URL måste börja med http:// eller https://.")
    if base_url:
        storage.set_setting(LLM_SETTING_BASE_URL, base_url)
    else:
        storage.delete_setting(LLM_SETTING_BASE_URL)
    if model:
        storage.set_setting(LLM_SETTING_MODEL, model)
    else:
        storage.delete_setting(LLM_SETTING_MODEL)
    api_key = req.api_key.strip()
    if api_key:
        storage.set_setting(LLM_SETTING_API_KEY, api_key)
    # Tom api_key: behåll nuvarande nyckel (byts genom att ange en ny)
    return get_llm_config()


@app.get("/api/llm/models")
def list_llm_models() -> dict:
    """Leverantörens modellista (GET {base_url}/models) — för modellväljaren i
    UI:t. Nätverksfel/ogiltigt svar ger 502 med tydligt svenskt meddelande."""
    base_url, api_key, _ = _llm_effective()
    if not base_url or not api_key:
        raise HTTPException(
            503,
            "LLM är inte konfigurerat — öppna modellinställningarna i AI-chatten.",
        )
    url = base_url.rstrip("/") + "/models"
    try:
        resp = httpx.get(url, headers={"Authorization": f"Bearer {api_key}"}, timeout=15.0)
    except httpx.HTTPError as exc:
        raise HTTPException(502, f"Kunde inte nå leverantören ({url}): {exc}") from exc
    if resp.status_code != 200:
        raise HTTPException(
            502, f"Leverantören svarade {resp.status_code} på {url}: {resp.text[:200]}"
        )
    try:
        data = resp.json()
    except ValueError:
        raise HTTPException(502, "Leverantören returnerade ingen JSON-modellista.") from None
    models: list[str] = []
    if isinstance(data, dict):
        items = data.get("data")
        if not isinstance(items, list):
            models_field = data.get("models")
            items = models_field if isinstance(models_field, list) else []
        for item in items:
            if isinstance(item, str) and item.strip():
                models.append(item.strip())
            elif isinstance(item, dict):
                mid = item.get("id") or item.get("name")
                if isinstance(mid, str) and mid.strip():
                    models.append(mid.strip())
    return {"models": sorted(set(models))}


def _roster_and_library_info(proj: dict, active_track_id: str | None = None) -> tuple[str, str]:
    """Spårlista (med klipp) och biblioteksbeskrivning — kontext för /prompt och /brainstorm."""
    roster_parts: list[str] = []
    for i, t in enumerate(proj["tracks"]):
        # Gain syns i rosten så att frågor om utförda ändringar kan besvaras utifrån fakta
        clips_desc = ", ".join(
            f"klipp {c['id']} '{c['source_name']}' start {c['start_sec']:.1f}s "
            f"längd {c['duration']:.1f}s"
            + (f", gain {c['gain_db']:+.1f} dB" if c.get("gain_db") else "")
            for c in t["clips"]
        )
        active = ", AKTIVT spår (standardmål utan track_id)" if active_track_id == t["id"] else ""
        if not t["clips"]:
            roster_parts.append(f"Spår {i + 1} (id {t['id']}{active}: tomt spår)")
        else:
            roster_parts.append(
                f"Spår {i + 1} (id {t['id']}{active}: {len(t['clips'])} klipp, spårlängd "
                f"{_track_duration(t):.1f} s, fördröjning {float(t.get('offset', 0.0)):.1f} s; "
                f"klippen: {clips_desc})"
            )
    track_roster = "Projektets spår: " + "; ".join(roster_parts) + ". "
    lib_entries = storage.list_library()
    if lib_entries:
        lib_info = (
            "Bibliotek med ljudfiler att använda vid place: "
            + "; ".join(
                f"id {e['id']} '{e['name']}'"
                + (f" i mapp '{e['folder']}'" if e.get("folder") else "")
                + f" ({e['duration']:.1f} s)"
                for e in lib_entries
            )
            + ". Om användaren ber om ljud från en specifik mapp, använd enbart "
            "lib_id:n från den mappen (flera place-operationer om flera filer ska placeras). "
        )
    else:
        lib_info = "Biblioteket är tomt — place kan inte användas förrän användaren lagt till filer. "
    return track_roster, lib_info


def _services_availability() -> str:
    """Rad om de valfria ML-tillägg (ljudgenerator, tal-till-text) i systemprompten —
    AI:n ska aldrig lova funktioner som inte är konfigurerade."""
    gen = (
        "ljudgeneratorn (generate) är konfigurerad"
        if audio_gen.is_configured()
        else "ljudgeneratorn (generate) är INTE konfigurerad (AUDIO_GEN_URL saknas) "
        "— föreslå aldrig generate"
    )
    stt = (
        "tal-till-text är konfigurerad"
        if audio_stt.is_configured()
        else "tal-till-text är INTE konfigurerad (mikrofonknappen döljs i UI:t)"
    )
    return f"Tillvalstjänster: {gen}; {stt}. "


def _conversation_context(
    proj: dict, limit: int = 6
) -> list[ChatCompletionMessageParam]:
    """De senaste turnerna ur båda loggarna (Redigera-history och brainstorm-chat)
    i kronologisk ordning — chatten är gemensam för hela projektet, oavsett läge
    och vilket spår turnerna skedde i."""
    turns: list[tuple[float, str, str]] = []
    for h in proj["history"]:
        if h.get("prompt"):
            turns.append((h.get("ts", 0.0), h["prompt"], h["summary"]))
    for m in proj.get("chat", []):
        turns.append((m.get("ts", 0.0), m["prompt"], m["reply"]))
    turns.sort(key=lambda t: t[0])
    context: list[ChatCompletionMessageParam] = []
    for _, prompt, reply in turns[-limit:]:
        context.append({"role": "user", "content": prompt})
        context.append({"role": "assistant", "content": reply})
    return context


def _split_ideas(raw: str) -> tuple[str, list[dict]]:
    """Plockar ut idé-knappar ur ett brainstorm-svar: ```json-block med
    {"ideas": [{label, prompt}]}. Små modeller utelämnar ibland fence — då
    plockas ett balanserat {...}-objekt med "ideas"-nyckel var som helst i
    texten (t.ex. ``{"ideas": []}``). Utan block (eller trasig JSON)
    returneras texten oförändrad utan idéer — knapparna är ett tillägg,
    aldrig ett krav."""
    m = re.search(r"```json\s*(\{.*?\})\s*```", raw, re.DOTALL)
    json_text: str | None = None
    span: tuple[int, int] | None = None
    if m:
        json_text = m.group(1)
        span = (m.start(), m.end())
    else:
        i = raw.find("{")
        while i >= 0:
            obj = _extract_json_object(raw[i:])
            if obj is not None:
                try:
                    parsed = json.loads(obj)
                except json.JSONDecodeError:
                    parsed = None
                if isinstance(parsed, dict) and isinstance(parsed.get("ideas"), list):
                    json_text = obj
                    span = (i, i + len(obj))
                    break
            i = raw.find("{", i + 1)
    if span is None or json_text is None:
        return raw.strip(), []
    try:
        data = json.loads(json_text)
    except json.JSONDecodeError:
        return raw.strip(), []
    ideas: list[dict] = []
    items = data.get("ideas") if isinstance(data, dict) else None
    if isinstance(items, list):
        for it in items[:4]:
            if (
                isinstance(it, dict)
                and isinstance(it.get("label"), str)
                and isinstance(it.get("prompt"), str)
                and it["label"].strip()
                and it["prompt"].strip()
            ):
                ideas.append({"label": it["label"].strip(), "prompt": it["prompt"].strip()})
    reply = (raw[: span[0]] + raw[span[1] :]).strip()
    return reply, ideas


# ── Import: nytt projekt + ljud till spår ────────────────────────────────────

@app.post("/api/projects/import")
async def import_audio(file: UploadFile = File(...)):
    """Importerar ljud till ett nytt projekt (spår 1, ett klipp vid start 0)."""
    project_id = str(uuid.uuid4())[:8]
    proj_dir = WORKSPACE / project_id
    proj_dir.mkdir(parents=True, exist_ok=True)

    lib_id = f"src_{uuid.uuid4().hex[:8]}"
    raw_path = proj_dir / f"raw_{lib_id}{Path(file.filename or '').suffix or '.bin'}"
    raw_path.write_bytes(await file.read())
    try:
        duration = normalize_import(raw_path, proj_dir / f"{lib_id}.wav")
    except subprocess.CalledProcessError as exc:
        raw_path.unlink(missing_ok=True)
        raise HTTPException(400, "Filen kunde inte läsas som ljud.") from exc
    raw_path.unlink(missing_ok=True)

    track = _new_track("")
    # source_path är workspace-relativt (samma konvention som library-filer)
    track["clips"].append(
        _new_clip(f"{project_id}/{lib_id}.wav", file.filename or "", 0.0, duration, track["id"], 0)
    )
    track["source_name"] = file.filename or ""
    projects[project_id] = {
        "name": _project_name_from_filename(file.filename),
        "tracks": [track],
        "history": [],
        "undo_index": -1,
        "chat": [],
    }
    _render_track(project_id, track)
    _persist(project_id)
    return _state_response(project_id)


# ── Ljudbibliotek (globalt, oberoende av projekt) ──────────────────────────────

@app.get("/api/library")
def list_library_endpoint():
    return storage.list_library()


def _start_library_conversion(
    fmt: ExportFormat, lib_ids: list[str] | None = None, folder: str | None = None
) -> dict:
    try:
        return library_jobs.start_conversion(
            library_dir=LIBRARY_DIR, fmt=fmt, lib_ids=lib_ids, folder=folder
        )
    except library_jobs.LibraryJobError as exc:
        raise HTTPException(exc.status_code, exc.message) from exc


@app.post("/api/library/convert", status_code=202)
def convert_library_endpoint(req: LibraryConvertRequest):
    """Startar en asynkron konvertering utan att röra original eller projekt."""
    return _start_library_conversion(req.format, req.lib_ids, req.folder)


@app.post("/api/library/effects", status_code=202)
def effects_library_endpoint(req: LibraryEffectsRequest):
    """Startar sekventiell bearbetning av hela biblioteksfiler i bakgrunden."""
    try:
        return library_jobs.start_effects(
            library_dir=LIBRARY_DIR,
            operations=req.operations,
            fmt=req.format,
            lib_ids=req.lib_ids,
            folder=req.folder,
        )
    except library_jobs.LibraryJobError as exc:
        raise HTTPException(exc.status_code, exc.message) from exc


@app.get("/api/library/jobs")
def list_library_jobs():
    return library_jobs.list_jobs()


@app.get("/api/library/jobs/{job_id}")
def get_library_job(job_id: str):
    job = library_jobs.get_job(job_id)
    if job is None:
        raise HTTPException(404, "Biblioteksjobbet hittades inte.")
    return job


@app.get("/api/library/jobs/{job_id}/zip")
def download_library_job_zip(job_id: str):
    job = library_jobs.get_job(job_id)
    if job is None:
        raise HTTPException(404, "Biblioteksjobbet hittades inte.")
    if job["status"] != "completed":
        raise HTTPException(409, "ZIP kan hämtas först när jobbet har slutförts.")
    files = library_jobs.output_files(job_id)
    if not files:
        raise HTTPException(404, "Jobbet har inga färdiga filer att ladda ner.")
    buf = io.BytesIO()
    written = 0
    with zipfile.ZipFile(buf, "w") as zf:
        for archive_name, path in files:
            try:
                zf.write(path, archive_name)
            except OSError:
                # Filer kan ha tagits bort manuellt efter att jobbet slutfördes.
                continue
            written += 1
    if not written:
        raise HTTPException(404, "Inga av jobbens utdatafiler finns kvar.")
    headers = {"Content-Disposition": f'attachment; filename="library_{job_id}.zip"'}
    return Response(content=buf.getvalue(), media_type="application/zip", headers=headers)


def _library_folder(rel_path: str | None) -> str:
    """Mappar en webbläsares webkitRelativePath ('Trummor/Loopar/kick.wav') till en
    säker biblioteksmapp: bara mappdelen, med ..-/diskletter-segment borta.
    Filen ligger alltid i det sista segmentet — den lämnas utanför mappen."""
    if not rel_path:
        return ""
    segs = [s.strip() for s in re.split(r"[\\/]+", rel_path)]
    parts = [s for s in segs[:-1] if s and s not in (".", "..") and ":" not in s]
    return "/".join(parts)


@app.post("/api/library/import")
async def import_library(files: list[UploadFile] = File(...),
                         paths: list[str] | None = Form(None)):
    """Kopierar in ljudfiler i biblioteket (44100 Hz, stereo, PCM — som projektimport).

    Med `paths` (webkitRelativePath per fil, samma ordning som `files`) bevaras
    mappstrukturen från mappuppladdningar: fil hamnar i LIBRARY_DIR/<mapp>/<fil>
    och postens filename/folder speglar det."""
    LIBRARY_DIR.mkdir(parents=True, exist_ok=True)
    for i, f in enumerate(files):
        data = await f.read()
        if len(data) > LIBRARY_MAX_FILE_BYTES:
            raise HTTPException(
                400,
                f"Filen {f.filename or '?'} är större än {LIBRARY_MAX_FILE_BYTES // (1024 * 1024)} MB.",
            )
        folder = (
            _library_folder(paths[i])
            if (paths is not None and len(paths) == len(files))
            else ""
        )
        dest = LIBRARY_DIR / folder if folder else LIBRARY_DIR
        dest.mkdir(parents=True, exist_ok=True)
        lib_id = f"lib_{uuid.uuid4().hex[:8]}"
        suffix = Path(f.filename or "").suffix or ".bin"
        raw = dest / f"raw_{lib_id}{suffix}"
        raw.write_bytes(data)
        out = dest / f"{lib_id}.wav"
        try:
            duration = normalize_import(raw, out)
        except subprocess.CalledProcessError as exc:
            raw.unlink(missing_ok=True)
            raise HTTPException(400, f"Filen {f.filename or '?'} kunde inte läsas som ljud.") from exc
        raw.unlink(missing_ok=True)
        # filename är biblioteksrelativt (kan innehålla undermapp) — så att både
        # radering, /files-URL:er och klipps source_path fungerar oförändrade.
        rel_name = f"{folder}/{lib_id}.wav" if folder else f"{lib_id}.wav"
        storage.add_library_entry(lib_id, f.filename or lib_id, duration, rel_name, folder)
    return storage.list_library()


@app.delete("/api/library/{lib_id}")
def delete_library(lib_id: str):
    entry = next((e for e in storage.list_library() if e["id"] == lib_id), None)
    if entry is None:
        raise HTTPException(404, "Filen finns inte i biblioteket.")
    (LIBRARY_DIR / entry["filename"]).unlink(missing_ok=True)
    storage.delete_library_entry(lib_id)
    return storage.list_library()


# ── Tal-till-text (mikrofon i AI-chatten) ──────────────────────────────────────

@app.post("/api/transcribe")
async def transcribe_audio(file: UploadFile = File(...)):
    """Tar emot en inspelnad ljudblob (webm/opus från webbläsarens MediaRecorder),
    konverterar till 16 kHz mono WAV och skickar till ljudgeneratorn (audio_server)
    som kör Whisper på CPU. Returnerar {text}."""
    data = await file.read()
    if not data:
        raise HTTPException(400, "Tom ljudfil togs emot.")
    if not audio_stt.is_configured():
        # Guard före ffmpeg-konverteringen så att okonfigurerat tillägg inte
        # gör onödigt arbete innan 503.
        raise HTTPException(503, audio_stt.NOT_CONFIGURED_MSG)
    with tempfile.TemporaryDirectory() as tmp:
        in_path = Path(tmp) / "in"
        in_path.write_bytes(data)
        stt_path = Path(tmp) / "stt.wav"
        try:
            normalize_for_stt(in_path, stt_path)
        except subprocess.CalledProcessError as exc:
            raise HTTPException(
                400, "Kunde inte läsa ljudet — filen verkar inte vara giltigt ljud."
            ) from exc
        try:
            text = audio_stt.transcribe(stt_path)
        except audio_stt.AudioSttNotConfigured as exc:
            raise HTTPException(503, str(exc)) from exc
        except audio_stt.AudioSttError as exc:
            raise HTTPException(502, str(exc)) from exc
    return {"text": text}


@app.get("/api/services")
def services_status() -> dict:
    """Vilka av de valfria ML-tillägg (ljudgenerator, tal-till-text) är
    konfigurerade — ren config-läsning utan nätverksprobe. Frontend använder den
    för att t.ex. dölja mikrofonknappen när tal-till-text saknas."""
    return {
        "audio_gen": audio_gen.is_configured(),
        "audio_stt": audio_stt.is_configured(),
    }


# ── Projekt: lista, läs, byta namn, duplicera, radera ─────────────────────────

@app.post("/api/projects")
def create_empty_project():
    """Skapar ett tomt projekt med ett tomt spår — AI-chatten blir användbar direkt,
    även innan någon ljudfil importerats (place kan ändå lägga till biblioteksljud)."""
    project_id = str(uuid.uuid4())[:8]
    (WORKSPACE / project_id).mkdir(parents=True, exist_ok=True)
    projects[project_id] = {
        "name": "Nytt projekt",
        "tracks": [_new_track("")],
        "history": [],
        "undo_index": -1,
        "chat": [],
    }
    _persist(project_id)
    return _state_response(project_id)


@app.get("/api/projects")
def list_saved_projects():
    return storage.list_projects()


@app.get("/api/projects/{project_id}")
def get_project_state(project_id: str):
    _require_project(project_id)
    return _state_response(project_id)


@app.patch("/api/projects/{project_id}")
def rename_project(project_id: str, req: RenameRequest):
    proj = _require_project(project_id)
    proj["name"] = req.name.strip() or "Nytt projekt"
    _persist(project_id)
    return _state_response(project_id)


@app.delete("/api/projects/{project_id}")
def delete_project(project_id: str):
    projects.pop(project_id, None)
    if (
        storage.get_project(project_id) is None
        and not (WORKSPACE / project_id).is_dir()
    ):
        raise HTTPException(404, "Projektet hittades inte")
    storage.delete_project(project_id)
    shutil.rmtree(WORKSPACE / project_id, ignore_errors=True)
    return {"ok": True}


@app.post("/api/projects/{project_id}/duplicate")
def duplicate_project(project_id: str, req: DuplicateRequest):
    """Sparar en kopia av projektet (filer + struktur + klipp) under ett nytt id.

    Ångra-historiken nollställs i kopian: snapshots innehåller gamla spår-id:n
    och skulle annars peka fel efter duplicering.
    """
    src = _require_project(project_id)
    new_id = str(uuid.uuid4())[:8]
    shutil.copytree(WORKSPACE / project_id, WORKSPACE / new_id)
    (_undo_steps_path(new_id)).unlink(missing_ok=True)
    (WORKSPACE / new_id / "history.json").unlink(missing_ok=True)
    new_tracks = []
    for t in src["tracks"]:
        nt = {k: copy.deepcopy(v) for k, v in t.items() if k != "id"}
        nt["id"] = f"tr_{uuid.uuid4().hex[:8]}"
        for c in nt["clips"]:
            # Klipp-id:n är globalt unika (PK) — måste förnyas i kopian
            c["id"] = f"cl_{uuid.uuid4().hex[:8]}"
            c["track_id"] = nt["id"]
            # Projektägda källor byter projektprefix; biblioteksfiler delas
            if c["source_path"].startswith(f"{project_id}/"):
                c["source_path"] = new_id + c["source_path"][len(project_id):]
        new_tracks.append(nt)
    projects[new_id] = {
        "name": req.name.strip() or "Kopia",
        "tracks": new_tracks,
        "history": [],
        "undo_index": -1,
        "chat": [],
    }
    _persist(new_id)
    return _state_response(new_id)


# ── Spår: lägg till, ta bort, mixer, import ───────────────────────────────────

@app.post("/api/projects/{project_id}/tracks")
def add_track(project_id: str):
    proj = _require_project(project_id)
    if len(proj["tracks"]) >= MAX_TRACKS:
        raise HTTPException(400, f"Max {MAX_TRACKS} spår per projekt.")
    track = _new_track(f"tr_{uuid.uuid4().hex[:8]}")
    _track_dir(project_id, track).mkdir(parents=True, exist_ok=True)
    proj["tracks"].append(track)
    _persist(project_id)
    return _state_response(project_id)


@app.delete("/api/projects/{project_id}/tracks/{track_id}")
def remove_track(project_id: str, track_id: str):
    proj = _require_project(project_id)
    _, track = _require_track(proj, track_id)
    if len(proj["tracks"]) == 1:
        raise HTTPException(400, "Projektet måste ha minst ett spår.")
    proj["tracks"].remove(track)
    _persist(project_id)
    return _state_response(project_id)


@app.patch("/api/projects/{project_id}/tracks/{track_id}")
def patch_track_mixer(project_id: str, track_id: str, patch: MixerPatch):
    proj = _require_project(project_id)
    _, track = _require_track(proj, track_id)
    if patch.muted is not None:
        track["muted"] = patch.muted
    if patch.solo is not None:
        track["solo"] = patch.solo
    if patch.volume is not None:
        track["volume"] = patch.volume
    if patch.offset is not None:
        track["offset"] = patch.offset
    _persist(project_id)
    return _state_response(project_id)


@app.post("/api/projects/{project_id}/tracks/{track_id}/import")
async def import_to_track(
    project_id: str,
    track_id: str,
    file: UploadFile = File(...),
    start_sec: float = Form(0.0),
):
    """Lägger till en ljudfil som nytt klipp på spåret vid start_sec.

    Ett spår kan alltid ta flera klipp — ingen 409 längre.
    """
    proj = _require_project(project_id)
    _, track = _require_track(proj, track_id)
    pre = _snapshot(proj)
    tdir = _track_dir(project_id, track)
    tdir.mkdir(parents=True, exist_ok=True)

    src_id = f"src_{uuid.uuid4().hex[:8]}"
    raw_path = tdir / f"raw_{src_id}{Path(file.filename or '').suffix or '.bin'}"
    raw_path.write_bytes(await file.read())
    try:
        duration = normalize_import(raw_path, tdir / f"{src_id}.wav")
    except subprocess.CalledProcessError as exc:
        raw_path.unlink(missing_ok=True)
        raise HTTPException(400, "Filen kunde inte läsas som ljud.") from exc
    raw_path.unlink(missing_ok=True)

    src_rel = f"{project_id}/{track['dir']}/{src_id}.wav" if track["dir"] else f"{project_id}/{src_id}.wav"
    track["clips"].append(
        _new_clip(src_rel, file.filename or "", start_sec, duration, track["id"],
                  len(track["clips"]))
    )
    _renumber(track)
    track["source_name"] = file.filename or track["source_name"]
    _render_track(project_id, track)
    _record_step(project_id, f"Lade till klipp '{file.filename or 'okänd fil'}' vid {start_sec:.1f} s", [track["id"]], pre)
    _persist(project_id)
    return _state_response(project_id)


@app.post("/api/projects/{project_id}/tracks/{track_id}/library-clip")
def import_library_clip(project_id: str, track_id: str, req: LibraryClipRequest):
    """Lägger ett biblioteksljud som nytt klipp på spåret vid start_sec — refererar
    till biblioteksfilen (ingen kopia; originalen rörs aldrig). Manuell version av
    AI:ns place; överlapp frågas om i UI:t som vid filimport."""
    proj = _require_project(project_id)
    _, track = _require_track(proj, track_id)
    entry = next((e for e in storage.list_library() if e["id"] == req.lib_id), None)
    if entry is None:
        raise HTTPException(404, f"Biblioteksfilen {req.lib_id} finns inte.")
    pre = _snapshot(proj)
    track["clips"].append(
        _new_clip(f"library/{entry['filename']}", entry["name"], req.start_sec,
                  entry["duration"], track["id"], len(track["clips"]))
    )
    _renumber(track)
    _render_track(project_id, track)
    _record_step(project_id, f"Lade till klipp '{entry['name']}' vid {req.start_sec:.1f} s",
                 [track["id"]], pre)
    _persist(project_id)
    return _state_response(project_id)


# ── Klipp: ändra, dela, ta bort ───────────────────────────────────────────────

@app.patch("/api/projects/{project_id}/tracks/{track_id}/clips/{clip_id}")
def patch_clip(project_id: str, track_id: str, clip_id: str, patch: ClipPatch):
    """Flyttar (start/track), trimmar och sätter egenskaper på ett klipp."""
    proj = _require_project(project_id)
    _, track = _require_track(proj, track_id)
    src_track, clip = _find_clip(proj, clip_id)
    # Gamla värden fångas FÖRE mutation: frontendn skickar hela klippets state vid
    # varje drag, så sammanfattningen byggs bara av fält som faktiskt ändrades.
    old_start = clip["start_sec"]
    old_trim_in = clip.get("trim_in") or 0.0
    old_trim_out = clip.get("trim_out") or 0.0
    old_gain = clip.get("gain_db") or 0.0
    old_fade = (clip.get("fade_type"), clip.get("fade_sec"))
    # Validera trimmen FÖRE mutation så att ett 400 inte lämnar dirty state
    pre = _snapshot(proj)
    new_trim_in = patch.trim_in if patch.trim_in is not None else (clip.get("trim_in") or 0.0)
    new_trim_out = patch.trim_out if patch.trim_out is not None else (clip.get("trim_out") or 0.0)
    src_dur = get_audio_duration(_clip_source_abs(clip))
    # trim_out får aldrig överstiga källans längd: annars blir den lagrade
    # trim_out inkonsistent med den renderade (klamprade) längden, och frontend
    # ritar bredare klippblock än vad ljudet faktiskt innehåller.
    if new_trim_out > 0:
        new_trim_out = min(new_trim_out, src_dur)
    eff_end = min(new_trim_out if new_trim_out > 0 else src_dur, src_dur)
    if new_trim_in >= eff_end:
        raise HTTPException(400, "trim_in hamnar efter klippets slut.")
    if patch.track_id is not None and patch.track_id != src_track["id"]:
        _require_track(proj, patch.track_id)
    touched = {src_track["id"]: src_track}

    if patch.start_sec is not None:
        clip["start_sec"] = max(0.0, patch.start_sec)
    clip["trim_in"] = new_trim_in
    clip["trim_out"] = new_trim_out
    if patch.gain_db is not None:
        clip["gain_db"] = patch.gain_db
    if patch.fade_type is not None:
        clip["fade_type"] = patch.fade_type
        clip["fade_sec"] = patch.fade_sec if patch.fade_sec is not None else clip.get("fade_sec")
    elif patch.fade_sec is not None:
        clip["fade_sec"] = patch.fade_sec

    dst_idx = -1
    if patch.track_id is not None and patch.track_id != src_track["id"]:
        dst_idx, dst = _require_track(proj, patch.track_id)
        src_track["clips"].remove(clip)
        clip["track_id"] = dst["id"]
        dst["clips"].append(clip)
        _renumber(src_track)
        touched[dst["id"]] = dst

    _refresh_clip(clip)
    for t in touched.values():
        _renumber(t)
        for c in t["clips"]:
            _refresh_clip(c)
        _render_track(project_id, t)
    # Specifik sammanfattning: endast fält som faktiskt ändrades bidrar
    name = clip.get("source_name") or "klipp"
    parts: list[str] = []
    moved_pos = patch.start_sec is not None and clip["start_sec"] != old_start
    if patch.track_id is not None and patch.track_id != src_track["id"]:
        where = f"till spår {dst_idx + 1}"
        if moved_pos:
            where += f" vid {clip['start_sec']:.1f} s"
        parts.append(f"Flyttade klipp '{name}' {where}")
    elif moved_pos:
        parts.append(f"Flyttade klipp '{name}' till {clip['start_sec']:.1f} s")
    # trim_out = 0 betyder källans slut — jämför effektiva slut så att drag
    # av högerkanten tillbaka till källänden inte räknas som en trimning
    new_trim_end = new_trim_out if new_trim_out > 0 else src_dur
    old_trim_end = old_trim_out if old_trim_out > 0 else src_dur
    if new_trim_in != old_trim_in or new_trim_end != old_trim_end:
        parts.append(f"Trimmade klipp '{name}' ({new_trim_in:.1f}–{eff_end:.1f} s)")
    if patch.gain_db is not None and patch.gain_db != old_gain:
        parts.append(f"Justerade volymen på klipp '{name}' ({patch.gain_db:+.1f} dB)")
    if (clip.get("fade_type"), clip.get("fade_sec")) != old_fade:
        parts.append(f"Ändrade fade på klipp '{name}'")
    summary = " · ".join(parts) if parts else "Ändrade klipp"
    _record_step(project_id, summary, list(touched), pre)
    _persist(project_id)
    return _state_response(project_id)


def _clip_split_at(track: dict, clip: dict, at_sec: float) -> tuple[dict, dict]:
    """Delar klippet vid spårets lokala tid (strikt innanför klippet) och
    returnerar (vänster, höger). Används av både split-endpointen och volym-
    operationer vars region bara täcker del av ett klipp."""
    src_at = (clip.get("trim_in") or 0.0) + (at_sec - clip["start_sec"])
    left = copy.deepcopy(clip)
    left["trim_out"] = src_at
    right = copy.deepcopy(clip)
    right["id"] = f"cl_{uuid.uuid4().hex[:8]}"
    right["start_sec"] = at_sec
    right["trim_in"] = src_at
    right["trim_out"] = clip.get("trim_out") or 0.0  # behåll originalets slut
    for c in (left, right):
        _refresh_clip(c)
    return left, right


@app.post("/api/projects/{project_id}/tracks/{track_id}/clips/{clip_id}/split")
def split_clip(project_id: str, track_id: str, clip_id: str, req: SplitRequest):
    """Delar ett klipp i två vid spårets lokala tid."""
    proj = _require_project(project_id)
    _, track = _require_track(proj, track_id)
    _, clip = _find_clip(proj, clip_id)
    cs, ce = clip["start_sec"], clip["start_sec"] + clip["duration"]
    if not (cs < req.at_sec < ce):
        raise HTTPException(400, "Delningen måste ligga inuti klippet.")
    pre = _snapshot(proj)
    left, right = _clip_split_at(track, clip, req.at_sec)
    idx = track["clips"].index(clip)
    track["clips"][idx:idx + 1] = [left, right]
    _renumber(track)
    _render_track(project_id, track)
    _record_step(project_id, f"Delade klipp '{clip['source_name'] or 'klipp'}' vid {req.at_sec:.1f} s", [track["id"]], pre)
    _persist(project_id)
    return _state_response(project_id)


@app.post("/api/projects/{project_id}/tracks/{track_id}/merge-clips")
def merge_clips(project_id: str, track_id: str, req: MergeClipsRequest):
    """Slår ihop två eller flera klipp på samma spår till ett — ljudet (trim/gain/
    fade) renderas samman till en ny källfil. Anropas av UI:t efter att användaren
    bekräftat att överlappande klipp ska mergas."""
    proj = _require_project(project_id)
    _, track = _require_track(proj, track_id)
    ids = list(dict.fromkeys(req.clip_ids))
    if len(ids) < 2:
        raise HTTPException(400, "Ange minst två klipp att merga.")
    clips = [c for c in track["clips"] if c["id"] in ids]
    if len(clips) != len(ids):
        raise HTTPException(404, "Ett eller flera klipp finns inte på spåret.")
    pre = _snapshot(proj)
    _merge_clips_into_one(project_id, track, clips)
    _render_track(project_id, track)
    _record_step(project_id, f"Mergade {len(ids)} klipp till ett", [track["id"]], pre)
    _persist(project_id)
    return _state_response(project_id)


@app.delete("/api/projects/{project_id}/tracks/{track_id}/clips/{clip_id}")
def delete_clip(project_id: str, track_id: str, clip_id: str):
    proj = _require_project(project_id)
    _, track = _require_track(proj, track_id)
    _, clip = _find_clip(proj, clip_id)
    pre = _snapshot(proj)
    name = clip.get("source_name") or "klipp"
    track["clips"].remove(clip)
    _renumber(track)
    _render_track(project_id, track)
    _record_step(project_id, f"Tog bort klipp '{name}'", [track["id"]], pre)
    _persist(project_id)
    return _state_response(project_id)


# ── Merge: flytta klipp mellan spår ───────────────────────────────────────────

@app.post("/api/projects/{project_id}/tracks/merge")
def merge_tracks(project_id: str, req: MergeRequest):
    """Slår ihop valda spår: klippen flyttas till det första spåret i ordningen."""
    return _merge_tracks(project_id, req.track_ids, summary="Slog ihop spår")


def _merge_tracks(project_id: str, track_ids: list[str], summary: str, prompt: str | None = None) -> dict:
    proj = _require_project(project_id)
    distinct = list(dict.fromkeys(track_ids))
    if len(distinct) < 2:
        raise HTTPException(400, "Merge kräver minst två distinkta spår.")
    pre = _snapshot(proj)
    selected = [_resolve_track_ref(proj, tid) for tid in distinct]
    survivor = next(t for t in proj["tracks"] if t["id"] == selected[0]["id"])
    others = [t for t in selected if t is not survivor]
    for t in others:
        for c in t["clips"]:
            # Bevara den globala starttiden: (källspårets fördröjning + lokal start)
            # - survivor-spårets fördröjning
            c["start_sec"] = max(0.0, (t["offset"] + c["start_sec"]) - survivor["offset"])
            c["track_id"] = survivor["id"]
            survivor["clips"].append(c)
        proj["tracks"].remove(t)
    _renumber(survivor)
    survivor["offset"] = 0.0
    _render_track(project_id, survivor)
    _record_step(project_id, summary, [t["id"] for t in selected], pre, prompt)
    _persist(project_id)
    return _state_response(project_id)


# ── Plan-applicering (manuell edit + AI-prompt) ───────────────────────────────

# Små modeller refererar spår med nummer ("spår 1", "track 2") i stället för det
# riktiga id:t (tr_…) — eller råkar sätta new_1 för att mena "spår 1". Numret
# tolkas som spår-N i projektordningen (1-baserat) så målet blir rätt ändå.
_HUMAN_TRACK_REF = re.compile(
    r"^(?:(?:spår|spaar|track|t)[\s_\-]*)?(\d{1,2})$", re.IGNORECASE
)


def _resolve_track_ref(proj: dict, target: str) -> dict:
    """Löser en spårreferens: exakt id (tr_…), eller mänskligt nummer — '1',
    'spår 1', 'track 2' etc. → spår N i projektordningen."""
    for t in proj["tracks"]:
        if t["id"] == target:
            return t
    m = _HUMAN_TRACK_REF.match(target.strip())
    if m:
        n = int(m.group(1))
        if 1 <= n <= len(proj["tracks"]):
            return proj["tracks"][n - 1]
        raise HTTPException(
            422, f"Spår {n} finns inte — projektet har {len(proj['tracks'])} spår."
        )
    raise HTTPException(404, f"Spåret hittades inte: {target}")


def _resolve_target_track(
    proj: dict, target: str, new_tracks: dict[str, dict] | None
) -> dict:
    """Befintligt spår-id — eller new_<n> som en tidigare operation i samma plan
    skapade (place/move registrerar sina nya spår i new_tracks). Utan träff är
    new_<n> okänt och _resolve_track_ref ger 404."""
    if target.startswith("new_") and new_tracks and target in new_tracks:
        return new_tracks[target]
    return _resolve_track_ref(proj, target)


def _target_clips(
    proj: dict, track: dict | None, op: EditOperation, new_tracks: dict[str, dict] | None = None
) -> list[dict]:
    """Målregler: clip_id > op.track_id/region (spårets lokala tid) > alla klipp på aktivt spår."""
    if op.clip_id:
        _, clip = _find_clip(proj, op.clip_id)
        return [clip]
    t = track
    if op.track_id is not None:
        t = _resolve_target_track(proj, op.track_id, new_tracks)
    if t is None:
        raise HTTPException(422, "Operationen har inget mål: ange track_id (inget spår är valt).")
    if op.start_sec is not None and op.end_sec is not None and op.end_sec > op.start_sec:
        rs, re_ = op.start_sec, op.end_sec
        return [
            c for c in t["clips"]
            if c["start_sec"] < re_ and c["start_sec"] + c["duration"] > rs
        ]
    return list(t["clips"])


def _track_of_clip(proj: dict, clip: dict) -> dict:
    for t in proj["tracks"]:
        if any(c["id"] == clip["id"] for c in t["clips"]):
            return t
    raise HTTPException(404, "Klippet hittades inte")


def _apply_library_conversion(project_id: str, plan: EditPlan, prompt: str | None) -> dict:
    """Startar ett biblioteksjobb utan att skapa ett projekt-ångra-steg.

    Konverteringen är en global chat-turn, inte en tidslinjeredigering. Därför
    lagras svaret i chat-loggen i stället för i history/undo-index.
    """
    op = plan.operations[0]
    job = _start_library_conversion(op.target_format, op.lib_ids, op.folder)
    summary = (
        f"Startade konvertering av {job['total']} biblioteksfiler till "
        f"{op.target_format.upper()} (jobb {job['id']})."
    )
    plan.summary = summary
    proj = _require_project(project_id)
    if prompt:
        proj.setdefault("chat", []).append(
            {"prompt": prompt, "reply": summary, "ts": time.time(), "mode": "edit"}
        )
    _persist(project_id)
    return _state_response(project_id)


def _apply_plan_to_project(project_id: str, track_id: str | None, plan: EditPlan, prompt: str | None = None) -> dict:
    proj = _require_project(project_id)
    convert_ops = [op for op in plan.operations if op.action == "convert_library"]
    if len(convert_ops) > 1:
        raise HTTPException(422, "Använd högst en convert_library-operation i samma plan.")
    if convert_ops:
        if len(plan.operations) != 1:
            raise HTTPException(
                422,
                "convert_library måste vara enda operationen i planen och kan inte "
                "kombineras med klipp- eller spåroperationer.",
            )
        # Hanteras före track-/klippmål: konverteringen gäller biblioteket även
        # när projektet har ett tomt spår eller inget aktivt spår alls.
        return _apply_library_conversion(project_id, plan, prompt)

    # track_id = aktivt spår (standardmål); None = inget spår valt (operationer måste ange track_id)
    track = None
    if track_id is not None:
        _, track = _require_track(proj, track_id)
    merge_ops = [op for op in plan.operations if op.action == "merge"]
    if merge_ops:
        if len(plan.operations) != 1 or not merge_ops[0].track_ids:
            raise HTTPException(422, "merge måste vara enda operationen i planen och ha track_ids.")
        return _merge_tracks(project_id, merge_ops[0].track_ids, summary=plan.summary, prompt=prompt)

    pre = _snapshot(proj)
    touched: dict[str, dict] = {}
    # Spår där AI:ns place/move kan hamna ovanpå befintliga klipp → tyst merge
    silent_merge: set[str] = set()
    # new_<n> → spår skapat av en tidigare operation i samma plan, så att t.ex.
    # en fade-operation efter place kan hänvisa till det nya spåret vid new_<n>
    new_tracks: dict[str, dict] = {}
    try:
        for op in plan.operations:
            if op.action == "generate":
                t = _generate_clip(project_id, proj, op, new_tracks)
                touched[t["id"]] = t
                continue
            if op.action == "place":
                t = _place_clip(project_id, proj, op, new_tracks)
                touched[t["id"]] = t
                silent_merge.add(t["id"])
                continue
            if op.action == "move":
                src_t, dst_t = _move_clip(project_id, proj, op, new_tracks)
                touched[src_t["id"]] = src_t
                touched[dst_t["id"]] = dst_t
                if dst_t is not src_t:
                    silent_merge.add(dst_t["id"])
                continue
            targets = _target_clips(proj, track, op, new_tracks)
            if op.action == "volume":
                gain = op.gain_db or 0.0
                if not gain:
                    continue
                for c in targets:
                    t = _track_of_clip(proj, c)
                    cs, ce = c["start_sec"], c["start_sec"] + c["duration"]
                    rs, re_ = op.start_sec, op.end_sec
                    if rs is None or re_ is None or (rs <= cs + 1e-9 and re_ >= ce - 1e-9):
                        # Hela klippet (eller ingen region) — gain additivt på klippet.
                        c["gain_db"] = (c.get("gain_db") or 0.0) + gain
                    else:
                        # Regionen täcker bara del av klippet: dela vid regionens
                        # kanter och lägg gain endast till mittbiten — så gäller
                        # ändringen bara ljudet inom regionen.
                        cut_l = cs + 1e-9 < rs < ce - 1e-9
                        cut_r = cs + 1e-9 < re_ < ce - 1e-9
                        if cut_l and cut_r:
                            l, r = _clip_split_at(t, c, rs)
                            mid, tail = _clip_split_at(t, r, re_)
                            parts, gain_ids = [l, mid, tail], {mid["id"]}
                        elif cut_r:
                            l, r = _clip_split_at(t, c, re_)
                            parts, gain_ids = [l, r], {l["id"]}
                        else:
                            l, r = _clip_split_at(t, c, rs)
                            parts, gain_ids = [l, r], {r["id"]}
                        idx = t["clips"].index(c)
                        t["clips"][idx:idx + 1] = parts
                        for p in parts:
                            if p["id"] in gain_ids:
                                p["gain_db"] = (p.get("gain_db") or 0.0) + gain
                    touched[t["id"]] = t
            elif op.action == "fade":
                for c in targets:
                    c["fade_type"] = op.fade_type
                    c["fade_sec"] = op.duration_sec
                    touched[_track_of_clip(proj, c)["id"]] = _track_of_clip(proj, c)
            elif op.action == "trim":
                rs, re_ = op.start_sec or 0.0, op.end_sec or 0.0
                if re_ <= rs:
                    continue
                for c in targets:
                    t = _track_of_clip(proj, c)
                    cs, ce = c["start_sec"], c["start_sec"] + c["duration"]
                    ls, le = max(cs, rs), min(ce, re_)
                    if le - ls < 0.05:
                        continue
                    off = ls - cs
                    c["trim_in"] = (c.get("trim_in") or 0.0) + off
                    c["trim_out"] = c["trim_in"] + (le - ls)
                    _refresh_clip(c)
                    touched[t["id"]] = t
            elif op.action == "cut":
                rs, re_ = op.start_sec or 0.0, op.end_sec or 0.0
                if re_ <= rs:
                    continue
                for c in targets:
                    t = _track_of_clip(proj, c)
                    cs, ce = c["start_sec"], c["start_sec"] + c["duration"]
                    has_left = cs < rs - 1e-9
                    has_right = re_ + 1e-9 < ce
                    if not (has_left or has_right):
                        t["clips"].remove(c)  # klippet ligger helt inom regionen
                        continue
                    # FÅNGA originalets trim före vänsterdelens mutation
                    orig_trim_in = c.get("trim_in") or 0.0
                    orig_trim_out = c.get("trim_out") or 0.0
                    if has_left:
                        c["trim_out"] = orig_trim_in + (rs - cs)
                    if has_right:
                        right = copy.deepcopy(c)
                        right["id"] = f"cl_{uuid.uuid4().hex[:8]}"
                        right["start_sec"] = re_
                        right["trim_in"] = orig_trim_in + (re_ - cs)
                        right["trim_out"] = orig_trim_out
                        t["clips"].append(right)
                    _refresh_clip(c)
                    touched[t["id"]] = t
            elif op.action in _PROCESS_RENDER_ACTIONS:
                for c in targets:
                    t = _track_of_clip(proj, c)
                    _process_clip(project_id, t, c, op)
                    touched[t["id"]] = t
            else:
                raise HTTPException(422, f"Okänd action: {op.action}")

        for t in touched.values():
            _renumber(t)
            for c in t["clips"]:
                _refresh_clip(c)
            # AI:place/move som hamnar ovanpå befintliga klipp mergas tyst till ett klipp
            # (manuella platseringar frågar i stället via bekräftelsedialogen i UI:t).
            if t["id"] in silent_merge:
                for group in _overlap_groups(t["clips"]):
                    if len(group) > 1:
                        _merge_clips_into_one(project_id, t, group)
            _render_track(project_id, t)
    except ValueError as exc:
        # Motorvalidering (t.ex. kanal-extraktion utanför filens kanalantal) blir
        # ett 422 med läsbart meddelande i stället för en generisk 500.
        _apply_snapshot(proj, pre)
        raise HTTPException(422, str(exc)) from exc
    except Exception:
        # Planen är atomär: fallerar ett steg rullas hela tillståndet tillbaka till
        # pre-snapshoten. Annars kan en halvtillämpad plan lämna spår/klipp utan
        # renderad mix och utan ångra-steg — tysta spår som UI:t aldrig kan ladda
        # (audio_url None) och som ångra inte heller kan återställa.
        _apply_snapshot(proj, pre)
        raise
    # Tomma planer rör inga klipp, men turnen ska ändå synas i den globala chatten.
    _record_step(project_id, plan.summary, list(touched) or ([track_id] if track_id else []), pre, prompt)
    _persist(project_id)
    return _state_response(project_id)


def _place_target(
    project_id: str, proj: dict, op: EditOperation, new_tracks: dict[str, dict]
) -> dict:
    """Målspår för place/generate: befintligt spår, new_<n> skapat av ett tidigare
    steg i samma plan, eller new_<n> som skapas här. Utan track_id används new_1."""
    target = op.track_id or "new_1"
    if target.startswith("new_"):
        if not target[4:].isdigit() or int(target[4:]) < 1:
            raise HTTPException(422, f"Ogiltig målsyntax: {target} (använd new_1, new_2, …).")
        target_track = new_tracks.get(target)
        if target_track is None:
            if len(proj["tracks"]) >= MAX_TRACKS:
                raise HTTPException(400, f"Max {MAX_TRACKS} spår per projekt.")
            new = _new_track(f"tr_{uuid.uuid4().hex[:8]}")
            _track_dir(project_id, new).mkdir(parents=True, exist_ok=True)
            proj["tracks"].append(new)
            new_tracks[target] = new
            target_track = new
    else:
        target_track = _resolve_track_ref(proj, target)
    return target_track


def _place_clip(
    project_id: str, proj: dict, op: EditOperation, new_tracks: dict[str, dict]
) -> dict:
    """Lägger ett biblioteksklipp på målspåret (befintligt spår, new_<n> skapat av
    ett tidigare steg i samma plan, eller new_<n> som skapas här)."""
    if op.lib_id is None:
        # place är bibliotek-endast — flytt av projektägda klipp hör till move.
        entries = storage.list_library()
        if not entries:
            raise HTTPException(
                422,
                "place kräver lib_id men biblioteket är tomt — place används endast "
                "för biblioteksfiler. För att flytta befintliga projekts klipp mellan "
                "spår, använd move med clip_id (eller importera ljud till biblioteket först).",
            )
        listing = ", ".join(f"{e['id']} ('{e['name']}')" for e in entries)
        raise HTTPException(
            422,
            f"place kräver lib_id — place används endast för biblioteksfiler; för att "
            f"flytta befintliga projekts klipp mellan spår, använd move med clip_id. "
            f"Bibliotek: {listing}.",
        )
    entry = next((e for e in storage.list_library() if e["id"] == op.lib_id), None)
    if entry is None:
        raise HTTPException(404, f"Biblioteksfilen {op.lib_id} finns inte.")
    target_track = _place_target(project_id, proj, op, new_tracks)
    target_track["clips"].append(
        _new_clip(f"library/{entry['filename']}", entry["name"], op.start_sec or 0.0,
                  entry["duration"], target_track["id"], len(target_track["clips"]))
    )
    if op.gain_db is not None:
        target_track["clips"][-1]["gain_db"] = op.gain_db
    if op.fade_type is not None:
        target_track["clips"][-1]["fade_type"] = op.fade_type
        target_track["clips"][-1]["fade_sec"] = op.duration_sec
    _renumber(target_track)
    return target_track


def _generate_clip(
    project_id: str, proj: dict, op: EditOperation, new_tracks: dict[str, dict]
) -> dict:
    """Genererar ljud via ljudgeneratorn (audio_server, HTTP-anrop) och lägger det som
    nytt klipp — samma målregel som place. Filen skrivs till {pid}/gen_{uuid8}.wav
    och normaliseras till 44100 Hz stereo PCM16. Nätverksfel ger 502; eftersom
    planen är atomär rullas hela tillståndet tillbaka."""
    prompt = (op.gen_prompt or "").strip()
    if not prompt:
        raise HTTPException(422, "generate kräver gen_prompt.")
    target_track = _place_target(project_id, proj, op, new_tracks)
    gen_id = f"gen_{uuid.uuid4().hex[:8]}"
    try:
        duration = audio_gen.generate_wav(prompt, op.duration_sec or 8.0,
                                          WORKSPACE / project_id / f"{gen_id}.wav")
    except audio_gen.AudioGenNotConfigured as exc:
        raise HTTPException(503, str(exc)) from exc
    except audio_gen.AudioGenError as exc:
        raise HTTPException(502, str(exc)) from exc
    name = prompt if len(prompt) <= 48 else prompt[:45] + "…"
    target_track["clips"].append(
        _new_clip(f"{project_id}/{gen_id}.wav", name, op.start_sec or 0.0,
                  duration, target_track["id"], len(target_track["clips"]))
    )
    if op.gain_db is not None:
        target_track["clips"][-1]["gain_db"] = op.gain_db
    _renumber(target_track)
    return target_track


def _move_clip(
    project_id: str, proj: dict, op: EditOperation, new_tracks: dict[str, dict]
) -> tuple[dict, dict]:
    """Flyttar ett klipp till ett annat spår (befintligt, new_<n> skapat av ett
    tidigare steg i samma plan, eller new_<n> som skapas här) och returnerar
    (källspår, destinationsspår). Lokala starttiden behålls om ingen ny start_sec
    angetts — samma regel som manuellt drag."""
    if op.track_id is None:
        raise HTTPException(422, "move kräver track_id (befintligt spår-id eller new_<n>).")
    if op.clip_id is None:
        # Ett enda klipp i projektet är entydigt — små modeller utelämnar ofta
        # clip_id när det bara finns ett klipp att flytta.
        located = [
            (i, c)
            for i, t in enumerate(proj["tracks"], start=1)
            for c in t["clips"]
        ]
        if len(located) == 1:
            clip = located[0][1]
            src_track = next(t for t in proj["tracks"] if clip in t["clips"])
        elif not located:
            raise HTTPException(422, "Projektet har inga klipp — move har inget att flytta.")
        else:
            listing = "; ".join(
                f"{c['id']} ('{c['source_name']}' på spår {i})" for i, c in located
            )
            raise HTTPException(
                422,
                f"move kräver clip_id — kopiera exakt id ur spårlistan. "
                f"Tillgängliga klipp: {listing}.",
            )
    else:
        src_track, clip = _find_clip(proj, op.clip_id)
    target = op.track_id
    if target.startswith("new_"):
        if not target[4:].isdigit() or int(target[4:]) < 1:
            raise HTTPException(422, f"Ogiltig målsyntax: {target} (använd new_1, new_2, …).")
        target_track = new_tracks.get(target)
        if target_track is None:
            if len(proj["tracks"]) >= MAX_TRACKS:
                raise HTTPException(400, f"Max {MAX_TRACKS} spår per projekt.")
            target_track = _new_track(f"tr_{uuid.uuid4().hex[:8]}")
            _track_dir(project_id, target_track).mkdir(parents=True, exist_ok=True)
            proj["tracks"].append(target_track)
            new_tracks[target] = target_track
    else:
        target_track = _resolve_track_ref(proj, target)
    if target_track is src_track and op.start_sec is None:
        return src_track, src_track  # samma spår och ingen ny tid — inget att flytta
    src_track["clips"].remove(clip)
    clip["track_id"] = target_track["id"]
    if op.start_sec is not None:
        clip["start_sec"] = max(0.0, op.start_sec)
    target_track["clips"].append(clip)
    return src_track, target_track


def _process_clip(project_id: str, track: dict, clip: dict, op: EditOperation) -> None:
    """Process-renderar klippets region (speed/silence/enhance/normalize) till ny fil."""
    src = _clip_source_abs(clip)
    trim_in = max(0.0, clip.get("trim_in") or 0.0)
    trim_end = _clip_trim_end(clip)
    tdir = _track_dir(project_id, track)
    tdir.mkdir(parents=True, exist_ok=True)
    dst = tdir / f"clip_{uuid.uuid4().hex[:8]}.wav"
    with tempfile.TemporaryDirectory() as tmp:
        region = Path(tmp) / "region.wav"
        trim_clip(src, region, trim_in, trim_end)
        apply_edit_plan(EditPlan(summary="process", operations=[op]), region, dst)
    rel = (f"{project_id}/{track['dir']}/{dst.name}" if track["dir"]
           else f"{project_id}/{dst.name}")
    clip["source_path"] = rel
    clip["trim_in"] = 0.0
    clip["trim_out"] = 0.0
    clip["duration"] = get_audio_duration(dst)


# ── Redigering per spår (manuell toolbar + AI) ────────────────────────────────

@app.post("/api/projects/{project_id}/tracks/{track_id}/edit")
def apply_manual_edit(project_id: str, track_id: str, plan: EditPlan):
    return _apply_plan_to_project(project_id, track_id, plan)


@app.post("/api/projects/{project_id}/prompt")
def apply_ai_prompt(project_id: str, req: PromptRequest):
    """Global AI-chatt: prompten gäller hela projektet; aktivt spår (req.track_id)
    är standardmål för operationer utan track_id."""
    proj = _require_project(project_id)
    position, track = None, None
    if req.track_id is not None:
        position, track = _require_track(proj, req.track_id)
    # Ett tomt spår är giltigt: AI:n kan ändå placea biblioteksljud (eller svara att
    # det inte finns något att redigera). Längd/nivå-kontext blir bara tom.
    track_name = f"Spår {position + 1}" if position is not None else None

    client, model = _llm_client()
    mix = _track_mix(project_id, track) if track is not None else None
    duration = get_audio_duration(mix) if mix is not None else 0.0

    # Mät ljudnivå (LUFS + peak) för alla spår med ljud, så att modellen får
    # underlag att beräkna gain-skillnader vid volymönsken mellan spår.
    measurable: list[tuple[int, Path]] = []
    for i, t in enumerate(proj["tracks"]):
        wav = _track_mix(project_id, t)
        if wav is not None:
            measurable.append((i + 1, wav))
    levels: dict[int, tuple[float | None, float | None]] = {}
    if measurable:
        with ThreadPoolExecutor(max_workers=min(4, len(measurable))) as pool:
            measured = list(pool.map(measure_track_levels, [wav for _, wav in measurable]))
        levels = {pos: lvl for (pos, _), lvl in zip(measurable, measured)}
    level_info = ""
    if position is not None and position + 1 in levels:
        lufs, peak = levels[position + 1]
        if lufs is not None and peak is not None:
            level_info = f"Uppmätt ljudnivå på {track_name}: {lufs:.1f} LUFS, peak {peak:.1f} dB. "

    track_roster, lib_info = _roster_and_library_info(proj, req.track_id)
    services_info = _services_availability()

    if req.selections:
        active_keys = {(s.start, s.end) for s in req.active}
        listed = "; ".join(
            f"{i}) {s.start:.2f}s–{s.end:.2f}s"
            + (" (AKTIV)" if (s.start, s.end) in active_keys else "")
            for i, s in enumerate(req.selections, start=1)
        )
        selection_info = (
            f"Användaren har markerat följande intervall: {listed}. "
            "Hänvisar användaren till 'den första/den andra markeringen' eller "
            "'markering 1/markering 2' motsvarar det numret i listan ovan. "
            "Använd start_sec och end_sec för att begränsa en operation till ett "
            "specifikt intervall."
        )
    elif req.selection_start is not None and req.selection_end is not None:
        selection_info = (
            f"Användaren har markerat intervallet {req.selection_start:.2f}s till {req.selection_end:.2f}s."
        )
    else:
        selection_info = "Ingen specifik markering är vald (hela spåret avses om inget annat anges)."

    # Konversationsminne: samma globala chatt som brainstorming-läget — de senaste
    # turnerna ur båda loggarna, oavsett läge och vilket spår turnerna skedde i.
    context = _conversation_context(proj)

    messages: list[ChatCompletionMessageParam] = [
            {
                "role": "system",
                "content": (
                    "Du är en ljudredigeringsassistent. Översätt användarens önskemål till en säker EditPlan. "
                    + (
                        f"Projektet har flera spår; användaren redigerar just nu {track_name} "
                        "(aktivt spår — standardmål för operationer utan track_id). "
                        if track_name else
                        "Projektet har flera spår; användaren har inte valt något spår — "
                        "ange track_id i operationer som rör ett specifikt spår. "
                    )
                    + (f"Ljudfilens totala längd är {duration:.2f} sekunder. " if track is not None else "")
                    + f"{selection_info} {level_info} {track_roster} {lib_info} "
                    + f"{services_info}\n\n"
                    "Svara ENDAST med ett JSON-objekt, utan code fence eller förklaring, på formen:\n"
                    + json.dumps(ExamplePlan, indent=2)
                    + "\n\nGiltiga action-värden: trim, cut, volume, fade, normalize, speed, "
                    "voice_enhance, remove_silence, merge, place, move, pitch, reverse, "
                    "echo, modulation, distortion, stereo_width, denoise, deesser, "
                    "declick, channel, generate, convert_library. "
                    "Varje operations mål (i prioritetsordning): clip_id (ett specifikt klipp ur "
                    "klipp-listan ovan), start_sec+end_sec (spårets lokala tid — alla klipp som "
                    "overlappar regionen), eller inget (alla klipp på spåret). En operation kan ha "
                    "ett valfritt track_id som anger vilket spår region-/overall-mål gäller — utan "
                    "track_id gäller aktivt spår. "
                    "volume ändrar klippets gain_db additivt (dB): utan start_sec/end_sec (eller "
                    "om regionen täcker hela klippet) gäller gain hela klippet; täcker regionen "
                    "bara en del delas klippet vid regionens kanter och gain gäller endast "
                    "mittbiten — en region-operation sänker alltså bara ljudet inom regionen. "
                    "fade sätter klippets fade — fade_type måste vara exakt 'in' eller 'out' "
                    "(inte 'fade_in'), fade_sec = varaktighet i sekunder. "
                    "trim skär klippens regioner till intervallet. cut delar klipp vid intervallets "
                    "kanter och tar bort mittregionen. speed/voice_enhance/remove_silence/normalize "
                    "processrenderar klippens region (ny fil). "
                    "Ljudeffekter processrenderar på samma sätt: pitch "
                    "(pitch_semitones ±12 — tonhöjd utan hastighetsändring), reverse "
                    "(spelar ljudet baklänges), echo (echo_delay_ms, default 250 — eko; "
                    "eko-svansen kan göra klippet något längre), modulation "
                    "(modulation_type: chorus, flanger, aphaser, vibrato, tremolo), "
                    "distortion (bitcrusher via crush_bits, default 6; valfritt "
                    "sample_rate t.ex. 8000 för decimering — lo-fi/gameboy-karaktär), "
                    "stereo_width "
                    "(stereo_factor: >1 bredare stereoljud, <1 smalare, default 2.0), "
                    "denoise (brusreducering), deesser (dämpar sibilans), declick "
                    "(tar bort klikk och klippbrus), channel (channel_mode: mono/stereo "
                    "konverterar kanalantal, swap byter plats vänster/höger, extract "
                    "med channel_index 0-baserat plockar ut en kanal som mono). "
                    "För effekterna väljer start_sec/end_sec vilka klipp som påverkas — "
                    "själva effekten gäller hela klippet. "
                    "merge slår ihop flera spår till ett: action merge med track_ids (de valda "
                    "spårens id:n ur spårlistan ovan). Merge måste vara enda operationen i planen. "
                    "Klippen flyttas till det första spåret i projektordningen med bevarad global "
                    "starttid; de övriga spåren tas bort (ångra kan återställa dem). "
                    "place lägger en biblioteksfil som nytt klipp: action place med lib_id (ur "
                    "bibliotekslistan ovan), track_id (befintligt spårs id ur spårlistan, eller "
                    "new_1/new_2/… för nya spår), start_sec, gain_db och valfri fade_type + "
                    "duration_sec (fade-varaktighet). Använd place när användaren ber om att skapa "
                    "eller arrangera ljud av filerna i biblioteket. "
                    "convert_library konverterar biblioteksfiler i bakgrunden utan att ändra "
                    "originalfilerna eller tidslinjen: action convert_library med target_format "
                    "(wav, mp3, flac, ogg, opus eller m4a; default mp3), valfritt lib_ids "
                    "(lista med exakta biblioteks-id:n ovan) ELLER folder (en biblioteksmapp, "
                    "inkluderar undermappar). Ange inte båda valen; utan båda konverteras hela "
                    "biblioteket. convert_library måste vara enda operationen i planen och har "
                    "inget clip_id/track_id/region-mål. Den startas asynkront — summary ska "
                    "beskriva 'Startade konvertering ...' och aldrig påstå att filerna redan är "
                    "konverterade. "
                    "generate skapar helt nytt ljud via en lokal ljudgenerator (Stable Audio) — "
                    "ingen befintlig fil behövs: action generate med gen_prompt (beskriv ljudet; "
                    "skriv prompten på engelska för bäst resultat, t.ex. 'lo-fi rain loop with "
                    "distant thunder'), valfri duration_sec (längd i sekunder, 1–11, default 8), "
                    "start_sec (var klippet hamnar), track_id (befintligt spårs id ur spårlistan "
                    "eller new_1/new_2/… — utan track_id skapas new_1) och gain_db. Använd "
                    "generate när användaren ber om att skapa/improvisera ljud som inte finns i "
                    "biblioteket (t.ex. 'generera ett regnljud', 'skapa en basloop'). Vill du ha "
                    "fade på det genererade klippet? Lägg till en fade-operation efter generate i "
                    "samma plan — den kan då använda new_<n> som track_id. "
                    "move flyttar ett befintligt klipp till ett annat spår: action move med clip_id "
                    "(klippet som ska flyttas) och track_id (befintligt spårs id ur spårlistan, "
                    "eller new_1/new_2/… för ett NYTT spår — det får namnet 'Spår N' efter "
                    "projektordningen), valfri ny start_sec. Utan start_sec behålls klippets lokala "
                    "starttid (samma regel som manuellt drag). Operationer tillämpas i ordning — "
                    "lägg move före andra operationer som ska gälla det nya spåret. Ett new_<n> som "
                    "place/move har skapat kan användas som track_id även i senare operationer i "
                    "samma plan (t.ex. fade på det nya spåret). "
                    "VIKTIGT om spårreferenser: när användaren säger 'spår N'/'track N' menar den "
                    "ett REDAN existerande spår — använd då det spårets id (tr_…) ur spårlistan ovan "
                    "(spårnumret funkar också som track_id, t.ex. '1' eller 'spår 1'). Använd "
                    "ALDRIG new_<n> för att syfta på ett befintligt numrerat spår — new_<n> "
                    "skapar alltid ett nytt spår. "
                    "Om spår-skapande: det finns ingen operation som skapar ett tomt spår — "
                    "nya spår uppstår som biverkan av place/move/generate med track_id new_<n> "
                    "(vill användaren ett tomt spår klickar den på '+ Lägg till spår' i UI:t). "
                    "move flyttar ett BEFINTLIGT projekts klipp och kräver clip_id — kopiera "
                    "exakt id ur spårlistan ovan; för att lägga flera klipp på var sitt spår, "
                    "en move per klipp med new_1, new_2, … . place är endast för filer i "
                    "biblioteket (lib_id) — befintliga projekt-klipp kan inte place:as, "
                    "använd move för dem. "
                    "Låt fält som inte används vara null. "
                    "Skriv summary i dåtid — planen tillämpas direkt efter ditt svar, så den "
                    "beskriver det som utförts (t.ex. 'Sänkte volymen med 20 dB på intervallet "
                    "…'), inte som ett förslag, och be inte om bekräftelse på en åtgärd som "
                    "redan utförts. För convert_library gäller undantaget att summary ska säga "
                    "att konverteringen har startats, inte att den är klar. "
                    "Om användaren ställer en fråga om redan utförda åtgärder (t.ex. 'har du "
                    "gjort det?', 'sänkte du ljudet?', 'vad hände?') utan att begära en ny "
                    "ändring: svara med samma JSON-form men operations: [] och skriv svaret i "
                    "summary — grundat på spårlistan ovan (inklusive gain) och "
                    "konversationshistoriken; påstå aldrig att något inte utförts när "
                    "listan eller historiken visar motsatt. Återskapa aldrig och utför ingen "
                    "ny redigering."
                ),
            },
        *context,
        {"role": "user", "content": req.prompt},
    ]

    raw = _llm_chat_content(client, model, messages)
    try:
        plan = _parse_plan(raw)
    except HTTPException as exc:
        # Ett korrektivt retry: små modeller ger ibland prose eller tomt svar
        # på första försöket — en påminnelse om JSON-kravet räcker oftast.
        raw_retry = _llm_chat_content(
            client,
            model,
            [
                *messages,
                {"role": "assistant", "content": raw or "(tomt svar)"},
                {"role": "user", "content": _JSON_RETRY_INSTRUCTION},
            ],
        )
        try:
            plan = _parse_plan(raw_retry)
        except HTTPException:
            raise exc
    _scope_volume_ops(plan, req)
    return _apply_plan_to_project(project_id, req.track_id, plan, prompt=req.prompt)


@app.post("/api/projects/{project_id}/brainstorm")
def brainstorm_project(project_id: str, req: BrainstormRequest):
    """Brainstorming-läget: ren samtalshistorik — AI:n ger förslag och ändrar inget.

    Svaret loggas i projektets chat-logg (ingen history-post/ångra-snapshot) och
    de senaste turnerna i den globala chatten används som konversationskontext.
    """
    proj = _require_project(project_id)
    client, model = _llm_client()
    track_roster, lib_info = _roster_and_library_info(proj)
    services_info = _services_availability()
    # Samma globala chatt som Redigera-läget — minns båda loggarnas turner.
    context = _conversation_context(proj)
    raw = _llm_chat_content(
        client,
        model,
        [
            {
                "role": "system",
                "content": (
                    "Du är en brainstorming-partner i en ljudredigerare. Användaren chattar med dig "
                    "om vad den kan göra — i detta läge redigerar du INGET ljud, du diskuterar och "
                    f"kommer med förslag. {track_roster}{lib_info} {services_info}\n\n"
                    "Svara på vanlig svenska, kort och konkret (gärna med punkter) — ingen "
                    "markdown (inga * eller #). Föreslå gärna:\n"
                    "- vad AI:n kan göra åt ljudet i Redigera-läget: trimma, klippa bort delar, "
                    "fade in/out, volym och nivåjämning, normalisera, speed, röstförstärkning, "
                    "ta bort tystnad, ljudeffekter (tonhöjd/pitch, baklänges, eko, "
                    "chorus/flanger/aphaser/vibrato/tremolo, distorsion/bitcrusher, "
                    "stereobredd, brusreducering, de-esser, borttagning av klikk), "
                    "kanalhantering (mono/stereo, byta plats vänster/höger, extrahera kanal), "
                    "placera filer ur biblioteket, flytta klipp mellan spår (och "
                    "skapa nya spår), slå ihop spår — säg att "
                    "användaren kan be om det i Redigera-läget;\n"
                    "- vad användaren kan göra manuellt: dra/trimma/dela klipp, markera intervall, "
                    "döpa om spår, justera volym/mute/solo, exportera.\n"
                    "Handla om de faktiska klippen och filerna i kontexten ovan. "
                    "Vid vaga frågor: ställ en kort motfråga.\n\n"
                    "Idé-knappar: om svaret innehåller konkreta, genomförbara åtgärder, "
                    "avsluta då med ett JSON-block i code fences:\n"
                    "```json\n"
                    '{"ideas": [{"label": "Kort knapptext (2–4 ord)", '
                    '"prompt": "Fullständig instruktion"}]}\n'
                    "```\n"
                    "Max 4 idéer. prompt måste vara självständig — den kan skickas senare utan "
                    "denna konversation som kontext, så nämn exakta klipp-id:n/lib-id:n och tider. "
                    "Utelämna blocket om inga sådana idéer finns."
                ),
            },
            *context,
            {"role": "user", "content": req.prompt},
        ],
    )
    reply, ideas = _split_ideas(raw.strip())
    if not reply:
        reply = "Inget svar från AI:n."
    entry: dict = {"prompt": req.prompt, "reply": reply, "ts": time.time()}
    if ideas:
        entry["ideas"] = ideas
    proj.setdefault("chat", []).append(entry)
    _persist(project_id)
    return _state_response(project_id)


# ── Ångra/gör om (projektnivå) ────────────────────────────────────────────────

@app.post("/api/projects/{project_id}/undo")
def undo_project(project_id: str):
    proj = _require_project(project_id)
    i = proj["undo_index"]
    if i < 0:
        raise HTTPException(400, "Inget att ångra")
    snap = _load_undo_steps(project_id).get(f"pre:{i}")
    if snap is None:
        raise HTTPException(400, "Inget att ångra")
    _apply_snapshot(proj, snap)
    proj["undo_index"] = i - 1
    # Snapshoten återställer klippmetadata — men mix.wav måste också omrenderas,
    # annars spelar transporten fortfarande ljudet från det ångrade steget
    # (effekter som byter klippets källfil syns särskilt tydligt).
    for t in proj["tracks"]:
        _render_track(project_id, t)
    _persist(project_id)
    return _state_response(project_id)


@app.post("/api/projects/{project_id}/redo")
def redo_project(project_id: str):
    proj = _require_project(project_id)
    j = proj["undo_index"] + 1
    if j >= len(proj["history"]):
        raise HTTPException(400, "Inget att göra om")
    snap = _load_undo_steps(project_id).get(f"post:{j}")
    if snap is None:
        raise HTTPException(400, "Inget att göra om")
    _apply_snapshot(proj, snap)
    proj["undo_index"] = j
    # Samma som undo — omrendera spåren så att steget som görs om även hörs.
    for t in proj["tracks"]:
        _render_track(project_id, t)
    _persist(project_id)
    return _state_response(project_id)


# ── Export (mix av alla hörbara spår) ─────────────────────────────────────────

@app.get("/api/projects/{project_id}/export")
def export_project(project_id: str, fmt: ExportFormat = "mp3"):
    proj = _require_project(project_id)
    any_solo = any(t["solo"] for t in proj["tracks"])
    audible: list[tuple[Path, float, float]] = []
    for t in proj["tracks"]:
        wav = _track_mix(project_id, t)
        if wav is None:
            continue
        if t["solo"] if any_solo else not t["muted"]:
            audible.append((wav, t["volume"], float(t.get("offset", 0.0))))
    if not audible:
        raise HTTPException(400, "Alla spår är nedtystade — export kan inte göras.")

    out_file = WORKSPACE / project_id / f"export.{fmt}"
    mix_export(audible, out_file, fmt)
    return FileResponse(out_file, filename=f"redigerat_ljud.{fmt}")


@app.post("/api/projects/{project_id}/tracks/{track_id}/export-selections")
def export_selections(project_id: str, track_id: str, req: ExportSelectionsRequest):
    """Exporterar de valda intervallen som en zip — en klippt fil per intervall.

    Intervallen gäller spårets lokala tid (samma som markeringarna i vågformen).
    Spåret självt rörs inte: det är en ren export, inget nytt steg.
    """
    proj = _require_project(project_id)
    _, track = _require_track(proj, track_id)
    src = _track_mix(project_id, track)
    if src is None:
        raise HTTPException(400, "Spåret har inget ljud att exportera.")
    duration = get_audio_duration(src)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for i, iv in enumerate(req.intervals, start=1):
            start = max(0.0, iv.start)
            end = min(iv.end, duration)
            if end - start < 0.05:
                raise HTTPException(400, f"Markering {i} är tom eller utanför ljudet.")
            with tempfile.TemporaryDirectory() as tmp:
                # trimmen ger alltid PCM — koda sedan till valt format
                trimmed = Path(tmp) / "trimmed.wav"
                trim_clip(src, trimmed, start, end)
                clip = Path(tmp) / f"klipp_{i}_{start:.2f}-{end:.2f}.{req.fmt}"
                export_audio(trimmed, clip, req.fmt)
                zf.write(clip, clip.name)
    headers = {"Content-Disposition": 'attachment; filename="klipp.zip"'}
    return Response(content=buf.getvalue(), media_type="application/zip", headers=headers)