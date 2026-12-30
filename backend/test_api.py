"""End-to-end smoke test av API-kontraktet som frontenden förlitar sig på (Stadie 3 — klippmodell).

Kör med:  pytest            (från /backend)
"""

import io
import json
import os
import shutil
import subprocess
import threading
import time
import zipfile
from pathlib import Path

import openai
import pytest
from fastapi.testclient import TestClient

# Testerna får inte bero av att backend/.env finns — sätt default-LLM-miljövariabler
# INNAN import av main (load_dotenv sätter aldrig om redan satta variabler).
os.environ.setdefault("LLM_BASE_URL", "http://llm.test/v1")
os.environ.setdefault("LLM_API_KEY", "test-key")

import audio_gen
import audio_stt
import library_jobs
import main
import storage
from ffmpeg_engine import (
    EditOperation,
    _run_single_op,
    export_audio,
    get_audio_duration,
    mix_export,
)
from main import app, projects

client = TestClient(app)


def make_wav(path: Path, seconds: float = 3.0) -> Path:
    """Genererar en testfil med ffmpeg (lavfi kräver ingen extern ljudkälla)."""
    subprocess.run(
        [
            "ffmpeg", "-y",
            "-f", "lavfi", "-i", "sine=frequency=440:duration=" + str(seconds),
            "-ar", "44100", "-ac", "2", "-c:a", "pcm_s16le",
            str(path),
        ],
        capture_output=True, text=True, check=True,
    )
    return path


@pytest.fixture(autouse=True)
def isolated_db(tmp_path):
    """Varje test kör mot en färsk SQLite-fil så att riktiga DB:n inte påverkas."""
    old = storage.DB_PATH
    storage.DB_PATH = tmp_path / "test_projects.db"
    yield
    storage.DB_PATH = old


@pytest.fixture(autouse=True)
def isolated_library_jobs(tmp_path, monkeypatch):
    """Håller jobbregister och exporter borta från andra tester och riktiga data."""
    monkeypatch.setattr(library_jobs, "EXPORTS_DIR", tmp_path / "exports" / "library")
    with library_jobs._jobs_lock:
        library_jobs._jobs.clear()
    yield
    with library_jobs._jobs_lock:
        library_jobs._jobs.clear()


@pytest.fixture
def library(tmp_path, monkeypatch):
    """Isolerat bibliotek så testerna aldrig rör det riktiga workspace/library."""
    lib_dir = tmp_path / "library"
    monkeypatch.setattr(main, "LIBRARY_DIR", lib_dir)
    return lib_dir


def _import_lib(client_, tmp_path: Path, name: str, seconds: float) -> dict:
    """Importerar en ljudfil till biblioteket och returnerar dess post."""
    src = make_wav(tmp_path / f"{name}_{seconds}s.wav", seconds)
    with src.open("rb") as fh:
        res = client_.post("/api/library/import",
                           files={"files": (f"{name}.wav", fh, "audio/wav")})
    assert res.status_code == 200, res.text
    return res.json()[-1]


def _import_lib_at_path(
    client_, tmp_path: Path, name: str, rel_path: str, seconds: float = 1.0
) -> dict:
    src = make_wav(tmp_path / f"{name}_source.wav", seconds)
    with src.open("rb") as fh:
        res = client_.post(
            "/api/library/import",
            files=[("files", (Path(rel_path).name, fh, "audio/wav"))],
            data={"paths": [rel_path]},
        )
    assert res.status_code == 200, res.text
    return res.json()[-1]


def _wait_for_library_job(client_, job_id: str, timeout: float = 30.0) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        res = client_.get(f"/api/library/jobs/{job_id}")
        assert res.status_code == 200, res.text
        job = res.json()
        if job["status"] in ("completed", "failed"):
            return job
        time.sleep(0.05)
    pytest.fail(f"Biblioteksjobbet {job_id} blev inte klart inom {timeout} s")


# ── Stubba OpenAI så /prompt kan testas utan nätverk ──────────────────────────
_captured_prompt_calls: list[dict] = []


class _StubClient:
    content = ""

    class _Chat:
        class _Completions:
            def create(self, **kwargs):
                _captured_prompt_calls.append(kwargs)
                msg = type("_Msg", (), {"content": _StubClient.content})()
                choice = type("_Choice", (), {"message": msg})()
                return type("_Comp", (), {"choices": [choice]})()

        completions = _Completions()

    chat = _Chat()


main.OpenAI = lambda **kwargs: _StubClient()  # type: ignore[assignment]


@pytest.fixture
def project(tmp_path):
    """Ett importerat projekt med ett spår och ett 3s-klipp, redo för redigering."""
    src = make_wav(tmp_path / "test_input.wav")
    with src.open("rb") as fh:
        res = client.post("/api/projects/import",
                          files={"file": ("test_input.wav", fh, "audio/wav")})
    assert res.status_code == 200, res.text

    pid = res.json()["project_id"]
    tid = res.json()["tracks"][0]["id"]
    dest = main.WORKSPACE / pid
    assert (dest / "mix.wav").exists(), "importen renderade inte mix.wav"

    yield client, pid, tid

    shutil.rmtree(dest, ignore_errors=True)
    projects.pop(pid, None)


@pytest.fixture
def empty_project(tmp_path):
    """Ett tomt projekt för AI-operationer som inte har något klippmål."""
    res = client.post("/api/projects")
    assert res.status_code == 200, res.text
    state = res.json()
    pid = state["project_id"]
    dest = main.WORKSPACE / pid
    yield client, pid, state["tracks"][0]["id"]
    shutil.rmtree(dest, ignore_errors=True)
    projects.pop(pid, None)


def t0(state: dict) -> dict:
    """Första spåret i ett state-svar."""
    return state["tracks"][0]


def track_url(pid: str, tid: str, action: str) -> str:
    return f"/api/projects/{pid}/tracks/{tid}/{action}"


def prompt_url(pid: str) -> str:
    """Den globala AI-chatten — projektnivå, inte spårnivå."""
    return f"/api/projects/{pid}/prompt"


def brainstorm_url(pid: str) -> str:
    return f"/api/projects/{pid}/brainstorm"


def import_to(client_, pid: str, tid: str, tmp_path: Path, seconds: float = 3.0,
              start_sec: float | None = None) -> dict:
    """Importerar en ny ljudfil som klipp på ett spår."""
    src = make_wav(tmp_path / f"second_{seconds}s.wav", seconds)
    data = {"start_sec": start_sec} if start_sec is not None else {}
    with src.open("rb") as fh:
        res = client_.post(track_url(pid, tid, "import"),
                           files={"file": ("second.wav", fh, "audio/wav")}, data=data)
    assert res.status_code == 200, res.text
    return res.json()


def mix_path(pid: str, index: int = 0) -> Path:
    """Spårets renderade mix.wav (dir finns bara i minnesmodellen, inte i state)."""
    t = projects[pid]["tracks"][index]
    base = main.WORKSPACE / pid
    if t["dir"]:
        base = base / t["dir"]
    return base / "mix.wav"


# ── Import och spår ───────────────────────────────────────────────────────────


def test_import_creates_project_with_clip(project):
    client_, pid, tid = project
    state = client_.get(f"/api/projects/{pid}").json()
    assert len(state["tracks"]) == 1
    t = t0(state)
    assert len(t["clips"]) == 1
    assert t["clips"][0]["duration"] == pytest.approx(3.0, abs=0.15)
    assert t["duration"] == pytest.approx(3.0, abs=0.15)
    assert t["audio_url"] and "mix.wav?v=" in t["audio_url"]
    assert t["can_undo"] is False and t["can_redo"] is False


def test_import_to_track_adds_clip_at_start(project, tmp_path):
    client_, pid, tid = project
    state = import_to(client_, pid, tid, tmp_path, 3.0, start_sec=2.0)
    t = t0(state)
    assert len(t["clips"]) == 2
    assert t["clips"][1]["start"] == pytest.approx(2.0)
    assert t["duration"] == pytest.approx(5.0, abs=0.2)
    assert main.get_audio_duration(mix_path(pid)) == pytest.approx(5.0, abs=0.2)


def test_import_to_track_rejects_non_audio(project, tmp_path):
    client_, pid, tid = project
    src = tmp_path / "notaudio.wav"
    src.write_bytes("DETTA ÄR INGEN LJUDDATA".encode())
    with src.open("rb") as fh:
        res = client_.post(track_url(pid, tid, "import"),
                           files={"file": ("notaudio.wav", fh, "audio/wav")})
    assert res.status_code == 400


def test_add_and_remove_empty_track(project):
    client_, pid, tid = project
    res = client_.post(f"/api/projects/{pid}/tracks")
    assert res.status_code == 200, res.text
    state = res.json()
    assert len(state["tracks"]) == 2
    assert state["tracks"][1]["clips"] == [] and state["tracks"][1]["audio_url"] is None
    res = client_.delete(f"/api/projects/{pid}/tracks/{state['tracks'][1]['id']}")
    assert res.status_code == 200, res.text
    assert len(res.json()["tracks"]) == 1


def test_mixer_patch_persists_across_restart(project):
    client_, pid, tid = project
    res = client_.patch(f"/api/projects/{pid}/tracks/{tid}",
                        json={"muted": True, "volume": 0.5, "offset": 4.0})
    assert res.status_code == 200, res.text
    projects.pop(pid, None)  # tvingar återhämtning från DB + disk
    state = client_.get(f"/api/projects/{pid}").json()
    t = t0(state)
    assert t["muted"] is True and t["volume"] == 0.5 and t["offset"] == 4.0
    assert len(t["clips"]) == 1


# ── Klipp: patch, split, delete ───────────────────────────────────────────────


def test_clip_patch_move_and_trim(project):
    client_, pid, tid = project
    cid = t0(client_.get(f"/api/projects/{pid}").json())["clips"][0]["id"]
    url = f"/api/projects/{pid}/tracks/{tid}/clips/{cid}"
    res = client_.patch(url, json={"start_sec": 1.5})
    assert res.status_code == 200, res.text
    assert t0(res.json())["duration"] == pytest.approx(4.5, abs=0.2)
    res = client_.patch(url, json={"trim_in": 0.5, "trim_out": 2.5})
    assert res.status_code == 200, res.text
    assert t0(res.json())["clips"][0]["duration"] == pytest.approx(2.0, abs=0.15)
    assert main.get_audio_duration(mix_path(pid)) == pytest.approx(3.5, abs=0.2)
    # Ogiltig trimning => 400 och oförändrat tillstånd
    res = client_.patch(url, json={"trim_in": 9.0})
    assert res.status_code == 400
    # Negativ start (drag "över början") klampas till 0 istället för 422
    res = client_.patch(url, json={"start_sec": -0.5})
    assert res.status_code == 200, res.text
    assert t0(res.json())["clips"][0]["start"] == 0.0


def test_clip_patch_trim_out_clamped_to_source(project):
    # trim_out får aldrig överstiga källans längd (3s) — annars blir den lagrade
    # trim_out längre än det renderade ljudet och frontend ritar ett för brett block.
    client_, pid, tid = project
    cid = t0(client_.get(f"/api/projects/{pid}").json())["clips"][0]["id"]
    url = f"/api/projects/{pid}/tracks/{tid}/clips/{cid}"
    res = client_.patch(url, json={"trim_out": 10.0})
    assert res.status_code == 200, res.text
    clip = t0(res.json())["clips"][0]
    assert clip["trim_out"] == pytest.approx(3.0, abs=0.2)
    assert clip["duration"] == pytest.approx(3.0, abs=0.2)


def test_clip_patch_summaries_are_specific(project):
    # Manuella PATCH:ar loggar vad som faktiskt ändrades — frontendn skickar hela
    # klippstate vid varje drag, så oförändrade fält får inte bidra till sammanfattningen.
    client_, pid, tid = project
    cid = t0(client_.get(f"/api/projects/{pid}").json())["clips"][0]["id"]
    url = f"/api/projects/{pid}/tracks/{tid}/clips/{cid}"

    def last_summary(res):
        return res.json()["history"][-1]["summary"]

    res = client_.patch(url, json={"start_sec": 1.5})
    assert res.status_code == 200, res.text
    assert last_summary(res) == "Flyttade klipp 'test_input.wav' till 1.5 s"
    # Samma läge igen (echo från frontendn) → inget ändrades → fallback
    res = client_.patch(url, json={"start_sec": 1.5})
    assert last_summary(res) == "Ändrade klipp"
    res = client_.patch(url, json={"gain_db": -6.0})
    assert last_summary(res) == "Justerade volymen på klipp 'test_input.wav' (-6.0 dB)"
    # Ärvd gain ska inte läcka in i sammanfattningen när endast trimmen ändras
    res = client_.patch(url, json={"trim_in": 0.5, "trim_out": 2.5})
    assert last_summary(res) == "Trimmade klipp 'test_input.wav' (0.5–2.5 s)"
    # Flytt till annat spår + ny position → en kombinerad del
    tid2 = client_.post(f"/api/projects/{pid}/tracks").json()["tracks"][-1]["id"]
    res = client_.patch(url, json={"track_id": tid2, "start_sec": 0.5})
    assert last_summary(res) == "Flyttade klipp 'test_input.wav' till spår 2 vid 0.5 s"


def test_clip_move_between_tracks(project, tmp_path):
    client_, pid, tid = project
    res = client_.post(f"/api/projects/{pid}/tracks")
    tid2 = res.json()["tracks"][-1]["id"]
    cid = t0(client_.get(f"/api/projects/{pid}").json())["clips"][0]["id"]
    res = client_.patch(f"/api/projects/{pid}/tracks/{tid}/clips/{cid}",
                        json={"track_id": tid2})
    assert res.status_code == 200, res.text
    state = res.json()
    assert state["tracks"][0]["clips"] == []
    assert len(state["tracks"][1]["clips"]) == 1
    dir2 = projects[pid]["tracks"][1]["dir"]
    assert (main.WORKSPACE / pid / dir2 / "mix.wav").exists()


def test_clip_split_undo_redo(project):
    client_, pid, tid = project
    cid = t0(client_.get(f"/api/projects/{pid}").json())["clips"][0]["id"]
    res = client_.post(f"/api/projects/{pid}/tracks/{tid}/clips/{cid}/split",
                       json={"at_sec": 1.5})
    assert res.status_code == 200, res.text
    clips = t0(res.json())["clips"]
    assert len(clips) == 2
    assert clips[0]["duration"] == pytest.approx(1.5, abs=0.15)
    assert clips[1]["start"] == pytest.approx(1.5)
    assert clips[1]["duration"] == pytest.approx(1.5, abs=0.15)
    # Utanför klippet => 400
    res = client_.post(f"/api/projects/{pid}/tracks/{tid}/clips/{cid}/split",
                       json={"at_sec": 5.0})
    assert res.status_code == 400
    res = client_.post(f"/api/projects/{pid}/undo")
    assert res.status_code == 200, res.text
    assert len(t0(res.json())["clips"]) == 1
    res = client_.post(f"/api/projects/{pid}/redo")
    assert res.status_code == 200, res.text
    assert len(t0(res.json())["clips"]) == 2


def test_clip_delete_and_undo(project, tmp_path):
    client_, pid, tid = project
    import_to(client_, pid, tid, tmp_path)
    cid = t0(client_.get(f"/api/projects/{pid}").json())["clips"][-1]["id"]
    res = client_.delete(f"/api/projects/{pid}/tracks/{tid}/clips/{cid}")
    assert res.status_code == 200, res.text
    assert len(t0(res.json())["clips"]) == 1
    res = client_.post(f"/api/projects/{pid}/undo")
    assert res.status_code == 200, res.text
    assert len(t0(res.json())["clips"]) == 2


# ── Place (AI-arrangering) ────────────────────────────────────────────────────


def test_place_via_edit_and_undo(project, tmp_path, library):
    client_, pid, tid = project
    a = _import_lib(client_, tmp_path, "trumma", 2.0)
    b = _import_lib(client_, tmp_path, "bas", 3.0)
    c = _import_lib(client_, tmp_path, "svine", 4.0)
    res = client_.post(track_url(pid, tid, "edit"), json={
        "summary": "AI-arrangerade trummor och bas",
        "operations": [
            {"action": "place", "lib_id": a["id"], "track_id": tid, "start_sec": 0.0},
            {"action": "place", "lib_id": b["id"], "track_id": tid,
             "start_sec": 2.0, "gain_db": -3.0},
            {"action": "place", "lib_id": c["id"], "track_id": "new_1", "start_sec": 1.5},
        ],
    })
    assert res.status_code == 200, res.text
    state = res.json()
    assert len(state["tracks"]) == 2
    t1 = state["tracks"][0]
    assert state["history"][-1]["summary"] == "AI-arrangerade trummor och bas"
    # Importklippet (0–3 s) och båda placeringarna överlappar → tyst mergat till
    # ETT klipp vars ljud är den blandade renderningen (0–5 s)
    assert len(t1["clips"]) == 1
    assert t1["clips"][0]["name"] == "test_input.wav + trumma.wav + bas.wav"
    assert t1["duration"] == pytest.approx(5.0, abs=0.3)
    new_t = state["tracks"][1]
    assert len(new_t["clips"]) == 1
    assert new_t["duration"] == pytest.approx(5.5, abs=0.3)
    assert new_t["clips"][0]["name"] == "svine.wav"
    # Ångra: det skapade spåret försvinner och spår 1 återgår till importklippet
    res = client_.post(f"/api/projects/{pid}/undo")
    assert res.status_code == 200, res.text
    state = res.json()
    assert len(state["tracks"]) == 1
    assert len(t0(state)["clips"]) == 1
    assert t0(state)["duration"] == pytest.approx(3.0, abs=0.2)
    assert t0(state)["can_undo"] is False and t0(state)["can_redo"] is True
    res = client_.post(f"/api/projects/{pid}/redo")
    assert res.status_code == 200, res.text
    assert len(res.json()["tracks"]) == 2


def test_place_validation(project, tmp_path, library, monkeypatch):
    client_, pid, tid = project
    a = _import_lib(client_, tmp_path, "trumma", 2.0)
    res = client_.post(track_url(pid, tid, "edit"), json={
        "summary": "x", "operations": [{"action": "place", "lib_id": "lib_nope", "track_id": tid}],
    })
    assert res.status_code == 404
    res = client_.post(track_url(pid, tid, "edit"), json={
        "summary": "x", "operations": [{"action": "place", "lib_id": a["id"], "track_id": "tr_deadbeef"}],
    })
    assert res.status_code == 404
    res = client_.post(track_url(pid, tid, "edit"), json={
        "summary": "x", "operations": [{"action": "place", "lib_id": a["id"], "track_id": "new_0"}],
    })
    assert res.status_code == 422
    res = client_.post(track_url(pid, tid, "edit"), json={
        "summary": "x", "operations": [{"action": "place", "track_id": tid}],
    })
    assert res.status_code == 422
    monkeypatch.setattr(main, "MAX_TRACKS", 1)
    res = client_.post(track_url(pid, tid, "edit"), json={
        "summary": "x", "operations": [{"action": "place", "lib_id": a["id"], "track_id": "new_1"}],
    })
    assert res.status_code == 400


# ── Move: AI flyttar klipp mellan spår ───────────────────────────────────────


def test_move_action_between_tracks(project):
    client_, pid, tid = project
    cid = t0(client_.get(f"/api/projects/{pid}").json())["clips"][0]["id"]
    url = track_url(pid, tid, "edit")
    # Flytta till nytt spår: lokala starttiden (0) behålls, spår 1 blir tomt
    res = client_.post(url, json={
        "summary": "Flyttade klippet",
        "operations": [{"action": "move", "clip_id": cid, "track_id": "new_1"}],
    })
    assert res.status_code == 200, res.text
    state = res.json()
    assert len(state["tracks"]) == 2
    assert state["tracks"][0]["clips"] == []
    moved = state["tracks"][1]["clips"][0]
    assert moved["name"] == "test_input.wav"
    assert moved["start"] == 0.0
    assert state["history"][-1]["summary"] == "Flyttade klippet"
    # Flytta tillbaka till det gamla spåret med ny start — det tomma spåret finns kvar
    res = client_.post(url, json={
        "summary": "Flyttade tillbaka",
        "operations": [{"action": "move", "clip_id": moved["id"],
                        "track_id": tid, "start_sec": 2.0}],
    })
    state = res.json()
    assert len(state["tracks"]) == 2
    assert t0(state)["clips"][0]["start"] == pytest.approx(2.0)
    assert state["tracks"][1]["clips"] == []
    # Ångra: klippet ligger igen på det nya spåret vid 0 s
    res = client_.post(f"/api/projects/{pid}/undo")
    assert res.status_code == 200, res.text
    state = res.json()
    assert t0(state)["clips"] == []
    assert state["tracks"][1]["clips"][0]["start"] == 0.0


def test_move_validation(project, tmp_path):
    client_, pid, tid = project
    cid = t0(client_.get(f"/api/projects/{pid}").json())["clips"][0]["id"]
    # Två klipp i projektet — utan clip_id är målet otydligt och måste listas
    import_to(client_, pid, tid, tmp_path, 2.0)
    url = track_url(pid, tid, "edit")
    res = client_.post(url, json={
        "summary": "x", "operations": [{"action": "move", "track_id": tid}],
    })
    assert res.status_code == 422  # utan clip_id
    res = client_.post(url, json={
        "summary": "x", "operations": [{"action": "move", "clip_id": cid}],
    })
    assert res.status_code == 422  # utan track_id
    res = client_.post(url, json={
        "summary": "x", "operations": [{"action": "move", "clip_id": cid, "track_id": "new_0"}],
    })
    assert res.status_code == 422  # ogiltig new_<n>-syntax
    res = client_.post(url, json={
        "summary": "x", "operations": [{"action": "move", "clip_id": cid, "track_id": "tr_deadbeef"}],
    })
    assert res.status_code == 404  # okänt spår


def test_move_to_track_by_number(project):
    """Små modeller refererar spår med nummer ('spår 2') i stället för id:t —
    numret måste lösa mot ett befintligt spår, aldrig skapa ett nytt."""
    client_, pid, tid = project
    cid = t0(client_.get(f"/api/projects/{pid}").json())["clips"][0]["id"]
    res = client_.post(f"/api/projects/{pid}/tracks")
    tid2 = res.json()["tracks"][-1]["id"]
    url = track_url(pid, tid, "edit")
    # "spår 2" → spår 2 i projektordningen; inget nytt spår ska skapas
    res = client_.post(url, json={
        "summary": "Flyttade till spår 2",
        "operations": [{"action": "move", "clip_id": cid, "track_id": "spår 2"}],
    })
    assert res.status_code == 200, res.text
    state = res.json()
    assert len(state["tracks"]) == 2
    assert state["tracks"][0]["clips"] == []
    assert state["tracks"][1]["id"] == tid2
    assert len(state["tracks"][1]["clips"]) == 1
    # Rent nummer funkar också: "1" → tillbaka till spår 1
    moved = state["tracks"][1]["clips"][0]
    res = client_.post(url, json={
        "summary": "Flyttade tillbaka",
        "operations": [{"action": "move", "clip_id": moved["id"], "track_id": "1"}],
    })
    assert res.status_code == 200, res.text
    state = res.json()
    assert len(state["tracks"]) == 2
    assert len(state["tracks"][0]["clips"]) == 1
    # Spårnummer utanför projektet → 422 med tydligt fel
    res = client_.post(url, json={
        "summary": "x", "operations": [{"action": "move", "clip_id": cid, "track_id": "9"}],
    })
    assert res.status_code == 422


def test_move_infers_clip_when_project_has_exactly_one(project):
    client_, pid, tid = project
    cid = t0(client_.get(f"/api/projects/{pid}").json())["clips"][0]["id"]
    url = track_url(pid, tid, "edit")
    # Utan clip_id men med exakt ett klipp i projektet är målet entydigt;
    # new_1 skapar destinationsspåret (spår 2)
    res = client_.post(url, json={
        "summary": "Flyttade",
        "operations": [{"action": "move", "track_id": "new_1"}],
    })
    assert res.status_code == 200, res.text
    state = res.json()
    assert len(state["tracks"]) == 2
    assert state["tracks"][0]["clips"] == []
    assert state["tracks"][1]["clips"][0]["id"] == cid


def test_move_without_clip_id_lists_available_clips(project, tmp_path):
    client_, pid, tid = project
    import_to(client_, pid, tid, tmp_path, 2.0)
    state = client_.get(f"/api/projects/{pid}").json()
    ids = [c["id"] for t in state["tracks"] for c in t["clips"]]
    assert len(ids) == 2
    url = track_url(pid, tid, "edit")
    res = client_.post(url, json={
        "summary": "x", "operations": [{"action": "move", "track_id": "new_1"}],
    })
    assert res.status_code == 422
    detail = res.json()["detail"]
    assert all(i in detail for i in ids)  # båda klippen listas så felet går att åtgärda


def test_place_without_lib_id_explains_library_scope(project):
    client_, pid, tid = project
    url = track_url(pid, tid, "edit")
    res = client_.post(url, json={
        "summary": "x", "operations": [{"action": "place", "track_id": "new_1"}],
    })
    assert res.status_code == 422
    detail = res.json()["detail"]
    assert "lib_id" in detail and "move" in detail  # pekar ut rätt operation i stället


def test_place_then_fade_on_new_track_single_plan(project, tmp_path, library):
    # Plan som placear på new_1 och därefter lägger fade på samma new-spår: fade-operationen
    # måste lösa new_<n> mot det spår place skapade tidigare i samma plan — annars
    # blir den halvtillämpad (klipp utan fade) och resten av planen faller.
    client_, pid, tid = project
    a = _import_lib(client_, tmp_path, "trumma", 2.5)
    res = client_.post(track_url(pid, tid, "edit"), json={
        "summary": "Placerade och fadeade",
        "operations": [
            {"action": "place", "lib_id": a["id"], "track_id": "new_1", "start_sec": 0.0,
             "gain_db": -6.0},
            {"action": "fade", "track_id": "new_1", "fade_type": "out", "duration_sec": 1.0},
        ],
    })
    assert res.status_code == 200, res.text
    state = res.json()
    assert len(state["tracks"]) == 2
    clip = state["tracks"][1]["clips"][0]
    assert clip["gain_db"] == pytest.approx(-6.0)
    assert clip["fade_type"] == "out" and clip["fade_sec"] == pytest.approx(1.0)


def test_failed_plan_rolls_back_state(project, tmp_path, library):
    # Plan som fallerar efteråt lämnar inget halvtillämpat tillstånd: det placeade
    # spåret/klippet rullas tillbaka, inget history-steg och inget ångra-läge.
    client_, pid, tid = project
    a = _import_lib(client_, tmp_path, "trumma", 2.0)
    res = client_.post(track_url(pid, tid, "edit"), json={
        "summary": "x",
        "operations": [
            {"action": "place", "lib_id": a["id"], "track_id": "new_1", "start_sec": 0.0},
            {"action": "fade", "track_id": "tr_deadbeef", "fade_type": "out", "duration_sec": 1.0},
        ],
    })
    assert res.status_code == 404
    state = client_.get(f"/api/projects/{pid}").json()
    assert len(state["tracks"]) == 1
    assert len(t0(state)["clips"]) == 1
    assert state["history"] == []
    assert t0(state)["can_undo"] is False


# ── Klippnivå-redigering (volume/trim/cut/process/clip_id) ────────────────────


def test_edit_volume_is_additive_per_clip(project, tmp_path):
    client_, pid, tid = project
    import_to(client_, pid, tid, tmp_path)
    url = track_url(pid, tid, "edit")
    res = client_.post(url, json={"summary": "sänk", "operations": [{"action": "volume", "gain_db": -3.0}]})
    assert res.status_code == 200, res.text
    clips = t0(res.json())["clips"]
    assert all(c["gain_db"] == pytest.approx(-3.0) for c in clips)
    res = client_.post(url, json={"summary": "sänk igen", "operations": [{"action": "volume", "gain_db": -2.0}]})
    assert all(c["gain_db"] == pytest.approx(-5.0) for c in t0(res.json())["clips"])


def test_volume_region_outside_source_is_noop(tmp_path):
    src = make_wav(tmp_path / "source.wav", 1.0)
    dst = tmp_path / "output.wav"
    op = EditOperation.model_validate(
        {"action": "volume", "start_sec": 5.0, "end_sec": 6.0, "gain_db": -3.0}
    )

    _run_single_op(op, src, dst)

    assert dst.exists()
    assert get_audio_duration(dst) == pytest.approx(get_audio_duration(src))


def test_edit_trim_and_cut_region(project):
    client_, pid, tid = project
    url = track_url(pid, tid, "edit")
    res = client_.post(url, json={
        "summary": "klipp till 1-2s", "operations": [{"action": "trim", "start_sec": 1.0, "end_sec": 2.0}],
    })
    assert res.status_code == 200, res.text
    c = t0(res.json())["clips"][0]
    assert c["trim_in"] == pytest.approx(1.0) and c["trim_out"] == pytest.approx(2.0)
    assert c["duration"] == pytest.approx(1.0, abs=0.15)
    # Cut på nytt klipp: regionen 0.25-0.75 tas bort → två delar
    res = client_.post(url, json={
        "summary": "ta bort mitt", "operations": [{"action": "cut", "start_sec": 0.25, "end_sec": 0.75}],
    })
    assert res.status_code == 200, res.text
    clips = t0(res.json())["clips"]
    assert len(clips) == 2
    assert clips[0]["duration"] == pytest.approx(0.25, abs=0.15)
    assert clips[1]["start"] == pytest.approx(0.75)
    assert clips[1]["duration"] == pytest.approx(0.25, abs=0.15)


def test_edit_process_speed_renders_new_file(project):
    client_, pid, tid = project
    res = client_.post(track_url(pid, tid, "edit"), json={
        "summary": "dubbelt temp", "operations": [{"action": "speed", "speed_factor": 2.0}],
    })
    assert res.status_code == 200, res.text
    c = t0(res.json())["clips"][0]
    assert c["duration"] == pytest.approx(1.5, abs=0.2)
    tdir = main.WORKSPACE / pid
    assert any(p.name.startswith("clip_") for p in tdir.iterdir())


def test_edit_process_effects_preserve_duration(project):
    # Ljudeffekterna processrenderar klippet; dessa ska inte ändra dess längd.
    client_, pid, tid = project
    ops = [
        {"action": "pitch", "pitch_semitones": 3.0},
        {"action": "reverse"},
        {"action": "modulation", "modulation_type": "chorus"},
        {"action": "modulation", "modulation_type": "aphaser"},
        {"action": "distortion", "crush_bits": 4},
        {"action": "stereo_width", "stereo_factor": 1.5},
        {"action": "denoise"},
        {"action": "deesser"},
        {"action": "declick"},
    ]
    for op in ops:
        res = client_.post(track_url(pid, tid, "edit"), json={"summary": "x", "operations": [op]})
        assert res.status_code == 200, res.text
        c = t0(res.json())["clips"][0]
        assert c["duration"] == pytest.approx(3.0, abs=0.15), op


def test_edit_process_echo_extends_clip_with_tail(project):
    # aecho lägger till en svans på ≈ fördröjningens längd efter källan —
    # klippet blir något längre och den nya längden lagras.
    client_, pid, tid = project
    res = client_.post(track_url(pid, tid, "edit"), json={
        "summary": "eko", "operations": [{"action": "echo", "echo_delay_ms": 250}],
    })
    assert res.status_code == 200, res.text
    c = t0(res.json())["clips"][0]
    assert c["duration"] == pytest.approx(3.25, abs=0.1)


def _clip_channels(clip: dict) -> int:
    """Kanalantalet i klippets källfil (workspace-relativ sökväg)."""
    src = main.WORKSPACE / clip["source_path"]
    res = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "a:0",
         "-show_entries", "stream=channels", "-of", "json", str(src)],
        capture_output=True, text=True, check=True,
    )
    return json.loads(res.stdout)["streams"][0]["channels"]


def test_edit_process_channel_layout(project):
    # make_wav skapar ett stereo-klipp: mono-konvertering ger 1 kanal, swap på
    # mono är en no-op-kopia, extract plockar ut en kanal som mono och
    # stereo ger tillbaka 2. Utanför kanalantalet ger extract 422.
    client_, pid, tid = project

    def edit(op):
        res = client_.post(track_url(pid, tid, "edit"), json={"summary": "x", "operations": [op]})
        assert res.status_code == 200, res.text
        return t0(res.json())["clips"][0]

    c = edit({"action": "channel", "channel_mode": "mono"})
    assert _clip_channels(c) == 1
    c = edit({"action": "channel", "channel_mode": "swap"})
    assert _clip_channels(c) == 1
    c = edit({"action": "channel", "channel_mode": "stereo"})
    assert _clip_channels(c) == 2
    c = edit({"action": "channel", "channel_mode": "extract", "channel_index": 1})
    assert _clip_channels(c) == 1
    res = client_.post(track_url(pid, tid, "edit"), json={
        "summary": "x",
        "operations": [{"action": "channel", "channel_mode": "extract", "channel_index": 5}],
    })
    assert res.status_code == 422
    assert "finns inte" in res.json()["detail"]


def test_prompt_effect_action_and_system_prompt_lists_effects(project):
    # AI-chatten kan tillämpa ljudeffekter, och systemprompten listar dem.
    client_, pid, tid = project
    _StubClient.content = json.dumps({
        "summary": "Spelade ljudet baklänges",
        "operations": [{"action": "reverse"}],
    })
    res = client_.post(prompt_url(pid), json={"prompt": "Spela baklänges", "track_id": tid})
    assert res.status_code == 200, res.text
    assert res.json()["history"][-1]["summary"] == "Spelade ljudet baklänges"
    system_content = _captured_prompt_calls[-1]["messages"][0]["content"]
    for action in ("pitch", "reverse", "echo", "modulation", "distortion",
                   "stereo_width", "denoise", "deesser", "declick", "channel"):
        assert action in system_content


def test_undo_redo_rerenders_mix_after_effect(project):
    # Processrenderade effekter byter klippets källfil. Ångra/gör om återställer
    # klippmetadata men måste också omrendera mix.wav — annars spelar transporten
    # fortfarande effekten och ångra verkar inte göra något audiomässigt.
    import hashlib
    client_, pid, tid = project
    mix = main.WORKSPACE / pid / "mix.wav"

    def md5() -> str:
        return hashlib.md5(mix.read_bytes()).hexdigest()

    original = md5()
    res = client_.post(track_url(pid, tid, "edit"), json={
        "summary": "Baklänges", "operations": [{"action": "reverse"}],
    })
    assert res.status_code == 200, res.text
    assert md5() != original  # effekten ändrar ljudet
    res = client_.post(f"/api/projects/{pid}/undo")
    assert res.status_code == 200, res.text
    assert md5() == original  # ångra återställer även den renderade ljudbilden
    res = client_.post(f"/api/projects/{pid}/redo")
    assert res.status_code == 200, res.text
    assert md5() != original  # gör om återinför effekten


def test_distortion_really_crushes_bits(project):
    # Regression: acrusher:s defaults (mix=0.5, aa=0.5) blandar in torrsignal
    # och brus — en 6-bitars crush ska ge ~128 kvantiseringsnivåer, ej tusentals.
    client_, pid, tid = project
    res = client_.post(track_url(pid, tid, "edit"), json={
        "summary": "Crush", "operations": [{"action": "distortion", "crush_bits": 6}],
    })
    assert res.status_code == 200, res.text
    clip = t0(res.json())["clips"][0]
    import wave
    from array import array
    with wave.open(str(main.WORKSPACE / clip["source_path"]), "rb") as w:
        samples = array("h", w.readframes(w.getnframes()))
    assert len(set(samples)) <= 200


def test_distortion_sample_rate_keeps_project_rate(project):
    # sample_rate decimerar för lo-fi-karaktär men filen måste förbli 44100 Hz
    # så att spårblandningen (amix/adelay) inte påverkas.
    client_, pid, tid = project
    res = client_.post(track_url(pid, tid, "edit"), json={
        "summary": "Lo-fi", "operations": [{"action": "distortion", "sample_rate": 8000}],
    })
    assert res.status_code == 200, res.text
    clip = t0(res.json())["clips"][0]
    import wave
    with wave.open(str(main.WORKSPACE / clip["source_path"]), "rb") as w:
        assert w.getframerate() == 44100


def test_edit_clip_id_targets_single_clip(project, tmp_path):
    client_, pid, tid = project
    import_to(client_, pid, tid, tmp_path)
    clips = t0(client_.get(f"/api/projects/{pid}").json())["clips"]
    res = client_.post(track_url(pid, tid, "edit"), json={
        "summary": "sänk klipp 2", "operations": [{"action": "volume", "clip_id": clips[1]["id"], "gain_db": -6.0}],
    })
    assert res.status_code == 200, res.text
    clips = t0(res.json())["clips"]
    assert clips[0]["gain_db"] is None
    assert clips[1]["gain_db"] == pytest.approx(-6.0)


# ── Merge: flytta klipp mellan spår ───────────────────────────────────────────


def test_merge_moves_clips_and_undo_restores(project, tmp_path):
    client_, pid, tid1 = project
    res = client_.post(f"/api/projects/{pid}/tracks")
    tid2 = res.json()["tracks"][-1]["id"]
    import_to(client_, pid, tid2, tmp_path, 2.0)
    client_.patch(f"/api/projects/{pid}/tracks/{tid2}", json={"offset": 5.0})
    res = client_.post(f"/api/projects/{pid}/tracks/merge", json={"track_ids": [tid1, tid2]})
    assert res.status_code == 200, res.text
    state = res.json()
    assert len(state["tracks"]) == 1
    survivor = t0(state)
    assert survivor["offset"] == 0.0
    starts = sorted(c["start"] for c in survivor["clips"])
    # Global start bevarad: (5 + 0) - 0 = 5 för klippet från spår 2
    assert starts[0] == pytest.approx(0.0) and starts[1] == pytest.approx(5.0)
    assert survivor["duration"] == pytest.approx(7.0, abs=0.3)
    res = client_.post(f"/api/projects/{pid}/undo")
    assert res.status_code == 200, res.text
    state = res.json()
    assert len(state["tracks"]) == 2
    assert state["tracks"][1]["offset"] == 5.0
    assert t0(state)["clips"][0]["start"] == pytest.approx(0.0)
    res = client_.post(f"/api/projects/{pid}/redo")
    assert res.status_code == 200, res.text
    assert len(res.json()["tracks"]) == 1


def test_empty_project_boot_and_prompt_on_empty_track(tmp_path, library):
    # Vid start med tomt spår: AI-chatten ska kunna användas direkt — även place
    # på ett spår utan något ljud tidigare.
    res = client.post("/api/projects")
    assert res.status_code == 200, res.text
    state = res.json()
    pid = state["project_id"]
    tid = state["tracks"][0]["id"]
    assert state["name"] == "Nytt projekt"
    assert len(state["tracks"]) == 1 and state["tracks"][0]["clips"] == []
    assert t0(state)["can_undo"] is False and t0(state)["can_redo"] is False
    # Brainstorming på tomt spår fungerar (ren samtalshistorik)
    _StubClient.content = "Lägg till en ljudfil först, eller placea från biblioteket."
    res = client.post(brainstorm_url(pid), json={"prompt": "Hej!"})
    assert res.status_code == 200, res.text
    # AI:place på tomt spår lägger biblioteksljudet
    a = _import_lib(client, tmp_path, "trumma", 2.0)
    _StubClient.content = json.dumps({
        "summary": "Placerade trumman",
        "operations": [{"action": "place", "lib_id": a["id"], "track_id": tid, "start_sec": 0.0}],
    })
    res = client.post(prompt_url(pid), json={"prompt": "Lägg en trumma", "track_id": tid})
    assert res.status_code == 200, res.text
    t = t0(res.json())
    assert len(t["clips"]) == 1
    assert res.json()["history"][-1]["summary"] == "Placerade trumman"


def test_merge_validation(project, tmp_path):
    client_, pid, tid1 = project
    res = client_.post(f"/api/projects/{pid}/tracks/merge", json={"track_ids": [tid1]})
    assert res.status_code == 422  # pydantic: minst två id:n
    res = client_.post(f"/api/projects/{pid}/tracks/merge",
                       json={"track_ids": [tid1, "tr_deadbeef"]})
    assert res.status_code == 404
    res = client_.post(f"/api/projects/{pid}/tracks/merge",
                       json={"track_ids": [tid1, tid1]})
    assert res.status_code == 400  # bara ett distinkt spår


def test_merge_clips_endpoint(project, tmp_path):
    # Manuellt överlapp: två klipp mergas till ett via merge-clips (ljudet mixas);
    # ångra återställer de två ursprungliga klippen.
    client_, pid, tid = project  # klipp 1: 3 s vid 0
    import_to(client_, pid, tid, tmp_path, 3.0, start_sec=1.5)  # klipp 2: 1.5–4.5 s
    clips = t0(client_.get(f"/api/projects/{pid}").json())["clips"]
    ids = [c["id"] for c in clips]
    res = client_.post(track_url(pid, tid, "merge-clips"), json={"clip_ids": ids})
    assert res.status_code == 200, res.text
    t = t0(res.json())
    assert len(t["clips"]) == 1
    merged = t["clips"][0]
    assert merged["start"] == 0.0
    assert abs(merged["duration"] - 4.5) < 0.15  # den renderade blandningen 0–4.5 s
    assert "+" in merged["name"]  # namn från båda källorna
    # Validering: för få klipp / okänt id
    res = client_.post(track_url(pid, tid, "merge-clips"), json={"clip_ids": [merged["id"]]})
    assert res.status_code == 400
    res = client_.post(track_url(pid, tid, "merge-clips"),
                       json={"clip_ids": [merged["id"], "cl_deadbeef"]})
    assert res.status_code == 404
    # Ångrasteg "Mergade klipp" återställer båda klippen
    res = client_.post(f"/api/projects/{pid}/undo")
    assert res.status_code == 200, res.text
    assert len(t0(res.json())["clips"]) == 2


def test_ai_place_over_existing_clip_merges_silently(project, tmp_path, library):
    # AI:place ovanpå ett befintligt klipp mergas tyst — inget bekräftelsesteg finns
    # för AI-handlingar, resultatet blir ett enda klipp.
    client_, pid, tid = project  # 3s-klipp vid 0
    a = _import_lib(client_, tmp_path, "trumma", 2.0)
    _StubClient.content = json.dumps({
        "summary": "Placerade trumman ovanpå",
        "operations": [{"action": "place", "lib_id": a["id"], "track_id": tid, "start_sec": 1.0}],
    })
    res = client_.post(prompt_url(pid), json={"prompt": "Lägg trumman ovanpå", "track_id": tid})
    assert res.status_code == 200, res.text
    t = t0(res.json())
    assert len(t["clips"]) == 1
    assert "+" in t["clips"][0]["name"]
    assert t["clips"][0]["start"] == 0.0


# ── Ångra/gör om på projektnivå ───────────────────────────────────────────────


def test_undo_redo_across_track_import(project, tmp_path):
    client_, pid, tid = project
    assert client_.post(f"/api/projects/{pid}/undo").status_code == 400
    res = client_.post(f"/api/projects/{pid}/tracks")
    tid2 = res.json()["tracks"][-1]["id"]
    state = import_to(client_, pid, tid2, tmp_path, 2.0)
    assert t0(state)["can_undo"] is True
    res = client_.post(f"/api/projects/{pid}/undo")
    assert res.status_code == 200, res.text
    state = res.json()
    assert len(state["tracks"]) == 2
    assert state["tracks"][1]["clips"] == []
    assert t0(state)["can_undo"] is False
    assert client_.post(f"/api/projects/{pid}/undo").status_code == 400
    res = client_.post(f"/api/projects/{pid}/redo")
    assert res.status_code == 200, res.text
    assert len(res.json()["tracks"][1]["clips"]) == 1


def test_new_step_after_partial_undo_truncates_redo_branch(project):
    # Ett nytt steg efter ångra ersätter redo-grenen: historiken klipps till
    # undo_index+1 (de gamla, ångrade posterna försvinner) och det nya steget
    # blir aktuell — ångra kan inte längre hoppa in i den övergivna grenen.
    client_, pid, tid = project
    cid = t0(client_.get(f"/api/projects/{pid}").json())["clips"][0]["id"]
    # Steg 1: split → 2 klipp. Steg 2: flytta det andra klippet.
    res = client_.post(f"/api/projects/{pid}/tracks/{tid}/clips/{cid}/split",
                       json={"at_sec": 1.5})
    assert res.status_code == 200, res.text
    cid2 = t0(res.json())["clips"][1]["id"]
    clip2_url = f"/api/projects/{pid}/tracks/{tid}/clips/{cid2}"
    res = client_.patch(clip2_url, json={"start_sec": 2.0})
    assert res.status_code == 200, res.text
    assert res.json()["undo_index"] == 1
    assert len(res.json()["history"]) == 2
    # Ångra ett steg → undo_index 0, redo finns kvar i historiken
    res = client_.post(f"/api/projects/{pid}/undo")
    assert res.status_code == 200, res.text
    state = res.json()
    assert state["undo_index"] == 0
    assert t0(state)["can_redo"] is True
    assert len(state["history"]) == 2
    clips_after_undo = t0(state)["clips"]
    # New step after undo → redo branch is truncated:
    # history length = old undo_index + 2 (truncated to undo_index+1, then appended)
    res = client_.patch(clip2_url, json={"start_sec": 2.5})
    assert res.status_code == 200, res.text
    state = res.json()
    assert state["undo_index"] == 1
    assert len(state["history"]) == 2
    assert t0(state)["can_redo"] is False
    assert t0(state)["clips"][1]["start"] == pytest.approx(2.5)
    # The abandoned branch is unreachable: redo returns 400
    assert client_.post(f"/api/projects/{pid}/redo").status_code == 400
    # Undo the new step → state from before the new step is restored
    res = client_.post(f"/api/projects/{pid}/undo")
    assert res.status_code == 200, res.text
    state = res.json()
    assert state["undo_index"] == 0
    assert [c["start"] for c in t0(state)["clips"]] == [c["start"] for c in clips_after_undo]


def test_new_step_after_full_undo_resets_snapshots(project):
    # Undo hela vägen till undo_index = -1 och gör sedan ett nytt steg: hela
    # den gamla historiken kasseras och undo_steps.json innehåller endast index 0.
    client_, pid, tid = project
    cid = t0(client_.get(f"/api/projects/{pid}").json())["clips"][0]["id"]
    clip_url = f"/api/projects/{pid}/tracks/{tid}/clips/{cid}"
    initial_clip = t0(client_.get(f"/api/projects/{pid}").json())["clips"][0]
    # Steg 1 + 2
    res = client_.patch(clip_url, json={"start_sec": 1.0})
    assert res.status_code == 200, res.text
    res = client_.patch(clip_url, json={"start_sec": 2.0})
    assert res.status_code == 200, res.text
    assert res.json()["undo_index"] == 1
    assert len(res.json()["history"]) == 2
    # Undo back to undo_index = -1 (history is intact after undo)
    assert client_.post(f"/api/projects/{pid}/undo").status_code == 200
    res = client_.post(f"/api/projects/{pid}/undo")
    assert res.status_code == 200, res.text
    state = res.json()
    assert state["undo_index"] == -1
    assert len(state["history"]) == 2
    assert t0(state)["can_undo"] is False
    assert t0(state)["can_redo"] is True
    assert t0(state)["clips"][0]["start"] == pytest.approx(0.0)
    # New step → history rebuilt from scratch
    res = client_.patch(clip_url, json={"start_sec": 0.5})
    assert res.status_code == 200, res.text
    state = res.json()
    assert len(state["history"]) == 1
    assert state["undo_index"] == 0
    assert t0(state)["can_redo"] is False
    assert t0(state)["clips"][0]["start"] == pytest.approx(0.5)
    # Orphaned snapshots are removed: only index 0 remains
    steps = json.loads((main.WORKSPACE / pid / "undo_steps.json").read_text(encoding="utf-8"))
    assert set(steps) == {"pre:0", "post:0"}
    # Undo the step → initial state restored
    res = client_.post(f"/api/projects/{pid}/undo")
    assert res.status_code == 200, res.text
    clip = t0(res.json())["clips"][0]
    assert clip["start"] == pytest.approx(0.0)
    assert clip["duration"] == pytest.approx(initial_clip["duration"], abs=0.01)


# ── AI-prompt ─────────────────────────────────────────────────────────────────


def test_prompt_place_via_ai_sees_library_and_clips(project, tmp_path, library):
    client_, pid, tid = project
    a = _import_lib(client_, tmp_path, "trumma", 2.0)
    cid = t0(client_.get(f"/api/projects/{pid}").json())["clips"][0]["id"]
    # start_sec 5.0 = utanför det befintliga 3s-klippet (överlapp mergas tyst —
    # det testas i test_ai_place_over_existing_clip_merges_silently)
    _StubClient.content = json.dumps({
        "summary": "Placerade trumman",
        "operations": [{"action": "place", "lib_id": a["id"], "track_id": tid, "start_sec": 5.0}],
    })
    res = client_.post(prompt_url(pid), json={"prompt": "Lägg trumman först", "track_id": tid})
    assert res.status_code == 200, res.text
    state = res.json()
    assert len(t0(state)["clips"]) == 2
    system_content = _captured_prompt_calls[-1]["messages"][0]["content"]
    assert a["id"] in system_content and "trumma.wav" in system_content
    assert cid in system_content  # klippslistan måste synas för clip_id-mål


def test_op_track_id_targets_other_track(project, tmp_path):
    # Operationer kan peka på ett annat spår än det aktiva via track_id
    client_, pid, tid = project
    res = client_.post(f"/api/projects/{pid}/tracks")
    tid2 = res.json()["tracks"][-1]["id"]
    import_to(client_, pid, tid2, tmp_path, 2.0)
    url = prompt_url(pid)
    _StubClient.content = json.dumps({
        "summary": "Sänkte spår 2",
        "operations": [{"action": "volume", "track_id": tid2, "gain_db": -6.0}],
    })
    res = client_.post(url, json={"prompt": "Sänk spår 2", "track_id": tid})
    assert res.status_code == 200, res.text
    state = res.json()
    assert all(c["gain_db"] == pytest.approx(-6.0) for c in state["tracks"][1]["clips"])
    assert all(not c.get("gain_db") for c in state["tracks"][0]["clips"])
    # Varken operation eller aktivt spår anger mål => 422 (inget spår är valt)
    _StubClient.content = json.dumps({
        "summary": "x", "operations": [{"action": "volume", "gain_db": -3.0}],
    })
    res = client_.post(url, json={"prompt": "Sänk"})
    assert res.status_code == 422


def test_global_chat_context_across_tracks(project):
    # Chatten är projektgemensam: turner från andra spår ingår som minneskontext
    client_, pid, tid = project
    url = prompt_url(pid)
    _StubClient.content = json.dumps({"summary": "Svar A", "operations": []})
    res = client_.post(url, json={"prompt": "Fråga A", "track_id": tid})
    assert res.status_code == 200, res.text
    tid2 = client_.post(f"/api/projects/{pid}/tracks").json()["tracks"][-1]["id"]
    _StubClient.content = json.dumps({"summary": "Svar B", "operations": []})
    res = client_.post(url, json={"prompt": "Fråga B", "track_id": tid2})
    assert res.status_code == 200, res.text
    _StubClient.content = json.dumps({"summary": "Svar C", "operations": []})
    res = client_.post(url, json={"prompt": "Fråga C", "track_id": tid})
    assert res.status_code == 200, res.text
    msgs = _captured_prompt_calls[-1]["messages"]
    assert {"role": "user", "content": "Fråga A"} in msgs
    assert {"role": "assistant", "content": "Svar A"} in msgs
    assert {"role": "user", "content": "Fråga B"} in msgs
    assert {"role": "assistant", "content": "Svar B"} in msgs
    assert [h["prompt"] for h in res.json()["history"]] == ["Fråga A", "Fråga B", "Fråga C"]


def test_prompt_empty_library_message(project):
    client_, pid, tid = project
    _StubClient.content = json.dumps({"summary": "x", "operations": []})
    res = client_.post(prompt_url(pid), json={"prompt": "test", "track_id": tid})
    assert res.status_code == 200, res.text
    system_content = _captured_prompt_calls[-1]["messages"][0]["content"]
    assert "Biblioteket är tomt" in system_content


def test_prompt_conversation_memory_and_persisted_prompt(project):
    # Chat: prompten lagras i historiken och följer med som konversationsminne
    client_, pid, tid = project
    url = prompt_url(pid)
    _StubClient.content = json.dumps({"summary": "Sänkte volymen", "operations": []})
    res = client_.post(url, json={"prompt": "Första frågan", "track_id": tid})
    assert res.status_code == 200, res.text
    assert [m["role"] for m in _captured_prompt_calls[-1]["messages"]] == ["system", "user"]
    last = res.json()["history"][-1]
    assert last["summary"] == "Sänkte volymen"
    assert last["prompt"] == "Första frågan"
    assert last["ts"] > 0
    # Andra prompten: förra turnen (user+assistant) finns som minneskontext
    _StubClient.content = json.dumps({"summary": "Rensade", "operations": []})
    res = client_.post(url, json={"prompt": "Andra frågan", "track_id": tid})
    assert res.status_code == 200, res.text
    msgs = _captured_prompt_calls[-1]["messages"]
    assert msgs[1] == {"role": "user", "content": "Första frågan"}
    assert msgs[2] == {"role": "assistant", "content": "Sänkte volymen"}
    assert msgs[3] == {"role": "user", "content": "Andra frågan"}
    # Chat-loggen överlever återhämtning från disk (history.json)
    projects.pop(pid, None)
    state = client_.get(f"/api/projects/{pid}").json()
    assert state["history"][-1]["prompt"] == "Andra frågan"


def test_prompt_volume_partial_range_splits_clip(project):
    # Volym med region som bara täcker del av klippet: klippet delas vid
    # regionens kanter och gain gäller endast mittbiten.
    client_, pid, tid = project
    _StubClient.content = json.dumps({
        "summary": "Sänkte 1–2 s",
        "operations": [{"action": "volume", "start_sec": 1.0, "end_sec": 2.0, "gain_db": -6.0}],
    })
    res = client_.post(prompt_url(pid), json={"prompt": "Sänk 1–2 s med 6 dB", "track_id": tid})
    assert res.status_code == 200, res.text
    clips = sorted(t0(res.json())["clips"], key=lambda c: c["start"])
    assert [round(c["start"], 2) for c in clips] == [0.0, 1.0, 2.0]
    assert all(abs(c["duration"] - 1.0) < 1e-6 for c in clips)
    assert abs(clips[1]["gain_db"] - (-6.0)) < 1e-6  # mittbiten har gain
    assert not (clips[0].get("gain_db") or 0) and not (clips[2].get("gain_db") or 0)


def test_prompt_volume_whole_clip_is_additive(project):
    # Region som täcker hela klippet: gain additivt på klippet, ingen delning.
    client_, pid, tid = project
    _StubClient.content = json.dumps({
        "summary": "Sänkte hela",
        "operations": [
            {"action": "volume", "start_sec": 0.0, "end_sec": 9.0, "gain_db": -3.0},
        ],
    })
    res = client_.post(prompt_url(pid), json={"prompt": "Sänk hela spåret 3 dB", "track_id": tid})
    assert res.status_code == 200, res.text
    clips = t0(res.json())["clips"]
    assert len(clips) == 1
    assert abs(clips[0]["gain_db"] - (-3.0)) < 1e-6


def test_brainstorm_logs_chat_without_touching_project(project):
    # Brainstorming-läget: ren samtalshistorik — inget history-steg, ingen ångra
    client_, pid, tid = project
    url = brainstorm_url(pid)
    _StubClient.content = "Förslag: trimma bort tystnaden i början."
    res = client_.post(url, json={"prompt": "Vad kan jag göra?"})
    assert res.status_code == 200, res.text
    state = res.json()
    assert len(state["chat"]) == 1
    entry = state["chat"][0]
    assert "track_id" not in entry  # chatten är projektgemensam — inget spår finns med
    assert entry["prompt"] == "Vad kan jag göra?"
    assert entry["reply"] == "Förslag: trimma bort tystnaden i början."
    assert entry["ts"] > 0
    assert state["history"] == []
    assert t0(state)["can_undo"] is False
    # Konversationsminne + projektkontext i systemprompten
    _StubClient.content = "Du kan också jämna nivåerna mellan spåren."
    res = client_.post(url, json={"prompt": "Mer förslag?"})
    msgs = _captured_prompt_calls[-1]["messages"]
    assert msgs[1] == {"role": "user", "content": "Vad kan jag göra?"}
    assert msgs[2] == {"role": "assistant", "content": "Förslag: trimma bort tystnaden i början."}
    assert msgs[3] == {"role": "user", "content": "Mer förslag?"}
    assert tid in _captured_prompt_calls[-1]["messages"][0]["content"]
    # Loggen persistas och överlever återhämtning från disk
    projects.pop(pid, None)
    state = client_.get(f"/api/projects/{pid}").json()
    assert len(state["chat"]) == 2


def test_unified_conversation_context_across_modes(project):
    # En gemensam chatt: båda endpoints minns turner oavsett vilket läge de skedde i
    client_, pid, tid = project
    purl = prompt_url(pid)
    burl = brainstorm_url(pid)
    # 1) Brainstorm-turn först
    _StubClient.content = "Förslag: Sänk volymen 2 dB."
    res = client_.post(burl, json={"prompt": "Hur låter det?"})
    assert res.status_code == 200, res.text
    # 2) Redigera-turn: ser brainstorm-turnen som minneskontext
    _StubClient.content = json.dumps({"summary": "Sänkte volymen", "operations": []})
    res = client_.post(purl, json={"prompt": "Sänk volymen 2 dB", "track_id": tid})
    assert res.status_code == 200, res.text
    msgs = _captured_prompt_calls[-1]["messages"]
    assert msgs[1] == {"role": "user", "content": "Hur låter det?"}
    assert msgs[2] == {"role": "assistant", "content": "Förslag: Sänk volymen 2 dB."}
    assert msgs[3] == {"role": "user", "content": "Sänk volymen 2 dB"}
    # 3) Nästa brainstorm ser edit-turnen (prompt + summary) som minneskontext
    _StubClient.content = "Tack, nu är nivån bättre."
    res = client_.post(burl, json={"prompt": "Hur blev det?"})
    assert res.status_code == 200, res.text
    msgs = _captured_prompt_calls[-1]["messages"]
    assert {"role": "user", "content": "Sänk volymen 2 dB"} in msgs
    assert {"role": "assistant", "content": "Sänkte volymen"} in msgs
    assert msgs[-1] == {"role": "user", "content": "Hur blev det?"}


def test_brainstorm_ideas_become_buttons(project):
    # Idé-blocket i svaret blir knappar (label+prompt); resten av svaret behålls
    client_, pid, tid = project
    url = brainstorm_url(pid)
    _StubClient.content = (
        "Här är några förslag:\n"
        "- Trimma tystnad i början\n"
        "```json\n"
        '{"ideas": [{"label": "Ta bort tystnad", "prompt": "Ta bort tystnaden i början"},'
        ' {"label": "Fade in", "prompt": "Lägg fade in 1 s i början"}]}\n'
        "```\n"
        "Säg till vilken du vill köra!"
    )
    res = client_.post(url, json={"prompt": "Vad kan jag göra?"})
    assert res.status_code == 200, res.text
    entry = res.json()["chat"][-1]
    assert "```" not in entry["reply"]
    assert "Säg till vilken du vill köra!" in entry["reply"]
    assert entry["ideas"] == [
        {"label": "Ta bort tystnad", "prompt": "Ta bort tystnaden i början"},
        {"label": "Fade in", "prompt": "Lägg fade in 1 s i början"},
    ]
    # Trasigt idé-block => text behålls (inkl. blocket), inga knappar, ingen krasch
    _StubClient.content = "Svar:\n```json\n{oops}\n```\nSlut."
    res = client_.post(url, json={"prompt": "Igen"})
    entry = res.json()["chat"][-1]
    assert "ideas" not in entry
    assert "{oops}" in entry["reply"]


def test_split_ideas_accepts_unfenced_json():
    # Små modeller utelämnar ibland fence — idé-JSONen ska ändå bli knappar
    # och inte läcka in i bubblan som rå text
    raw = 'Här är några förslag.\n(`{"ideas": [{"label": "Ta bort tystnad", "prompt": "Ta bort tystnaden"}]}`)'
    reply, ideas = main._split_ideas(raw)
    assert ideas == [{"label": "Ta bort tystnad", "prompt": "Ta bort tystnaden"}]
    assert "ideas" not in reply  # rå JSON läcker inte in i bubblan


def test_split_ideas_without_block_keeps_text():
    reply, ideas = main._split_ideas("Bara prose, inga idé-nycklar.")
    assert ideas == []
    assert reply == "Bara prose, inga idé-nycklar."


# ── Bibliotek ─────────────────────────────────────────────────────────────────


def test_library_import_list_and_delete(project, tmp_path, library):
    client_, pid, tid = project
    a = _import_lib(client_, tmp_path, "trumma", 2.0)
    b = _import_lib(client_, tmp_path, "bas", 4.0)
    entries = client_.get("/api/library").json()
    assert [e["id"] for e in entries] == [a["id"], b["id"]]  # äldst först
    assert entries[0]["name"] == "trumma.wav"
    assert entries[0]["duration"] == pytest.approx(2.0, abs=0.15)
    res = client_.delete(f"/api/library/{a['id']}")
    assert res.status_code == 200, res.text
    assert [e["id"] for e in res.json()] == [b["id"]]
    assert not (library / a["filename"]).exists()
    assert client_.delete(f"/api/library/{a['id']}").status_code == 404


def test_library_folder_import_and_ai_folder_context(project, tmp_path, library):
    # Mappuppladdning: webkitRelativePath per fil bevarar mappstrukturen i biblioteket
    client_, pid, tid = project
    rel_paths = ["Trummor/kick.wav", "Trummor/snare.wav", "Bas/bas.wav"]
    wavs = [make_wav(tmp_path / f"src{i}.wav", 1.0 + i) for i in range(3)]
    files_payload = [
        ("files", (Path(n).name, w.open("rb"), "audio/wav"))
        for n, w in zip(rel_paths, wavs)
    ]
    res = client_.post("/api/library/import", files=files_payload,
                       data={"paths": rel_paths})
    assert res.status_code == 200, res.text
    entries = res.json()
    assert [e["folder"] for e in entries] == ["Trummor", "Trummor", "Bas"]
    assert all(e["filename"].startswith(e["folder"] + "/") for e in entries)
    for e in entries:
        assert (library / e["filename"]).exists(), e["filename"]
    # Radering fungerar även för filer i undermapp
    kick = entries[0]
    res = client_.delete(f"/api/library/{kick['id']}")
    assert res.status_code == 200, res.text
    assert not (library / kick["filename"]).exists()
    # AI:n ser mapparna i systemprompten och kan använda dem vid place
    snare = entries[1]
    _StubClient.content = json.dumps({
        "summary": "Placerade trumman från Trummor-mappen",
        "operations": [{"action": "place", "lib_id": snare["id"], "track_id": tid,
                        "start_sec": 5.0}],
    })
    res = client_.post(prompt_url(pid),
                       json={"prompt": "Använd trumman från mappen Trummor", "track_id": tid})
    assert res.status_code == 200, res.text
    system_content = _captured_prompt_calls[-1]["messages"][0]["content"]
    assert "i mapp 'Trummor'" in system_content
    assert "specifik mapp" in system_content
    clip = t0(res.json())["clips"][-1]
    assert clip["source_path"].startswith("library/Trummor/")
    # Vanligt filval (ingen mapp): paths utan separator ger tom folder
    with wavs[0].open("rb") as fh:
        res = client_.post("/api/library/import",
                           files=[("files", ("sol.wav", fh, "audio/wav"))],
                           data={"paths": ["sol.wav"]})
    assert res.status_code == 200, res.text
    assert res.json()[-1]["folder"] == ""


def test_library_clip_endpoint(project, tmp_path, library):
    # Manuell import från biblioteket till ett spår: klippet refererar till
    # biblioteksfilen (ingen kopia) och lägger sig vid start_sec — som AI:ns place.
    client_, pid, tid = project
    a = _import_lib(client_, tmp_path, "trumma", 2.5)
    res = client_.post(track_url(pid, tid, "library-clip"),
                       json={"lib_id": a["id"], "start_sec": 1.0})
    assert res.status_code == 200, res.text
    state = res.json()
    clips = t0(state)["clips"]
    assert len(clips) == 2
    added = clips[-1]
    assert added["name"] == "trumma.wav"
    assert added["source_path"] == f"library/{a['filename']}"
    assert added["start"] == pytest.approx(1.0)
    assert added["duration"] == pytest.approx(a["duration"], abs=0.2)
    assert state["history"][-1]["summary"] == "Lade till klipp 'trumma.wav' vid 1.0 s"
    # Biblioteksfilen rörts inte — klippet pekar bara på den
    assert (library / a["filename"]).exists()
    # Okänt lib_id => 404; ångra tar bort klippet
    res = client_.post(track_url(pid, tid, "library-clip"), json={"lib_id": "lib_nope"})
    assert res.status_code == 404
    res = client_.post(f"/api/projects/{pid}/undo")
    assert res.status_code == 200, res.text
    assert len(t0(res.json())["clips"]) == 1


def test_library_import_size_limit(project, tmp_path, library, monkeypatch):
    client_, pid, tid = project
    monkeypatch.setattr(main, "LIBRARY_MAX_FILE_BYTES", 100)
    src = make_wav(tmp_path / "big.wav", 1.0)
    with src.open("rb") as fh:
        res = client_.post("/api/library/import",
                           files={"files": ("big.wav", fh, "audio/wav")})
    assert res.status_code == 400
    assert "större" in res.json()["detail"]


# ── AI-genererat ljud via ljudgeneratorn (audio_server — httpx stubbad) ────────


def test_prompt_generate_creates_clip_and_undo_works(project, tmp_path, monkeypatch):
    client_, pid, tid = project
    # Sätt URL:en explicit så testet inte råkar bero på backend/.env
    monkeypatch.setenv("AUDIO_GEN_URL", "http://gen.test/generate")
    wav = make_wav(tmp_path / "gen_src.wav", 2.5).read_bytes()
    monkeypatch.setattr(audio_gen.httpx, "post",
                        lambda url, **kw: audio_gen.httpx.Response(200, content=wav))
    _StubClient.content = json.dumps({
        "summary": "Genererade regn",
        "operations": [{"action": "generate", "gen_prompt": "lo-fi rain loop",
                        "duration_sec": 2.5, "track_id": tid, "start_sec": 4.0}],
    })
    res = client_.post(prompt_url(pid), json={"prompt": "generera regn", "track_id": tid})
    assert res.status_code == 200, res.text
    gen = [c for c in t0(res.json())["clips"] if c["source_path"].startswith(f"{pid}/gen_")]
    assert len(gen) == 1
    assert gen[0]["start"] == 4.0
    assert gen[0]["duration"] == pytest.approx(2.5, abs=0.15)
    assert gen[0]["name"] == "lo-fi rain loop"
    # Ångra tar bort det genererade klippet
    res = client_.post(f"/api/projects/{pid}/undo")
    assert res.status_code == 200, res.text
    assert not any(c["source_path"].startswith(f"{pid}/gen_") for c in t0(res.json())["clips"])


def test_prompt_generate_server_unreachable_gives_502_and_rolls_back(project, tmp_path, monkeypatch):
    client_, pid, tid = project
    monkeypatch.setenv("AUDIO_GEN_URL", "http://gen.test/generate")

    def boom(url, **kw):
        raise audio_gen.httpx.ConnectError("Tailscale-noden svarar inte")

    monkeypatch.setattr(audio_gen.httpx, "post", boom)
    _StubClient.content = json.dumps({
        "summary": "Genererade bas",
        "operations": [{"action": "generate", "gen_prompt": "deep bass loop", "track_id": tid}],
    })
    res = client_.post(prompt_url(pid), json={"prompt": "generera bas", "track_id": tid})
    assert res.status_code == 502
    assert "ljudgeneratorn" in res.json()["detail"].lower()
    # Planen rullades tillbaka — projektet är orört och inget ångra-steg finns
    state = client_.get(f"/api/projects/{pid}").json()
    assert len(t0(state)["clips"]) == 1
    assert t0(state)["can_undo"] is False


def test_prompt_generate_without_gen_prompt_gives_422(project, tmp_path):
    client_, pid, tid = project
    _StubClient.content = json.dumps({
        "summary": "x",
        "operations": [{"action": "generate", "track_id": tid}],
    })
    res = client_.post(prompt_url(pid), json={"prompt": "generera", "track_id": tid})
    assert res.status_code == 422
    assert "gen_prompt" in res.json()["detail"]


# ── Bibliotekskonvertering i bakgrunden ──────────────────────────────────────


def test_library_convert_async_preserves_original_and_zip(tmp_path, library, monkeypatch):
    entry = _import_lib_at_path(client, tmp_path, "kick", "Trummor/kick.wav")
    original = library / entry["filename"]
    original_bytes = original.read_bytes()
    real_export = library_jobs.export_audio
    started = threading.Event()
    release = threading.Event()

    def blocked_export(input_wav, output_file, fmt):
        started.set()
        if not release.wait(10):
            raise RuntimeError("testet släppte inte FFmpeg")
        real_export(input_wav, output_file, fmt)

    monkeypatch.setattr(library_jobs, "export_audio", blocked_export)
    res = client.post("/api/library/convert", json={"format": "mp3"})
    assert res.status_code == 202, res.text
    job = res.json()
    assert set(job) == {
        "id", "status", "total", "completed", "failed", "error",
        "created_at", "finished_at", "download_url", "format", "kind", "operations", "files",
    }
    assert job["status"] in ("pending", "running")
    assert job["total"] == 1 and job["completed"] == 0 and job["failed"] == 0
    assert job["download_url"] is None
    assert job["format"] == "mp3"
    assert job["kind"] == "convert"
    assert job["operations"] == []
    assert len(job["files"]) == 1
    assert job["files"][0]["source"] == entry["filename"]
    assert job["files"][0]["output"] == Path(entry["filename"]).with_suffix(".mp3").as_posix()
    assert job["files"][0]["status"] in ("pending", "running")
    try:
        assert started.wait(10), "FFmpeg startade inte i bakgrunden"
        # ZIP är inte tillgänglig medan konverteringen fortfarande körs.
        assert client.get(f"/api/library/jobs/{job['id']}/zip").status_code == 409
    finally:
        release.set()

    final = _wait_for_library_job(client, job["id"])
    assert final["status"] == "completed"
    assert final["completed"] == 1 and final["failed"] == 0
    assert final["error"] is None and final["finished_at"] is not None
    assert final["download_url"] == f"/api/library/jobs/{job['id']}/zip"
    assert original.read_bytes() == original_bytes

    relative_output = Path(entry["filename"]).with_suffix(".mp3")
    assert final["files"] == [{
        "source": entry["filename"],
        "output": relative_output.as_posix(),
        "status": "completed",
        "error": None,
    }]
    output = library_jobs.EXPORTS_DIR / job["id"] / relative_output
    assert output.is_file() and output.stat().st_size > 0
    zip_res = client.get(final["download_url"])
    assert zip_res.status_code == 200, zip_res.text
    with zipfile.ZipFile(io.BytesIO(zip_res.content)) as zf:
        assert zf.namelist() == [relative_output.as_posix()]
        assert zf.read(relative_output.as_posix()) == output.read_bytes()
    assert job["id"] in {j["id"] for j in client.get("/api/library/jobs").json()}
    assert client.get("/api/library/jobs/not-a-job").status_code == 404


def test_library_convert_validation(tmp_path, library):
    # Tomt bibliotek och explicit tomt urval är inte samma sak som hela biblioteket.
    res = client.post("/api/library/convert", json={"format": "mp3"})
    assert res.status_code == 422
    entry = _import_lib(client, tmp_path, "kick", 1.0)
    storage.add_library_entry("lib_bad", "bad.wav", 1.0, "../outside.wav")
    cases = [
        ({"format": "mp3", "lib_ids": [entry["id"]], "folder": "Trummor"}, 422),
        ({"format": "mp3", "lib_ids": ["lib_missing"]}, 404),
        ({"format": "mp3", "lib_ids": []}, 422),
        ({"format": "mp3", "folder": "missing"}, 422),
        ({"format": "mp3", "folder": "../outside"}, 422),
        ({"format": "mp3", "folder": "/tmp"}, 422),
        ({"format": "aac"}, 422),
        ({"format": "mp3", "lib_ids": ["lib_bad"]}, 422),
    ]
    for payload, expected in cases:
        res = client.post("/api/library/convert", json=payload)
        assert res.status_code == expected, (payload, res.text)
    assert client.get("/api/library/jobs").json() == []


def test_library_convert_folder_and_partial_failure(tmp_path, library, monkeypatch):
    good = _import_lib_at_path(client, tmp_path, "good", "Trummor/good.wav")
    bad = _import_lib_at_path(client, tmp_path, "bad", "Trummor/bad.wav")
    other = _import_lib_at_path(client, tmp_path, "other", "Bas/other.wav")
    real_export = library_jobs.export_audio
    bad_source = (library / bad["filename"]).resolve()

    def fail_bad(input_wav, output_file, fmt):
        if input_wav == bad_source:
            raise subprocess.CalledProcessError(1, ["ffmpeg"], stderr="synthetic failure")
        real_export(input_wav, output_file, fmt)

    monkeypatch.setattr(library_jobs, "export_audio", fail_bad)
    res = client.post("/api/library/convert", json={"format": "mp3", "folder": "Trummor"})
    assert res.status_code == 202, res.text
    job = res.json()
    assert job["total"] == 2  # Bas/other.wav ingår inte i mappvalet
    final = _wait_for_library_job(client, job["id"])
    assert final["status"] == "completed"
    assert final["completed"] == 1 and final["failed"] == 1
    assert final["error"]
    files_by_output = {file["output"]: file for file in final["files"]}
    good_output = Path(good["filename"]).with_suffix(".mp3").as_posix()
    bad_output = Path(bad["filename"]).with_suffix(".mp3").as_posix()
    assert files_by_output[good_output]["status"] == "completed"
    assert files_by_output[bad_output]["status"] == "failed"
    assert files_by_output[bad_output]["error"]
    zip_res = client.get(final["download_url"])
    assert zip_res.status_code == 200, zip_res.text
    with zipfile.ZipFile(io.BytesIO(zip_res.content)) as zf:
        assert zf.namelist() == [Path(good["filename"]).with_suffix(".mp3").as_posix()]
    assert not (
        library_jobs.EXPORTS_DIR / job["id"] / Path(other["filename"]).with_suffix(".mp3")
    ).exists()

    # När ingen fil kan konverteras blir jobbstatus failed och ZIP svarar 409.
    res = client.post(
        "/api/library/convert", json={"format": "mp3", "lib_ids": [bad["id"]]}
    )
    assert res.status_code == 202, res.text
    failed_job = res.json()
    final_failed = _wait_for_library_job(client, failed_job["id"])
    assert final_failed["status"] == "failed"
    assert final_failed["completed"] == 0 and final_failed["failed"] == 1
    assert final_failed["download_url"] is None
    assert client.get(f"/api/library/jobs/{failed_job['id']}/zip").status_code == 409
    assert [j["id"] for j in client.get("/api/library/jobs").json()] == [
        failed_job["id"], job["id"]
    ]


def _effect_output_name(filename: str, fmt: str = "wav") -> str:
    path = Path(filename)
    return path.with_name(f"{path.stem}_effect.{fmt}").as_posix()


def test_library_effects_validation_and_selection(tmp_path, library):
    entry = _import_lib_at_path(client, tmp_path, "kick", "Trummor/kick.wav")
    selection = {"lib_ids": [entry["id"]]}

    invalid_operations = [
        [],
        [{"action": "trim"}],
        [{"action": "cut"}],
        [{"action": "merge"}],
        [{"action": "place"}],
        [{"action": "move"}],
        [{"action": "generate"}],
        [{"action": "convert_library"}],
        [{"action": "channel", "channel_mode": "extract"}],
    ]
    for operations in invalid_operations:
        res = client.post(
            "/api/library/effects", json={**selection, "operations": operations}
        )
        assert res.status_code == 422, (operations, res.text)

    forbidden_values = {
        "clip_id": "clip_1",
        "track_id": "tr_1",
        "track_ids": ["tr_1"],
        "lib_id": entry["id"],
        "lib_ids": [entry["id"]],
        "folder": "Trummor",
        "target_format": "mp3",
        "gen_prompt": "not whole-file targeting",
        "start_sec": 0,
        "end_sec": 1,
    }
    for field, value in forbidden_values.items():
        operation = {"action": "volume", "gain_db": -3, field: value}
        res = client.post(
            "/api/library/effects", json={**selection, "operations": [operation]}
        )
        assert res.status_code == 422, (field, res.text)
    # Fältets närvaro ska avvisas även när värdet är null.
    res = client.post(
        "/api/library/effects",
        json={**selection, "operations": [{"action": "reverse", "start_sec": None}]},
    )
    assert res.status_code == 422

    invalid_selections = [
        ({"lib_ids": [entry["id"]], "folder": "Trummor"}, 422),
        ({"lib_ids": ["lib_missing"]}, 404),
        ({"lib_ids": []}, 422),
        ({"folder": "missing"}, 422),
        ({"folder": "../outside"}, 422),
    ]
    for selection_fields, expected in invalid_selections:
        res = client.post(
            "/api/library/effects",
            json={**selection_fields, "operations": [{"action": "reverse"}]},
        )
        assert res.status_code == expected, (selection_fields, res.text)
    res = client.post(
        "/api/library/effects",
        json={**selection, "operations": [{"action": "reverse"}], "format": "aac"},
    )
    assert res.status_code == 422
    assert client.get("/api/library/jobs").json() == []


def test_library_effects_sequential_preserves_original_and_zip(
    tmp_path, library, monkeypatch
):
    first = _import_lib_at_path(client, tmp_path, "kick", "Trummor/kick.wav")
    second = _import_lib_at_path(client, tmp_path, "snare", "Trummor/snare.wav")
    other = _import_lib_at_path(client, tmp_path, "other", "Bas/other.wav")
    selected = [first, second]
    originals = {
        entry["id"]: (library / entry["filename"]).read_bytes()
        for entry in [first, second, other]
    }
    operations = [
        {"action": "volume", "gain_db": -6},
        {"action": "fade", "fade_type": "out", "duration_sec": 0.2},
    ]
    real_apply = library_jobs.apply_edit_plan
    calls = []

    def recording_apply(plan, input_wav, output_wav):
        calls.append({
            "source": input_wav,
            "actions": [operation.action for operation in plan.operations],
            "operations": [
                operation.model_dump(exclude_unset=True, exclude_none=True)
                for operation in plan.operations
            ],
        })
        return real_apply(plan, input_wav, output_wav)

    monkeypatch.setattr(library_jobs, "apply_edit_plan", recording_apply)
    res = client.post(
        "/api/library/effects",
        json={"operations": operations, "folder": "Trummor"},
    )
    assert res.status_code == 202, res.text
    job = res.json()
    assert job["kind"] == "effect" and job["format"] == "wav"
    assert job["operations"] == operations and job["total"] == 2

    final = _wait_for_library_job(client, job["id"])
    assert final["status"] == "completed"
    assert final["completed"] == 2 and final["failed"] == 0
    assert final["operations"] == operations
    assert len(calls) == 2
    assert {call["source"] for call in calls} == {
        (library / entry["filename"]).resolve() for entry in selected
    }
    for call in calls:
        assert call["actions"] == ["volume", "fade"]
        assert call["operations"] == operations

    expected_outputs = {_effect_output_name(entry["filename"]) for entry in selected}
    assert {file["output"] for file in final["files"]} == expected_outputs
    for entry in [first, second, other]:
        assert (library / entry["filename"]).read_bytes() == originals[entry["id"]]
    for output_name in expected_outputs:
        output = library_jobs.EXPORTS_DIR / job["id"] / output_name
        assert output.is_file() and output.stat().st_size > 0
        assert get_audio_duration(output) > 0
    assert not (
        library_jobs.EXPORTS_DIR / job["id"] / _effect_output_name(other["filename"])
    ).exists()

    zip_res = client.get(final["download_url"])
    assert zip_res.status_code == 200, zip_res.text
    with zipfile.ZipFile(io.BytesIO(zip_res.content)) as zf:
        assert set(zf.namelist()) == expected_outputs
        for output_name in expected_outputs:
            assert zf.read(output_name) == (
                library_jobs.EXPORTS_DIR / job["id"] / output_name
            ).read_bytes()


def test_library_effects_configurable_parameters_chain(tmp_path, library):
    # Kedjan körs sekventiellt på hela filen; konfigurerade värden (inte bara
    # förval) ska passera valideringen och jobbet ska slutföras.
    entry = _import_lib_at_path(client, tmp_path, "kick", "Trummor/kick.wav")
    operations = [
        {"action": "normalize", "loudness_i": -23, "true_peak_db": -1.0, "loudness_range": 7},
        {"action": "voice_enhance", "highpass_freq": 100,
         "compressor_threshold_db": -20, "compressor_ratio": 4},
        {"action": "remove_silence", "silence_threshold_db": -30,
         "silence_start_duration": 0.1, "silence_stop_duration": 0.3},
        {"action": "echo", "echo_delay_ms": 300, "echo_in_gain": 0.6,
         "echo_out_gain": 0.5, "echo_decay": 0.4},
        {"action": "modulation", "modulation_type": "flanger",
         "modulation_rate": 1.2, "modulation_depth": 4},
        {"action": "denoise", "noise_reduction": 20, "noise_floor_db": -45},
        {"action": "deesser", "deesser_intensity": 0.8, "deesser_max": 0.7},
        {"action": "declick", "declick_window": 30},
    ]
    res = client.post(
        "/api/library/effects",
        json={"lib_ids": [entry["id"]], "operations": operations},
    )
    assert res.status_code == 202, res.text
    job = res.json()
    assert job["operations"] == operations
    final = _wait_for_library_job(client, job["id"])
    assert final["status"] == "completed"
    assert final["completed"] == 1 and final["failed"] == 0

    # Parametervärden utanför filtret tillåtna intervall avvisas.
    res = client.post(
        "/api/library/effects",
        json={"lib_ids": [entry["id"]],
              "operations": [{"action": "normalize", "loudness_i": -3}]},
    )
    assert res.status_code == 422


def test_library_effects_mp3_output(tmp_path, library):
    entry = _import_lib_at_path(client, tmp_path, "kick", "Trummor/kick.wav")
    original = (library / entry["filename"]).read_bytes()
    res = client.post(
        "/api/library/effects",
        json={
            "lib_ids": [entry["id"]],
            "operations": [{"action": "normalize"}],
            "format": "mp3",
        },
    )
    assert res.status_code == 202, res.text
    job = res.json()
    assert job["format"] == "mp3"
    final = _wait_for_library_job(client, job["id"])
    assert final["status"] == "completed"
    assert final["completed"] == 1 and final["failed"] == 0

    output_name = _effect_output_name(entry["filename"], "mp3")
    assert [file["output"] for file in final["files"]] == [output_name]
    output = library_jobs.EXPORTS_DIR / job["id"] / output_name
    assert _probe_codec(output) == "mp3"
    assert get_audio_duration(output) > 0
    assert (library / entry["filename"]).read_bytes() == original

    zip_res = client.get(final["download_url"])
    assert zip_res.status_code == 200, zip_res.text
    with zipfile.ZipFile(io.BytesIO(zip_res.content)) as zf:
        assert zf.namelist() == [output_name]
        assert zf.read(output_name) == output.read_bytes()


def test_library_effects_channel_extract_with_default_index(tmp_path, library):
    # UI:ts "Extrahera kanal" skickar channel_index: 0 som default direkt
    # vid lägesbyte (tidigare visades 0 men skickades inte → 422).
    entry = _import_lib_at_path(client, tmp_path, "kick", "Trummor/kick.wav")
    res = client.post(
        "/api/library/effects",
        json={
            "lib_ids": [entry["id"]],
            "operations": [{"action": "channel", "channel_mode": "extract", "channel_index": 0}],
        },
    )
    assert res.status_code == 202, res.text
    final = _wait_for_library_job(client, res.json()["id"])
    assert final["status"] == "completed"
    assert final["completed"] == 1 and final["failed"] == 0

    output = library_jobs.EXPORTS_DIR / final["id"] / _effect_output_name(entry["filename"])
    probe = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "a:0",
         "-show_entries", "stream=channels", "-of", "json", str(output)],
        capture_output=True, text=True, check=True,
    )
    assert json.loads(probe.stdout)["streams"][0]["channels"] == 1


def test_library_effects_original_format_per_file(tmp_path, library):
    mp3 = _import_lib_at_path(client, tmp_path, "kick", "Trummor/kick.MP3")
    flac = _import_lib_at_path(client, tmp_path, "snare", "Trummor/snare.FLAC")
    other = _import_lib_at_path(client, tmp_path, "other", "Bas/other.wav")

    res = client.post(
        "/api/library/effects",
        json={
            "lib_ids": [mp3["id"], flac["id"]],
            "operations": [{"action": "normalize"}],
            "format": "original",
        },
    )
    assert res.status_code == 202, res.text
    job = res.json()
    assert job["format"] == "original"

    final = _wait_for_library_job(client, job["id"])
    assert final["status"] == "completed"
    assert final["completed"] == 2 and final["failed"] == 0
    mp3_output = _effect_output_name(mp3["filename"], "mp3")
    flac_output = _effect_output_name(flac["filename"], "flac")
    assert {file["output"] for file in final["files"]} == {mp3_output, flac_output}
    assert _probe_codec(library_jobs.EXPORTS_DIR / job["id"] / mp3_output) == "mp3"
    assert _probe_codec(library_jobs.EXPORTS_DIR / job["id"] / flac_output) == "flac"
    assert not (
        library_jobs.EXPORTS_DIR / job["id"] / _effect_output_name(other["filename"])
    ).exists()

    zip_res = client.get(final["download_url"])
    assert zip_res.status_code == 200, zip_res.text
    with zipfile.ZipFile(io.BytesIO(zip_res.content)) as zf:
        assert set(zf.namelist()) == {mp3_output, flac_output}


def test_library_effects_original_format_rejects_unsupported(tmp_path, library):
    entry = _import_lib_at_path(client, tmp_path, "kick", "Trummor/kick.aiff")
    res = client.post(
        "/api/library/effects",
        json={
            "lib_ids": [entry["id"]],
            "operations": [{"action": "normalize"}],
            "format": "original",
        },
    )
    assert res.status_code == 422
    assert "Originalformatet" in res.json()["detail"]
    assert client.get("/api/library/jobs").json() == []


def test_library_effects_partial_failure(tmp_path, library, monkeypatch):
    good = _import_lib_at_path(client, tmp_path, "good", "Trummor/good.wav")
    bad = _import_lib_at_path(client, tmp_path, "bad", "Trummor/bad.wav")
    other = _import_lib_at_path(client, tmp_path, "other", "Bas/other.wav")
    real_apply = library_jobs.apply_edit_plan
    bad_source = (library / bad["filename"]).resolve()

    def fail_bad(plan, input_wav, output_wav):
        if input_wav == bad_source:
            raise RuntimeError("synthetic effect failure")
        return real_apply(plan, input_wav, output_wav)

    monkeypatch.setattr(library_jobs, "apply_edit_plan", fail_bad)
    res = client.post(
        "/api/library/effects",
        json={"operations": [{"action": "reverse"}], "folder": "Trummor"},
    )
    assert res.status_code == 202, res.text
    job = res.json()
    final = _wait_for_library_job(client, job["id"])
    assert final["status"] == "completed"
    assert final["completed"] == 1 and final["failed"] == 1
    assert final["error"] and "bearbet" in final["error"]

    files_by_output = {file["output"]: file for file in final["files"]}
    good_output = _effect_output_name(good["filename"])
    bad_output = _effect_output_name(bad["filename"])
    assert files_by_output[good_output]["status"] == "completed"
    assert files_by_output[bad_output]["status"] == "failed"
    assert files_by_output[bad_output]["error"]
    assert not (
        library_jobs.EXPORTS_DIR / job["id"] / bad_output
    ).exists()
    assert not (
        library_jobs.EXPORTS_DIR / job["id"] / _effect_output_name(other["filename"])
    ).exists()

    zip_res = client.get(final["download_url"])
    assert zip_res.status_code == 200, zip_res.text
    with zipfile.ZipFile(io.BytesIO(zip_res.content)) as zf:
        assert zf.namelist() == [good_output]


def test_ai_convert_library_starts_without_undo_and_rejects_mixed_plan(
    empty_project, tmp_path, library
):
    client_, pid, tid = empty_project
    entry = _import_lib(client_, tmp_path, "kick", 1.0)
    _StubClient.content = json.dumps({
        "summary": "Konverterade biblioteket",
        "operations": [{
            "action": "convert_library", "target_format": "mp3", "lib_ids": [entry["id"]]
        }],
    })
    res = client_.post(
        prompt_url(pid), json={"prompt": "Konvertera biblioteket till MP3", "track_id": tid}
    )
    assert res.status_code == 200, res.text
    state = res.json()
    assert state["history"] == [] and state["undo_index"] == -1
    assert t0(state)["clips"] == [] and t0(state)["can_undo"] is False
    assert len(state["chat"]) == 1
    assert state["chat"][-1]["mode"] == "edit"
    reply = state["chat"][-1]["reply"]
    assert "Startade" in reply and "MP3" in reply
    job_id = library_jobs.list_jobs()[0]["id"]
    assert job_id in reply
    assert _wait_for_library_job(client_, job_id)["status"] == "completed"
    assert not main._undo_steps_path(pid).exists()
    system_content = _captured_prompt_calls[-1]["messages"][0]["content"]
    assert "convert_library" in system_content and "Startade konvertering" in system_content

    before = client_.get(f"/api/projects/{pid}").json()
    _StubClient.content = json.dumps({
        "summary": "Blandad plan",
        "operations": [
            {"action": "convert_library", "lib_ids": [entry["id"]]},
            {"action": "volume", "gain_db": -3},
        ],
    })
    res = client_.post(prompt_url(pid), json={"prompt": "Blanda konvertering och volym"})
    assert res.status_code == 422
    assert "enda operationen" in res.json()["detail"]
    after = client_.get(f"/api/projects/{pid}").json()
    assert after["tracks"] == before["tracks"]
    assert after["history"] == before["history"]
    assert len(client_.get("/api/library/jobs").json()) == 1


# ── Export ────────────────────────────────────────────────────────────────────


def test_export_mixes_audible_tracks(project, tmp_path):
    client_, pid, tid1 = project
    res = client_.post(f"/api/projects/{pid}/tracks")
    tid2 = res.json()["tracks"][-1]["id"]
    import_to(client_, pid, tid2, tmp_path, 2.0)
    client_.patch(f"/api/projects/{pid}/tracks/{tid1}", json={"muted": True})
    res = client_.get(f"/api/projects/{pid}/export?fmt=wav")
    assert res.status_code == 200, res.text
    assert len(res.content) > 0
    client_.patch(f"/api/projects/{pid}/tracks/{tid2}", json={"muted": True})
    res = client_.get(f"/api/projects/{pid}/export?fmt=wav")
    assert res.status_code == 400


def test_export_selections_zips_one_file_per_interval(project, tmp_path):
    client_, pid, tid1 = project  # 3s-klipp
    res = client_.post(
        track_url(pid, tid1, "export-selections"),
        json={"intervals": [{"start": 0.5, "end": 1.5}, {"start": 2.0, "end": 2.75}],
              "fmt": "wav"},
    )
    assert res.status_code == 200, res.text
    assert res.headers["content-type"] == "application/zip"
    with zipfile.ZipFile(io.BytesIO(res.content)) as zf:
        names = zf.namelist()
        assert names == ["klipp_1_0.50-1.50.wav", "klipp_2_2.00-2.75.wav"]
        for name, expected in zip(names, (1.0, 0.75)):
            dest = tmp_path / name
            dest.write_bytes(zf.read(name))
            assert main.get_audio_duration(dest) == pytest.approx(expected, abs=0.15)


def _probe_codec(path: Path) -> str:
    res = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "a:0",
         "-show_entries", "stream=codec_name", "-of", "json", str(path)],
        capture_output=True, text=True, check=True,
    )
    return json.loads(res.stdout)["streams"][0]["codec_name"]


@pytest.mark.parametrize(
    "fmt,ext,codec",
    [
        ("wav", "wav", "pcm_s16le"),
        ("mp3", "mp3", "mp3"),
        ("flac", "flac", "flac"),
        ("ogg", "ogg", "vorbis"),
        ("opus", "opus", "opus"),
        ("m4a", "m4a", "aac"),
    ],
)
def test_export_audio_formats(tmp_path, fmt, ext, codec):
    src = make_wav(tmp_path / "in.wav")
    out = tmp_path / f"out.{ext}"
    export_audio(src, out, fmt)  # type: ignore[arg-type]
    assert _probe_codec(out) == codec
    assert get_audio_duration(out) == pytest.approx(3.0, abs=0.15)


@pytest.mark.parametrize("fmt,ext,codec", [("opus", "opus", "opus"), ("m4a", "m4a", "aac")])
def test_mix_export_opus_and_m4a(tmp_path, fmt, ext, codec):
    src = make_wav(tmp_path / "in.wav")
    single = tmp_path / f"single.{ext}"
    mix_export([(src, 1.0, 0.0)], single, fmt)  # type: ignore[arg-type]
    assert _probe_codec(single) == codec
    # Tvåspårsgrenen (filter_complex) ska koda samma codec.
    mixed = tmp_path / f"mixed.{ext}"
    mix_export([(src, 1.0, 0.0), (src, 0.5, 1.0)], mixed, fmt)  # type: ignore[arg-type]
    assert _probe_codec(mixed) == codec
    assert get_audio_duration(mixed) == pytest.approx(4.0, abs=0.15)


def test_export_project_opus_and_m4a(project, tmp_path):
    client_, pid, _tid = project
    for fmt, ext, codec in [("opus", "opus", "opus"), ("m4a", "m4a", "aac")]:
        res = client_.get(f"/api/projects/{pid}/export?fmt={fmt}")
        assert res.status_code == 200, res.text
        dest = tmp_path / f"export.{ext}"
        dest.write_bytes(res.content)
        assert _probe_codec(dest) == codec


def test_export_selections_opus_format(project, tmp_path):
    client_, pid, tid1 = project
    res = client_.post(
        track_url(pid, tid1, "export-selections"),
        json={"intervals": [{"start": 0.5, "end": 1.5}], "fmt": "opus"},
    )
    assert res.status_code == 200, res.text
    with zipfile.ZipFile(io.BytesIO(res.content)) as zf:
        assert zf.namelist() == ["klipp_1_0.50-1.50.opus"]
        dest = tmp_path / "klipp_1_0.50-1.50.opus"
        dest.write_bytes(zf.read(zf.namelist()[0]))
    assert _probe_codec(dest) == "opus"


def test_export_selections_validation(project):
    client_, pid, tid1 = project
    res = client_.post(track_url(pid, tid1, "export-selections"), json={"intervals": []})
    assert res.status_code == 422  # pydantic: minst ett intervall
    res = client_.post(
        track_url(pid, tid1, "export-selections"),
        json={"intervals": [{"start": 2.0, "end": 1.0}]},
    )
    assert res.status_code == 400  # tomt intervall


# ── Projekt: kopia, radera, namn, återhämtning ────────────────────────────────


def test_duplicate_rewrites_sources_and_resets_undo(project, tmp_path):
    client_, pid, tid = project
    import_to(client_, pid, tid, tmp_path)
    res = client_.post(f"/api/projects/{pid}/duplicate", json={"name": "Kopia"})
    assert res.status_code == 200, res.text
    new_pid = res.json()["project_id"]
    try:
        assert res.json()["tracks"][0]["can_undo"] is False
        # Kildelen måste vara omskriven till det nya projektet — trim tvingar
        # en omläsning av källfilen via klippets source_path
        new_tid = t0(res.json())["id"]
        cid = t0(res.json())["clips"][0]["id"]
        res2 = client_.patch(f"/api/projects/{new_pid}/tracks/{new_tid}/clips/{cid}",
                             json={"trim_in": 0.5})
        assert res2.status_code == 200, res2.text
    finally:
        shutil.rmtree(main.WORKSPACE / new_pid, ignore_errors=True)
        projects.pop(new_pid, None)


def test_delete_project_removes_dir_and_list_entry(project):
    client_, pid, tid = project
    res = client_.delete(f"/api/projects/{pid}")
    assert res.status_code == 200, res.text
    assert not (main.WORKSPACE / pid).exists()
    assert client_.get(f"/api/projects/{pid}").status_code == 404


def test_rename_and_list(project):
    client_, pid, tid = project
    res = client_.patch(f"/api/projects/{pid}", json={"name": "Nytt namn"})
    assert res.status_code == 200, res.text
    assert res.json()["name"] == "Nytt namn"
    listing = client_.get("/api/projects").json()
    assert any(p["id"] == pid and p["name"] == "Nytt namn" for p in listing)


def test_recovery_restores_clips_and_history(project, tmp_path):
    client_, pid, tid = project
    import_to(client_, pid, tid, tmp_path, 2.0)
    projects.pop(pid, None)  # t.ex. uvicorn --reload
    state = client_.get(f"/api/projects/{pid}").json()
    t = t0(state)
    assert len(t["clips"]) == 2
    assert [h["summary"] for h in state["history"]] == ["Lade till klipp 'second.wav' vid 0.0 s"]
    assert state["history"][0]["ts"] > 0
    assert t["can_undo"] is True and t["can_redo"] is False


# ── Plan-tolkning ─────────────────────────────────────────────────────────────


def test_parse_plan_strips_code_fence():
    plan = main._parse_plan('```json\n{"summary": "s", "operations": []}\n```')
    assert plan.summary == "s" and plan.operations == []


def test_parse_plan_rejects_garbage():
    with pytest.raises(Exception):
        main._parse_plan("inte json")


def test_parse_plan_normalizes_fade_type_variants():
    def plan_with(fade_type):
        return main._parse_plan(json.dumps({
            "summary": "s",
            "operations": [{"action": "fade", "fade_type": fade_type, "fade_sec": 1.0}],
        }))
    # Små modeller skriver ibland 'fade_in'/'Fade Out' — tolereras
    assert plan_with("fade_in").operations[0].fade_type == "in"
    assert plan_with("Fade-Out").operations[0].fade_type == "out"
    assert plan_with("IN").operations[0].fade_type == "in"
    # Helt ogiltigt värde ger fortfarande valideringsfel
    with pytest.raises(Exception):
        plan_with("nope")


def test_parse_plan_tolerates_null_target_format():
    # Modeller kopierar ExamplePlan:s fullständiga fältlista och sätter
    # irrelevanta fält till null — target_format har default men Pydantic
    # ignorerar den vid explicit null, så null måste mappas till defaulten.
    plan = main._parse_plan(json.dumps({
        "summary": "s",
        "operations": [
            {"action": "place", "lib_id": "lib_1", "start_sec": 0.0, "target_format": None},
            {"action": "volume", "gain_db": -12.0, "target_format": None},
            {"action": "convert_library", "target_format": "flac"},
        ],
    }))
    assert [op.target_format for op in plan.operations] == ["mp3", "mp3", "flac"]


def test_parse_plan_extracts_json_from_prose():
    # Små modeller ibland blandar prose runt JSON:en — det första balanserade
    # objektet plockas ut i stället för att hela svaret förkastas
    plan = main._parse_plan('Här är planen:\n{"summary": "s", "operations": []}\nHoppsan!')
    assert plan.summary == "s" and plan.operations == []
    # Klammer inuti strängar förvirrar inte skannern
    plan = main._parse_plan('{"summary": "a {b} c", "operations": []}')
    assert plan.summary == "a {b} c"


def test_parse_plan_empty_gives_clear_error():
    with pytest.raises(main.HTTPException) as exc_info:
        main._parse_plan("   ")
    assert "tomt svar" in exc_info.value.detail


def test_parse_plan_error_includes_raw_snippet():
    with pytest.raises(main.HTTPException) as exc_info:
        main._parse_plan("Jag sänker volymen nu.")
    assert "Råsvar" in exc_info.value.detail
    assert "Jag sänker volymen nu." in exc_info.value.detail


def test_prompt_retries_with_correction_after_prose(project, monkeypatch):
    client_, pid, tid = project
    responses = ["Jag flyttar ljudet åt dig.", '{"summary": "Flyttade", "operations": []}']
    calls = {"n": 0}

    class _SeqClient:
        class chat:
            class completions:
                @staticmethod
                def create(**kwargs):
                    content = responses[min(calls["n"], len(responses) - 1)]
                    calls["n"] += 1
                    msg = type("_M", (), {"content": content})()
                    return type("_C", (), {"choices": [type("_Ch", (), {"message": msg})()]})()

    monkeypatch.setattr(main, "OpenAI", lambda **kw: _SeqClient())
    res = client_.post(prompt_url(pid), json={"prompt": "sänk volymen 3 dB"})
    assert res.status_code == 200, res.text
    assert calls["n"] == 2  # prose → korrektivt retry → JSON
    assert res.json()["history"][-1]["summary"] == "Flyttade"


def test_prompt_empty_response_gives_clear_422(project, monkeypatch):
    client_, pid, tid = project
    monkeypatch.setattr(_StubClient, "content", "")
    res = client_.post(prompt_url(pid), json={"prompt": "sänk volymen"})
    assert res.status_code == 422
    assert "tomt svar" in res.json()["detail"]


# ── LLM-leverantörskonfig (valfri OpenAI-kompatibel API / selfhosted modell) ──


def test_llm_config_defaults_from_env_and_never_leaks_key(monkeypatch):
    # Specifika värden — oberoende av vad backend/.env/ytterligare miljö har
    monkeypatch.setenv("LLM_BASE_URL", "http://llm.test/v1")
    monkeypatch.setenv("LLM_API_KEY", "test-key")
    monkeypatch.delenv("LLM_MODEL", raising=False)
    res = client.get("/api/llm/config")
    assert res.status_code == 200
    cfg = res.json()
    assert cfg["base_url"] == "http://llm.test/v1"
    assert cfg["model"] == main.DEFAULT_LLM_MODEL
    assert cfg["has_api_key"] is True
    assert cfg["configured"] is True
    assert "api_key" not in cfg


def test_llm_config_put_overrides_env_and_keeps_key_when_blank(monkeypatch):
    monkeypatch.setenv("LLM_BASE_URL", "http://llm.test/v1")
    monkeypatch.setenv("LLM_API_KEY", "test-key")
    monkeypatch.delenv("LLM_MODEL", raising=False)
    res = client.put("/api/llm/config", json={
        "base_url": "https://openrouter.ai/api/v1",
        "api_key": "sk-or-x",
        "model": "anthropic/claude-sonnet-4.5",
    })
    assert res.status_code == 200, res.text
    cfg = res.json()
    assert cfg["base_url"] == "https://openrouter.ai/api/v1"
    assert cfg["model"] == "anthropic/claude-sonnet-4.5"
    assert cfg["has_api_key"] is True
    # Tomma fält: base_url/model rensas (fallback till miljö), api_key behålls
    res = client.put("/api/llm/config", json={"base_url": "", "api_key": "", "model": ""})
    cfg = res.json()
    assert cfg["base_url"] == "http://llm.test/v1"
    assert cfg["model"] == main.DEFAULT_LLM_MODEL
    assert cfg["has_api_key"] is True


def test_llm_config_rejects_invalid_base_url():
    res = client.put("/api/llm/config", json={"base_url": "ftp://nope"})
    assert res.status_code == 422
    assert "http" in res.json()["detail"]


def test_prompt_uses_configured_model(project, tmp_path):
    client_, pid, tid = project
    client.put("/api/llm/config", json={"model": "gpt-4o-mini"})
    _StubClient.content = json.dumps({"summary": "x", "operations": []})
    res = client_.post(prompt_url(pid), json={"prompt": "Hej", "track_id": tid})
    assert res.status_code == 200, res.text
    assert _captured_prompt_calls[-1]["model"] == "gpt-4o-mini"


def test_llm_models_proxy_and_network_error(monkeypatch):
    monkeypatch.setenv("LLM_BASE_URL", "http://llm.test/v1")
    monkeypatch.setenv("LLM_API_KEY", "test-key")
    calls: list[tuple] = []

    def fake_get(url, **kw):
        calls.append((url, kw))
        return audio_gen.httpx.Response(
            200, json={"data": [{"id": "b-model"}, {"id": "a-model"}]}
        )

    monkeypatch.setattr(main.httpx, "get", fake_get)
    res = client.get("/api/llm/models")
    assert res.status_code == 200, res.text
    assert res.json()["models"] == ["a-model", "b-model"]
    url, kw = calls[0]
    assert url == "http://llm.test/v1/models"
    assert kw["headers"]["Authorization"] == "Bearer test-key"

    def boom(url, **kw):
        raise audio_gen.httpx.ConnectError("nope")

    monkeypatch.setattr(main.httpx, "get", boom)
    res = client.get("/api/llm/models")
    assert res.status_code == 502
    assert "leverantören" in res.json()["detail"].lower()


def test_llm_models_without_config_gives_503(monkeypatch):
    monkeypatch.delenv("LLM_BASE_URL", raising=False)
    monkeypatch.delenv("LLM_API_KEY", raising=False)
    assert client.get("/api/llm/config").json()["configured"] is False
    assert client.get("/api/llm/models").status_code == 503


# ── LLM-felhantering: leverantörsavvisningar måste bli tydliga HTTP-fel, inte 500 ──


def _sdk_status_error(status: int, message: str):
    """Bygger ett äkta openai-SDK-statusfel (openai 3.x använder httpx2)."""
    request = main.httpx.Request("POST", "https://openrouter.ai/api/v1/chat/completions")
    response = main.httpx.Response(status, request=request, json={"error": {"message": message}})
    return openai.APIStatusError(message, response=response, body={"error": {"message": message}})


def test_llm_error_mapping():
    http_exc = main._llm_error_to_http(_sdk_status_error(404, "Not a valid model ID"))
    assert http_exc.status_code == 404
    assert "modell" in http_exc.detail.lower()
    assert "Not a valid model ID" in http_exc.detail

    key_exc = main._llm_error_to_http(_sdk_status_error(401, "bad key"))
    assert key_exc.status_code == 401 and "nyckel" in key_exc.detail.lower()
    assert main._llm_error_to_http(_sdk_status_error(429, "slow down")).status_code == 429
    # 5xx från leverantören blir 502 (vårt gateway-fel)
    assert main._llm_error_to_http(_sdk_status_error(503, "upstream")).status_code == 502

    request = main.httpx.Request("POST", "http://x")
    assert main._llm_error_to_http(openai.APIConnectionError(request=request)).status_code == 502
    assert main._llm_error_to_http(openai.APITimeoutError(request=request)).status_code == 504


def test_brainstorm_provider_error_is_not_opaque_500(project, monkeypatch):
    client_, pid, tid = project

    def boom(self, **kwargs):
        raise _sdk_status_error(404, "Not a valid model ID")

    monkeypatch.setattr(_StubClient._Chat._Completions, "create", boom)
    res = client_.post(brainstorm_url(pid), json={"prompt": "Hej"})
    assert res.status_code == 404
    assert "modell" in res.json()["detail"].lower()


def test_prompt_connection_error_gives_502(project, monkeypatch):
    client_, pid, tid = project

    def boom(self, **kwargs):
        raise openai.APIConnectionError(request=main.httpx.Request("POST", "http://x"))

    monkeypatch.setattr(_StubClient._Chat._Completions, "create", boom)
    res = client_.post(prompt_url(pid), json={"prompt": "Hej", "track_id": tid})
    assert res.status_code == 502
    assert "leverantören" in res.json()["detail"].lower()


# ── Tal-till-text (/api/transcribe) ───────────────────────────────────────────


def test_transcribe_returns_text(tmp_path, monkeypatch):
    # Äkta ffmpeg-konvertering (webm/opus-namn men wav-innehåll) + mockad nod.
    monkeypatch.setenv("AUDIO_STT_URL", "http://stt.test/transcribe")
    wav = make_wav(tmp_path / "mic.wav", 1.0).read_bytes()
    monkeypatch.setattr(
        audio_stt.httpx, "post",
        lambda url, **kw: audio_stt.httpx.Response(
            200, json={"text": "  hej och välkommen  ", "language": "sv"}
        ),
    )
    res = client.post("/api/transcribe", files={"file": ("mic.webm", wav, "audio/webm")})
    assert res.status_code == 200, res.text
    assert res.json() == {"text": "hej och välkommen"}


def test_transcribe_server_unreachable_gives_502(tmp_path, monkeypatch):
    monkeypatch.setenv("AUDIO_STT_URL", "http://stt.test/transcribe")
    wav = make_wav(tmp_path / "mic.wav", 1.0).read_bytes()

    def boom(url, **kw):
        raise audio_stt.httpx.ConnectError("Tailscale-noden svarar inte")

    monkeypatch.setattr(audio_stt.httpx, "post", boom)
    res = client.post("/api/transcribe", files={"file": ("mic.webm", wav, "audio/webm")})
    assert res.status_code == 502, res.text
    assert "tal-till-text" in res.json()["detail"].lower()


def test_transcribe_empty_file_gives_400():
    res = client.post("/api/transcribe", files={"file": ("mic.webm", b"", "audio/webm")})
    assert res.status_code == 400


def test_generate_without_config_gives_503(project, monkeypatch):
    # Ljudgeneratorn är ett valfritt tillägg: utan AUDIO_GEN_URL ska planen
    # inte ens försöka nå nätet — 503 med konfigurationsbesked istället.
    client_, pid, tid = project
    monkeypatch.delenv("AUDIO_GEN_URL", raising=False)
    _StubClient.content = json.dumps({
        "summary": "Genererade bas",
        "operations": [{"action": "generate", "gen_prompt": "deep bass", "track_id": tid}],
    })
    res = client_.post(prompt_url(pid), json={"prompt": "generera bas", "track_id": tid})
    assert res.status_code == 503
    assert "inte konfigurerad" in res.json()["detail"]


def test_transcribe_without_config_gives_503(tmp_path, monkeypatch):
    monkeypatch.delenv("AUDIO_STT_URL", raising=False)
    monkeypatch.delenv("AUDIO_GEN_URL", raising=False)
    wav = make_wav(tmp_path / "mic.wav", 1.0).read_bytes()
    res = client.post("/api/transcribe", files={"file": ("mic.webm", wav, "audio/webm")})
    assert res.status_code == 503
    assert "inte konfigurerat" in res.json()["detail"]


def test_services_endpoint_reports_config(monkeypatch):
    monkeypatch.setenv("AUDIO_GEN_URL", "http://gen.test/generate")
    assert client.get("/api/services").json() == {"audio_gen": True, "audio_stt": True}
    monkeypatch.delenv("AUDIO_GEN_URL")
    assert client.get("/api/services").json() == {"audio_gen": False, "audio_stt": False}
