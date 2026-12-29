"""Bakgrundsjobb för konvertering och effekter på biblioteksfiler.

Jobben lever bara i minnet i den här processen. Efter en backend-omstart finns
redan skrivna filer kvar, men de gamla jobbregistren och deras nedladdningslänkar
återskapas inte. Två arbetare maximerar antalet samtidiga FFmpeg-processer.
"""

from __future__ import annotations

import os
import re
import subprocess
import tempfile
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Literal

import storage
from ffmpeg_engine import (
    EditOperation,
    EditPlan,
    EXPORT_CODECS,
    ExportFormat,
    apply_edit_plan,
    export_audio,
)


EXPORTS_DIR = Path("workspace") / "exports" / "library"
_MAX_RECENT_JOBS = 50
_JOB_ID_RE = re.compile(r"^job_[0-9a-f]{32}$")
LibraryJobFormat = ExportFormat | Literal["original"]
_ORIGINAL_FORMAT_BY_EXTENSION: dict[str, ExportFormat] = {
    ".wav": "wav",
    ".wave": "wav",
    ".mp3": "mp3",
    ".flac": "flac",
    ".ogg": "ogg",
    ".opus": "opus",
    ".m4a": "m4a",
}

LIBRARY_EFFECT_ACTIONS = frozenset({
    "volume", "fade", "normalize", "speed", "voice_enhance", "remove_silence",
    "pitch", "reverse", "echo", "modulation", "distortion", "stereo_width",
    "denoise", "deesser", "declick", "channel",
})
_FORBIDDEN_EFFECT_FIELDS = frozenset({
    "clip_id", "track_id", "track_ids", "lib_id", "lib_ids", "folder",
    "target_format", "gen_prompt", "start_sec", "end_sec",
})


class LibraryJobError(Exception):
    """Valideringsfel som API-lagret kan översätta till HTTPException."""

    def __init__(self, status_code: int, message: str):
        super().__init__(message)
        self.status_code = status_code
        self.message = message


@dataclass(frozen=True)
class _JobItem:
    source: Path
    output_name: str
    archive_name: str
    library_path: str
    format: ExportFormat


@dataclass
class _Job:
    id: str
    total: int
    output_dir: Path
    format: LibraryJobFormat
    kind: str = "convert"
    operations: list[dict] = field(default_factory=list)
    status: str = "pending"
    completed: int = 0
    failed: int = 0
    error: str | None = None
    created_at: float = field(default_factory=time.time)
    finished_at: float | None = None
    outputs: list[tuple[str, Path]] = field(default_factory=list)
    # +1 under starten är en coordinator-sentinel; den släpps först när alla
    # filuppgifter har skickats till executorn.
    remaining: int = 0
    failures: list[str] = field(default_factory=list)
    files: list[dict] = field(default_factory=list)


_jobs: dict[str, _Job] = {}
_jobs_lock = threading.RLock()
_executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="library-jobs")


def _public_job(job: _Job) -> dict:
    can_download = job.status == "completed" and bool(job.outputs)
    return {
        "id": job.id,
        "status": job.status,
        "total": job.total,
        "completed": job.completed,
        "failed": job.failed,
        "error": job.error,
        "created_at": job.created_at,
        "finished_at": job.finished_at,
        "download_url": f"/api/library/jobs/{job.id}/zip" if can_download else None,
        "format": job.format,
        "kind": job.kind,
        "operations": [dict(operation) for operation in job.operations],
        "files": [dict(file) for file in job.files],
    }


def get_job(job_id: str) -> dict | None:
    if not _JOB_ID_RE.fullmatch(job_id):
        return None
    with _jobs_lock:
        job = _jobs.get(job_id)
        return _public_job(job) if job is not None else None


def list_jobs() -> list[dict]:
    """Returnerar de senaste jobben, nyast först."""
    with _jobs_lock:
        recent = list(_jobs.values())[-_MAX_RECENT_JOBS:]
        return [_public_job(job) for job in reversed(recent)]


def output_files(job_id: str) -> list[tuple[str, Path]]:
    """Returnerar (zip-sökväg, fil) för ett slutfört jobb."""
    if not _JOB_ID_RE.fullmatch(job_id):
        return []
    with _jobs_lock:
        job = _jobs.get(job_id)
        if job is None or job.status != "completed":
            return []
        return list(job.outputs)


def _unsafe(message: str) -> LibraryJobError:
    return LibraryJobError(422, message)


def _relative_parts(value: str, label: str) -> tuple[str, ...]:
    """Validerar en biblioteksrelativ POSIX-sökväg på alla plattformar."""
    if not isinstance(value, str) or not value or "\x00" in value or "\\" in value:
        raise _unsafe(f"Ogiltig {label}: ange en relativ sökväg utan .. eller diskbeteckning.")
    if value.startswith("/") or re.match(r"^[A-Za-z]:", value):
        raise _unsafe(f"Osäker {label}: absolute sökvägar och diskbeteckningar är inte tillåtna.")
    parts = tuple(value.split("/"))
    if any(not part or part in (".", "..") or ":" in part for part in parts):
        raise _unsafe(f"Osäker {label}: .., tomma segment och diskbeteckningar är inte tillåtna.")
    # PurePosixPath är också en extra kontroll mot platformsspecifik tolkning.
    if PurePosixPath(*parts).is_absolute():
        raise _unsafe(f"Osäker {label}: absolute sökvägar är inte tillåtna.")
    return parts


def _source_path(library_dir: Path, filename: str) -> tuple[Path, tuple[str, ...]]:
    parts = _relative_parts(filename, "bibliotekssökväg")
    root = library_dir.resolve()
    source = (root / Path(*parts)).resolve()
    try:
        source.relative_to(root)
    except ValueError as exc:
        raise _unsafe("Osäker bibliotekssökväg: filen ligger utanför bibliotekskatalogen.") from exc
    return source, parts


def _select_entries(
    entries: list[dict], lib_ids: list[str] | None, folder: str | None
) -> list[dict]:
    if lib_ids is not None and folder is not None:
        raise _unsafe("Ange antingen lib_ids eller folder, inte båda.")
    if lib_ids is None and folder is None:
        selected = entries
    elif lib_ids is not None:
        if not lib_ids:
            raise _unsafe("Urvalet är tomt: ange minst ett lib_id eller välj hela biblioteket.")
        by_id = {entry["id"]: entry for entry in entries}
        requested = list(dict.fromkeys(lib_ids))
        unknown = [lib_id for lib_id in requested if lib_id not in by_id]
        if unknown:
            raise LibraryJobError(
                404, f"Okänt biblioteks-id: {', '.join(unknown)}."
            )
        selected = [by_id[lib_id] for lib_id in requested]
    else:
        folder_parts = _relative_parts(folder or "", "mapp")
        prefix = "/".join(folder_parts) + "/"
        # Mappvalet inkluderar även undermappar, men inte filer i rotkatalogen.
        selected = [entry for entry in entries if entry["filename"].startswith(prefix)]
    if not selected:
        raise _unsafe("Urvalet är tomt: inga biblioteksfiler matchade.")
    return selected


def _original_format(entry: dict) -> ExportFormat:
    """Läser originalfilens format före normaliseringen till biblioteks-WAV."""
    name = entry.get("name") or ""
    extension = PurePosixPath(name.replace("\\", "/")).suffix.lower()
    fmt = _ORIGINAL_FORMAT_BY_EXTENSION.get(extension)
    if fmt is None:
        shown = extension or "okänt format"
        raise _unsafe(
            f"Originalformatet för '{name}' ({shown}) stöds inte. "
            "Välj ett utdataformat i stället."
        )
    return fmt


def _failure_text(exc: Exception) -> str:
    if isinstance(exc, subprocess.CalledProcessError):
        detail = (exc.stderr or "").strip()
        if detail:
            return detail[-1200:]
    return f"{type(exc).__name__}: {exc}"[-1200:]


def _set_file_result(
    job: _Job, item: _JobItem, status: str, error: str | None = None
) -> None:
    result = next(file for file in job.files if file["output"] == item.output_name)
    result["status"] = status
    result["error"] = error


def _set_error(job: _Job, failures: list[str], extra: str | None = None) -> None:
    messages = failures + ([extra] if extra else [])
    if not messages:
        job.error = None
        return
    if job.completed:
        verb = "konverterades" if job.kind == "convert" else "bearbetades"
        summary = f"{job.failed} av {job.total} filer misslyckades; {job.completed} {verb}."
    else:
        verb = "konverteras" if job.kind == "convert" else "bearbetas"
        summary = f"Ingen fil kunde {verb} ({job.failed} av {job.total} misslyckades)."
    job.error = summary + (" " + messages[0] if messages else "")


def _finish_job_if_done(job: _Job) -> None:
    """Slutför jobbet när samtliga filuppgifter har hanterats."""
    if job.remaining != 0 or job.finished_at is not None:
        return
    # En delvis lyckad biblioteksbearbetning är completed; failed reserveras för noll output.
    job.status = "completed" if job.completed > 0 else "failed"
    job.finished_at = time.time()
    _set_error(job, job.failures)


def _process_item(
    job_id: str,
    item: _JobItem,
    output_dir: Path,
    plan: EditPlan | None = None,
) -> None:
    """Bearbetar en fil och registrerar alltid resultatet under jobbets lås."""
    with _jobs_lock:
        job = _jobs.get(job_id)
        if job is None:
            return
        _set_file_result(job, item, "running")

    output = output_dir / Path(*PurePosixPath(item.output_name).parts)
    failure: str | None = None
    try:
        if output.resolve() == item.source.resolve():
            raise OSError("Utdatafilen får inte ersätta originalet.")
        output.parent.mkdir(parents=True, exist_ok=True)
        if plan is None:
            export_audio(item.source, output, item.format)
        elif item.format == "wav":
            apply_edit_plan(plan, item.source, output)
        else:
            # Effekterna renderas som WAV internt; koda först när hela kedjan är klar.
            with tempfile.TemporaryDirectory() as tmp_dir:
                effected = Path(tmp_dir) / "effect.wav"
                apply_edit_plan(plan, item.source, effected)
                export_audio(effected, output, item.format)
        if not output.is_file() or output.stat().st_size == 0:
            raise OSError("FFmpeg skapade ingen utdatafil.")
    except Exception as exc:  # varje fil isoleras; andra filer fortsätter
        try:
            output.unlink(missing_ok=True)
        except OSError:
            pass
        failure = _failure_text(exc)

    with _jobs_lock:
        job = _jobs.get(job_id)
        if job is None:
            return
        if failure is None:
            job.completed += 1
            job.outputs.append((item.archive_name, output))
            _set_file_result(job, item, "completed")
        else:
            job.failed += 1
            job.failures.append(f"{item.archive_name}: {failure}")
            _set_file_result(job, item, "failed", failure)
        job.remaining -= 1
        _set_error(job, job.failures)
        _finish_job_if_done(job)


def _start_job(
    *,
    library_dir: Path,
    fmt: LibraryJobFormat,
    lib_ids: list[str] | None,
    folder: str | None,
    kind: str,
    operations: list[dict],
    plan: EditPlan | None,
) -> dict:
    """Validerar urvalet och startar ett biblioteksjobb utan att vänta på FFmpeg."""
    if fmt != "original" and (not isinstance(fmt, str) or fmt not in EXPORT_CODECS):
        raise _unsafe(f"Ogiltigt exportformat: {fmt}.")
    entries = storage.list_library()
    selected = _select_entries(entries, lib_ids, folder)

    items: list[_JobItem] = []
    output_names: set[str] = set()
    for entry in selected:
        source, parts = _source_path(library_dir, entry["filename"])
        relative = PurePosixPath(*parts)
        item_fmt = _original_format(entry) if fmt == "original" else fmt
        if kind == "effect":
            output_name = relative.with_name(f"{relative.stem}_effect.{item_fmt}").as_posix()
        else:
            output_name = relative.with_suffix(f".{item_fmt}").as_posix()
        output_key = output_name.casefold() if os.name == "nt" else output_name
        if output_key in output_names:
            raise _unsafe("Flera valda filer ger samma utdatasökväg.")
        output_names.add(output_key)
        items.append(
            _JobItem(
                source=source,
                output_name=output_name,
                archive_name=output_name,
                library_path=relative.as_posix(),
                format=item_fmt,
            )
        )

    job_id = f"job_{uuid.uuid4().hex}"
    output_dir = EXPORTS_DIR / job_id
    try:
        output_dir.mkdir(parents=True, exist_ok=False)
    except OSError as exc:
        raise LibraryJobError(500, f"Kunde inte skapa jobbets utdatakatalog: {exc}") from exc
    job = _Job(
        id=job_id,
        total=len(items),
        output_dir=output_dir,
        format=fmt,
        kind=kind,
        operations=operations,
        remaining=len(items) + 1,  # +1 för starten/coordinatorn
        files=[
            {
                "source": item.library_path,
                "output": item.archive_name,
                "status": "pending",
                "error": None,
            }
            for item in items
        ],
    )
    with _jobs_lock:
        _jobs[job_id] = job
        job.status = "running"
        submitted = 0
        try:
            for item in items:
                _executor.submit(_process_item, job_id, item, output_dir, plan)
                submitted += 1
        except Exception as exc:
            # Ej skickade filer blir explicit misslyckade; redan skickade uppgifter
            # slutför jobbets räknare när de är klara.
            unsubmitted = len(items) - submitted
            message = _failure_text(exc)
            for unsubmitted_item in items[submitted:]:
                job.failed += 1
                job.failures.append(f"{unsubmitted_item.archive_name}: {message}")
                _set_file_result(job, unsubmitted_item, "failed", message)
            job.remaining -= unsubmitted
        finally:
            # Släpp coordinator-sentinel först efter att alla uppgifter skickats.
            job.remaining -= 1
            _set_error(job, job.failures)
            _finish_job_if_done(job)
        # Arbetstrådarna kan inte ändra jobbet medan detta lås hålls.
        return _public_job(job)


def start_conversion(
    *,
    library_dir: Path,
    fmt: ExportFormat,
    lib_ids: list[str] | None = None,
    folder: str | None = None,
) -> dict:
    """Startar en asynkron konvertering utan att röra original eller projekt."""
    return _start_job(
        library_dir=library_dir,
        fmt=fmt,
        lib_ids=lib_ids,
        folder=folder,
        kind="convert",
        operations=[],
        plan=None,
    )


def _effect_operation_dicts(operations: list[EditOperation]) -> list[dict]:
    if not operations:
        raise _unsafe("Ange minst en operation för bibliotekseffekter.")
    sanitized: list[dict] = []
    for index, operation in enumerate(operations, start=1):
        if operation.action not in LIBRARY_EFFECT_ACTIONS:
            raise _unsafe(
                f"Åtgärden '{operation.action}' är inte tillåten för bibliotekseffekter."
            )
        forbidden = _FORBIDDEN_EFFECT_FIELDS.intersection(operation.model_fields_set)
        if forbidden:
            names = ", ".join(sorted(forbidden))
            raise _unsafe(
                f"Operation {index} får inte ange mål eller region för hela filer: {names}."
            )
        if (
            operation.action == "channel"
            and operation.channel_mode == "extract"
            and operation.channel_index is None
        ):
            raise _unsafe("channel/extract kräver channel_index (0-baserad kanal).")
        # Exclude unset/defaults så metadata inte innehåller t.ex. target_format=mp3
        # eller null-värden för fält som inte alls ingick i API-anropet.
        sanitized.append(operation.model_dump(exclude_unset=True, exclude_none=True))
    return sanitized


def start_effects(
    *,
    library_dir: Path,
    operations: list[EditOperation],
    lib_ids: list[str] | None = None,
    folder: str | None = None,
    fmt: LibraryJobFormat = "wav",
) -> dict:
    """Startar sekventiell bearbetning; original väljer format per biblioteksfil."""
    sanitized = _effect_operation_dicts(operations)
    plan = EditPlan(summary="Applicera effekter på hela biblioteksfiler", operations=operations)
    return _start_job(
        library_dir=library_dir,
        fmt=fmt,
        lib_ids=lib_ids,
        folder=folder,
        kind="effect",
        operations=sanitized,
        plan=plan,
    )
