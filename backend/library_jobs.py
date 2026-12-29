"""Bakgrundsjobb för konvertering av filer i det globala ljudbiblioteket.

Jobben lever bara i minnet i den här processen. Efter en backend-omstart finns
redan skrivna filer kvar, men de gamla jobbregistren och deras nedladdningslänkar
återskapas inte. Två arbetare maximerar antalet samtidiga FFmpeg-processer.
"""

from __future__ import annotations

import os
import re
import subprocess
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

import storage
from ffmpeg_engine import EXPORT_CODECS, ExportFormat, export_audio


EXPORTS_DIR = Path("workspace") / "exports" / "library"
_MAX_RECENT_JOBS = 50
_JOB_ID_RE = re.compile(r"^job_[0-9a-f]{32}$")


class LibraryJobError(Exception):
    """Valideringsfel som API-lagret kan översätta till HTTPException."""

    def __init__(self, status_code: int, message: str):
        super().__init__(message)
        self.status_code = status_code
        self.message = message


@dataclass(frozen=True)
class _ConversionItem:
    source: Path
    output_name: str
    archive_name: str
    library_path: str


@dataclass
class _Job:
    id: str
    total: int
    output_dir: Path
    format: ExportFormat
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
_executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="library-convert")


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


def _failure_text(exc: Exception) -> str:
    if isinstance(exc, subprocess.CalledProcessError):
        detail = (exc.stderr or "").strip()
        if detail:
            return detail[-1200:]
    return f"{type(exc).__name__}: {exc}"[-1200:]


def _set_file_result(
    job: _Job, item: _ConversionItem, status: str, error: str | None = None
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
        summary = f"{job.failed} av {job.total} filer misslyckades; {job.completed} konverterades."
    else:
        summary = f"Ingen fil kunde konverteras ({job.failed} av {job.total} misslyckades)."
    job.error = summary + (" " + messages[0] if messages else "")


def _finish_job_if_done(job: _Job) -> None:
    """Slutför jobbet när samtliga filuppgifter har hanterats."""
    if job.remaining != 0 or job.finished_at is not None:
        return
    # En delvis lyckad konvertering är completed; failed reserveras för noll output.
    job.status = "completed" if job.completed > 0 else "failed"
    job.finished_at = time.time()
    _set_error(job, job.failures)


def _convert_item(
    job_id: str,
    item: _ConversionItem,
    fmt: ExportFormat,
    output_dir: Path,
) -> None:
    """Konverterar en fil och registrerar alltid resultatet under jobbets lås."""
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
        export_audio(item.source, output, fmt)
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


def start_conversion(
    *,
    library_dir: Path,
    fmt: ExportFormat,
    lib_ids: list[str] | None = None,
    folder: str | None = None,
) -> dict:
    """Validerar urvalet och startar konverteringen utan att vänta på FFmpeg."""
    if not isinstance(fmt, str) or fmt not in EXPORT_CODECS:
        raise _unsafe(f"Ogiltigt exportformat: {fmt}.")
    entries = storage.list_library()
    selected = _select_entries(entries, lib_ids, folder)

    items: list[_ConversionItem] = []
    output_names: set[str] = set()
    for entry in selected:
        source, parts = _source_path(library_dir, entry["filename"])
        relative = PurePosixPath(*parts)
        output_name = relative.with_suffix(f".{fmt}").as_posix()
        output_key = output_name.casefold() if os.name == "nt" else output_name
        if output_key in output_names:
            raise _unsafe("Flera valda filer ger samma utdatasökväg.")
        output_names.add(output_key)
        items.append(
            _ConversionItem(
                source=source,
                output_name=output_name,
                archive_name=output_name,
                library_path=relative.as_posix(),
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
                _executor.submit(_convert_item, job_id, item, fmt, output_dir)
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
