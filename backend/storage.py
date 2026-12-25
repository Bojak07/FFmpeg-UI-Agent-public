"""SQLite-persistence för projekt (Stadie 2).

All DB-access samlas i denna modul så att den i Stadie 3 kan bytas mot en
moln-DB utan att röra resten av appen. Ljudfilerna ligger kvar på disk i
WORKSPACE; DB:n lagrar struktur (projekt, spår, historik) och mixerinställningar.

DB-sökvägen läses vid varje anrop (modulvariabeln DB_PATH) så att tester kan
peka den mot en temporär fil. Miljövariabeln FFMPEG_UI_DB_PATH styr platsen.
"""

import json
import os
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path

DB_PATH = Path(os.environ.get("FFMPEG_UI_DB_PATH", "data/projects.db"))

_SCHEMA = """
CREATE TABLE IF NOT EXISTS projects (
    id         TEXT PRIMARY KEY,
    name       TEXT NOT NULL,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS tracks (
    id            TEXT PRIMARY KEY,
    project_id    TEXT NOT NULL REFERENCES projects(id),
    position      INTEGER NOT NULL,
    dir           TEXT NOT NULL,
    current_index INTEGER,
    history_json  TEXT NOT NULL DEFAULT '[]',
    muted         INTEGER NOT NULL DEFAULT 0,
    solo          INTEGER NOT NULL DEFAULT 0,
    volume        REAL NOT NULL DEFAULT 1.0,
    source_name   TEXT NOT NULL DEFAULT '',
    offset        REAL NOT NULL DEFAULT 0.0
);
CREATE INDEX IF NOT EXISTS idx_tracks_project ON tracks(project_id);
CREATE TABLE IF NOT EXISTS clips (
    id          TEXT PRIMARY KEY,
    project_id  TEXT NOT NULL REFERENCES projects(id),
    track_id    TEXT NOT NULL,
    position    INTEGER NOT NULL,
    source_path TEXT NOT NULL,
    source_name TEXT NOT NULL,
    start_sec   REAL NOT NULL DEFAULT 0.0,
    trim_in     REAL NOT NULL DEFAULT 0.0,
    trim_out    REAL NOT NULL DEFAULT 0.0,
    gain_db     REAL,
    fade_type   TEXT,
    fade_sec    REAL,
    duration    REAL NOT NULL DEFAULT 0.0
);
CREATE INDEX IF NOT EXISTS idx_clips_project ON clips(project_id);
CREATE TABLE IF NOT EXISTS library (
    id         TEXT PRIMARY KEY,
    name       TEXT NOT NULL,
    duration   REAL NOT NULL,
    added_at   REAL NOT NULL,
    filename   TEXT NOT NULL,
    folder     TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS settings (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""


def _connect() -> sqlite3.Connection:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.executescript(_SCHEMA)
    # Migration: äldre DB:er saknar source_name-kolumnen
    cols = {row["name"] for row in conn.execute("PRAGMA table_info(tracks)")}
    if "source_name" not in cols:
        conn.execute("ALTER TABLE tracks ADD COLUMN source_name TEXT NOT NULL DEFAULT ''")
    if "offset" not in cols:
        conn.execute("ALTER TABLE tracks ADD COLUMN offset REAL NOT NULL DEFAULT 0.0")
    # Migration: äldre DB:er saknar folder-kolumnen (mappimport till biblioteket)
    lib_cols = {row["name"] for row in conn.execute("PRAGMA table_info(library)")}
    if "folder" not in lib_cols:
        conn.execute("ALTER TABLE library ADD COLUMN folder TEXT NOT NULL DEFAULT ''")
    conn.commit()
    return conn


@contextmanager
def _db():
    conn = _connect()
    try:
        yield conn
    finally:
        conn.close()


# ── Projekt ───────────────────────────────────────────────────────────────────

def list_projects() -> list[dict]:
    """Sparade projekt, senaste uppdaterat först."""
    with _db() as conn:
        rows = conn.execute(
            """SELECT p.id, p.name, p.created_at, p.updated_at,
                      (SELECT COUNT(*) FROM tracks t WHERE t.project_id = p.id) AS track_count
               FROM projects p ORDER BY p.updated_at DESC"""
        ).fetchall()
    return [dict(r) for r in rows]


def get_project(pid: str) -> dict | None:
    with _db() as conn:
        row = conn.execute("SELECT * FROM projects WHERE id = ?", (pid,)).fetchone()
    return dict(row) if row else None


def upsert_project(pid: str, name: str) -> None:
    """Skapar projektet eller uppdaterar namn + tidsstämpel."""
    now = time.time()
    with _db() as conn:
        conn.execute(
            """INSERT INTO projects (id, name, created_at, updated_at) VALUES (?, ?, ?, ?)
               ON CONFLICT(id) DO UPDATE
               SET name = excluded.name, updated_at = excluded.updated_at""",
            (pid, name, now, now),
        )
        conn.commit()


def delete_project(pid: str) -> None:
    with _db() as conn:
        conn.execute("DELETE FROM tracks WHERE project_id = ?", (pid,))
        conn.execute("DELETE FROM clips WHERE project_id = ?", (pid,))
        conn.execute("DELETE FROM projects WHERE id = ?", (pid,))
        conn.commit()


# ── Spår ──────────────────────────────────────────────────────────────────────

def get_tracks(pid: str) -> list[dict]:
    """Spår i position-ordning (utan klipp — se get_clips)."""
    with _db() as conn:
        rows = conn.execute(
            "SELECT * FROM tracks WHERE project_id = ? ORDER BY position", (pid,)
        ).fetchall()
    tracks = []
    for row in rows:
        t = dict(row)
        t.pop("current_index", None)
        t.pop("history_json", None)
        t["muted"] = bool(t["muted"])
        t["solo"] = bool(t["solo"])
        tracks.append(t)
    return tracks


def get_clips(pid: str) -> list[dict]:
    """Alla klipp i ett projekt, i spårets och därefter klipps position-ordning."""
    with _db() as conn:
        rows = conn.execute(
            """SELECT c.* FROM clips c JOIN tracks t ON t.id = c.track_id
               WHERE c.project_id = ? ORDER BY t.position, c.position""",
            (pid,),
        ).fetchall()
    return [dict(r) for r in rows]


def replace_clips(pid: str, clips: list[dict]) -> None:
    """Fullständig ersättning av alla klipp för ett projekt (billigt — max ~hundra rader)."""
    with _db() as conn:
        conn.execute("DELETE FROM clips WHERE project_id = ?", (pid,))
        conn.executemany(
            """INSERT INTO clips (id, project_id, track_id, position, source_path,
                                   source_name, start_sec, trim_in, trim_out, gain_db,
                                   fade_type, fade_sec, duration)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            [
                (
                    c["id"], pid, c["track_id"], c["position"], c["source_path"],
                    c["source_name"], float(c["start_sec"]), float(c.get("trim_in") or 0.0),
                    float(c.get("trim_out") or 0.0), c.get("gain_db"), c.get("fade_type"),
                    c.get("fade_sec"), float(c.get("duration") or 0.0),
                )
                for c in clips
            ],
        )
        conn.commit()


# ── Ljudbibliotek (globalt, oberoende av projekt) ───────────────────────────────

def list_library() -> list[dict]:
    """Bibliotekets filer, äldst först."""
    with _db() as conn:
        rows = conn.execute(
            "SELECT id, name, duration, added_at, filename, folder "
            "FROM library ORDER BY added_at, rowid"
        ).fetchall()
    return [dict(r) for r in rows]


def add_library_entry(lib_id: str, name: str, duration: float, filename: str,
                      folder: str = "") -> None:
    with _db() as conn:
        conn.execute(
            "INSERT INTO library (id, name, duration, added_at, filename, folder) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (lib_id, name, duration, time.time(), filename, folder),
        )
        conn.commit()


def delete_library_entry(lib_id: str) -> None:
    with _db() as conn:
        conn.execute("DELETE FROM library WHERE id = ?", (lib_id,))
        conn.commit()


# ── App-inställningar (globala key/value — t.ex. LLM-leverantörskonfig) ────────

def get_setting(key: str) -> str | None:
    """Sparat värde för nyckeln, eller None om nyckeln saknas."""
    with _db() as conn:
        row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else None


def set_setting(key: str, value: str) -> None:
    with _db() as conn:
        conn.execute(
            """INSERT INTO settings (key, value) VALUES (?, ?)
               ON CONFLICT(key) DO UPDATE SET value = excluded.value""",
            (key, value),
        )
        conn.commit()


def delete_setting(key: str) -> None:
    with _db() as conn:
        conn.execute("DELETE FROM settings WHERE key = ?", (key,))
        conn.commit()


def replace_tracks(pid: str, tracks: list[dict]) -> None:
    """Fullständig ersättning av alla spår för ett projekt (max 10 rader — billigt).

    Each dict needs: id, position, dir, muted, solo, volume, source_name, offset.
    Klipp persisteras separat via replace_clips; historik/ångra ligger i
    undo-filerna på disk (se main.py).
    """
    with _db() as conn:
        conn.execute("DELETE FROM tracks WHERE project_id = ?", (pid,))
        conn.executemany(
            """INSERT INTO tracks (id, project_id, position, dir,
                                   muted, solo, volume, source_name, offset)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            [
                (
                    t["id"], pid, t["position"], t["dir"],
                    int(t["muted"]), int(t["solo"]), float(t["volume"]),
                    t.get("source_name", ""), float(t.get("offset", 0.0)),
                )
                for t in tracks
            ],
        )
        conn.commit()