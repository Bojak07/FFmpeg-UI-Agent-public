import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Literal
from pydantic import BaseModel, Field, field_validator

# Exportformat → ffmpeg-codecflaggor. Delas av export_audio och mix_export så
# att formatlistan aldrig kan drifta mellan dem. Filändelsen avgör containern
# (så "opus" → .opus och "m4a" → .m4a/MP4); anroparen bygger den från fmt.
ExportFormat = Literal["wav", "mp3", "flac", "ogg", "opus", "m4a"]

EXPORT_CODECS: dict[ExportFormat, list[str]] = {
    "wav": ["-c:a", "pcm_s16le"],
    "mp3": ["-c:a", "libmp3lame", "-b:a", "192k"],
    "flac": ["-c:a", "flac"],
    "ogg": ["-c:a", "libvorbis", "-q:a", "6"],
    "opus": ["-c:a", "libopus", "-b:a", "128k"],
    "m4a": ["-c:a", "aac", "-b:a", "192k"],
}


class FFmpegMissingError(RuntimeError):
    """ffmpeg/ffprobe kunde inte hittas (varken env-override, PATH eller vanliga
    installationsplatser)."""


# Upplösning: env-override (FFMPEG_PATH/FFPROBE_PATH) → PATH → vanliga
# installationsplatser. Löses lat och cacheas per process — backend får inte bero på
# att terminalens PATH lästs in vid import (ett inläst PATH är ett vanligt problem
# efter att ffmpeg installerats i en redan öppen terminal/session).
_bin_cache: dict[str, str] = {}


def _exe_name(name: str) -> str:
    return name + ".exe" if sys.platform == "win32" else name


def _fallback_dirs() -> list[Path]:
    """Fast lista över vanliga installationsplatser — inga av användaren valda
    mappar skannas, så fallbacken är inte mindre pålitlig än PATH."""
    dirs: list[Path] = []
    if sys.platform == "win32":
        local = os.environ.get("LOCALAPPDATA")
        dirs += [
            Path(r"C:\ffmpeg") / "bin",
            Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "ffmpeg" / "bin",
            Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")) / "ffmpeg" / "bin",
            Path(os.environ.get("ProgramData", r"C:\ProgramData")) / "chocolatey" / "bin",
        ]
        if local:
            win_get = Path(local) / "Microsoft" / "WinGet"
            dirs.append(win_get / "Links")
            packages = win_get / "Packages"
            if packages.is_dir():
                try:
                    for pkg in sorted(packages.iterdir()):
                        if "ffmpeg" in pkg.name.lower():
                            dirs.extend(sorted(pkg.glob("**/bin")))
                except OSError:
                    pass
    else:
        dirs += [
            Path("/usr/local/bin"),
            Path("/opt/homebrew/bin"),
            Path("/usr/bin"),
            Path("/bin"),
            Path.home() / "ffmpeg" / "bin",
        ]
    return list(dict.fromkeys(dirs))


def _resolve_bin(name: str, env_var: str) -> str:
    cached = _bin_cache.get(name)
    if cached:
        return cached

    override = os.environ.get(env_var, "").strip()
    if override:
        candidate = Path(override)
        if candidate.is_dir():
            candidate = candidate / _exe_name(name)
        if candidate.is_file():
            _bin_cache[name] = str(candidate)
            return str(candidate)
        raise FFmpegMissingError(
            f"{env_var} är satt till {override} men hittade ingen {name}-körbar fil där "
            f"(letade efter {candidate}). Kontrollera inställningen eller ta bort den."
        )

    found = shutil.which(name)
    if found:
        _bin_cache[name] = found
        return found

    dirs = _fallback_dirs()
    for directory in dirs:
        candidate = directory / _exe_name(name)
        if candidate.is_file():
            _bin_cache[name] = str(candidate)
            return str(candidate)

    raise FFmpegMissingError(
        f"Hittade inte {name}: varken på PATH eller i vanliga installationsplatser "
        f"({', '.join(str(d) for d in dirs)}). Installera ffmpeg (t.ex. 'winget "
        f"install Gyan.FFmpeg') eller sätt {env_var} till sökvägen till körbaren — "
        "och öppna en ny terminal så att PATH läses in på nytt."
    )


def ffmpeg_bin() -> str:
    """Sökväg till ffmpeg: FFMPEG_PATH → PATH → vanliga installationsplatser."""
    return _resolve_bin("ffmpeg", "FFMPEG_PATH")


def ffprobe_bin() -> str:
    """Sökväg till ffprobe: FFPROBE_PATH → PATH → vanliga installationsplatser."""
    return _resolve_bin("ffprobe", "FFPROBE_PATH")


def _check_binaries() -> None:
    # Löser båda och kastar FFmpegMissingError med utförligt meddelande om någon saknas.
    ffmpeg_bin()
    ffprobe_bin()


class EditOperation(BaseModel):
    action: Literal[
        "trim",
        "cut",
        "volume",
        "fade",
        "normalize",
        "speed",
        "voice_enhance",
        "remove_silence",
        "merge",
        "place",
        "move",
        "pitch",
        "reverse",
        "echo",
        "modulation",
        "distortion",
        "stereo_width",
        "denoise",
        "deesser",
        "declick",
        "channel",
        "generate",
        "convert_library",
    ]
    start_sec: float | None = Field(None, ge=0, description="Starttid i sekunder (trim/cut; begränsar även volume/fade)")
    end_sec: float | None = Field(None, gt=0, description="Sluttid i sekunder (trim/cut; begränsar även volume)")
    gain_db: float | None = Field(None, ge=-30, le=30, description="Volymändring i dB (för volume)")
    fade_type: Literal["in", "out"] | None = Field(None, description="Riktning för fade")
    duration_sec: float | None = Field(
        None, gt=0, le=30,
        description="Längd i sekunder (för fade; för generate: det genererade ljudets längd, max 11)")
    speed_factor: float | None = Field(None, ge=0.5, le=2.0, description="Hastighet (t.ex. 1.25)")
    pitch_semitones: float | None = Field(None, ge=-12, le=12, description="Tonhöjd i halva toner (för pitch)")
    echo_delay_ms: float | None = Field(None, ge=20, le=2000, description="Ekots fördröjning i ms (för echo; default 250)")
    modulation_type: Literal["chorus", "flanger", "aphaser", "vibrato", "tremolo"] | None = Field(
        None, description="Modulationseffekt (för modulation)")
    crush_bits: int | None = Field(None, ge=1, le=16, description="Bitar för bitcrusher (för distortion; default 6)")
    sample_rate: int | None = Field(
        None, ge=4000, le=44100,
        description="Decimering: sänk samplet (t.ex. 8000) för lo-fi/gameboy-karaktär (för distortion)")
    stereo_factor: float | None = Field(
        None, ge=-10, le=10, description="Stereoistyrka: >1 bredare, <1 smalare, 1 = oförändrat (för stereo_width; default 2.0)")
    channel_mode: Literal["mono", "stereo", "swap", "extract"] | None = Field(
        None, description="Kanaläge (för channel): konvertera, byta plats vänster/höger eller extrahera kanal")
    channel_index: int | None = Field(None, ge=0, le=7, description="0-baserad kanal att extrahera (för channel extract)")
    # Konfigurerbara effektparametrar (biblioteks-UI:t; LLM-planer kan också
    # ange dem). None = motorns historiska förval, så gamla planer beter sig
    # oförändrat.
    loudness_i: float | None = Field(
        None, ge=-70, le=-5, description="Integrerad ljusstyrka i LUFS (för normalize/voice_enhance; default -16)")
    true_peak_db: float | None = Field(
        None, ge=-9, le=0, description="Maximal true peak i dBTP (för normalize/voice_enhance; default -1.5)")
    loudness_range: float | None = Field(
        None, ge=1, le=50, description="Loudness range i LU (för normalize/voice_enhance; default 11)")
    highpass_freq: float | None = Field(
        None, ge=20, le=1000, description="Highpass-gräns i Hz (för voice_enhance; default 80)")
    compressor_threshold_db: float | None = Field(
        None, ge=-60, le=0, description="Kompressor-tröskel i dB (för voice_enhance; default -18)")
    compressor_ratio: float | None = Field(
        None, ge=1, le=20, description="Kompressor-kvot (för voice_enhance; default 3)")
    silence_threshold_db: float | None = Field(
        None, ge=-80, le=0, description="Tystnads-tröskel i dB (för remove_silence; default -40)")
    silence_start_duration: float | None = Field(
        None, ge=0, le=10, description="Minsta tystnads-längd vid start i s (för remove_silence; default 0.2)")
    silence_stop_duration: float | None = Field(
        None, ge=0, le=10, description="Minsta tystnads-längd vid stopp i s (för remove_silence; default 0.4)")
    echo_in_gain: float | None = Field(
        None, ge=0, le=1, description="In-gain för eko (för echo; default 0.8)")
    echo_out_gain: float | None = Field(
        None, ge=0, le=1, description="Out-gain för eko (för echo; default 0.9)")
    echo_decay: float | None = Field(
        None, ge=0, le=1, description="Eko-svansens avklingning (för echo; default 0.3)")
    modulation_rate: float | None = Field(
        None, ge=0.1, le=20, description="Modulationsfrekvens i Hz (för modulation; förval beror på typ)")
    modulation_depth: float | None = Field(
        None, ge=0, le=100, description="Modulationsstyrka (för modulation; tolkas per typ — se _run_single_op)")
    noise_reduction: float | None = Field(
        None, ge=0.01, le=97, description="Brusreducering i dB (för denoise; default 12)")
    noise_floor_db: float | None = Field(
        None, ge=-80, le=-20, description="Brusgolv i dB (för denoise; default -50)")
    deesser_intensity: float | None = Field(
        None, ge=0, le=1, description="De-esser-intensitet (för deesser; default 0.5)")
    deesser_max: float | None = Field(
        None, ge=0, le=1, description="Maximal de-essing (för deesser; default 0.5)")
    declick_window: float | None = Field(
        None, ge=10, le=100, description="Fönsterstorlek för avklickning (för declick; default 55)")
    track_ids: list[str] | None = Field(
        None, description="Spår-id:n att slå ihop (endast för merge; måste vara enda operationen)")
    lib_id: str | None = Field(None, description="Biblioteksfil att placera (för place)")
    target_format: ExportFormat = Field(
        "mp3", description="Målformat för convert_library (standard mp3)")
    lib_ids: list[str] | None = Field(
        None, description="Biblioteks-id:n att konvertera (för convert_library; alternativt folder)")
    folder: str | None = Field(
        None, description="Biblioteksmapp att konvertera rekursivt (för convert_library; alternativt lib_ids)")
    gen_prompt: str | None = Field(
        None, max_length=400,
        description="Textprompt för ljudgenerering (för generate; engelska ger bäst resultat)")
    track_id: str | None = Field(
        None,
        description="Målspår: för place/move — befintligt spår-id (tr_…) eller spårnummer "
                    "('1', 'spår 1') för befintligt spår, new_<n> för nytt spår; "
                    "för övriga operationer vilket spår region/mål gäller (valfritt — annars aktivt spår)")
    clip_id: str | None = Field(None, description="Klipp att redigera (högsta prioritet när en operation ska ha ett "
                          "specifikt klipp; move kräver clip_id)")

    @field_validator("fade_type", mode="before")
    @classmethod
    def _normalize_fade_type(cls, v: object) -> object:
        """Små/modella svarar ibland 'fade_in' eller 'Fade Out' i stället för de
        exakta literalerna 'in'/'out' — toleranta varianter mappas så planen ändå
        går igenom. Okända värden släpps igenom (pydantic ger sedan felet)."""
        if not isinstance(v, str):
            return v
        s = v.strip().lower().replace("-", "_").replace(" ", "_")
        normalized = {"fade_in": "in", "fadein": "in", "fade_out": "out", "fadeout": "out"}.get(s, s)
        return normalized if normalized in ("in", "out") else v

    @field_validator("target_format", mode="before")
    @classmethod
    def _default_null_target_format(cls, v: object) -> object:
        """Modellerna kopierar ExamplePlan:s fullständiga fältlista och sätter
        fält som inte gäller för operationen till null — även target_format,
        trots att det har default. Ett explicit null ignorerar defaulten i
        Pydantic, så null mappas till defaulten 'mp3' i stället för att hela
        planen fallerar. Endast convert_library läser fältet."""
        return "mp3" if v is None else v


class EditPlan(BaseModel):
    summary: str = Field(..., description="Kort förklaring på svenska av vad som utförs")
    operations: list[EditOperation] = Field(
        ...,
        description="Redigeringsoperationer; tom lista innebär att ingen ändring görs",
    )


def get_audio_duration(file_path: Path) -> float:
    _check_binaries()
    cmd = [
        ffprobe_bin(),
        "-v", "error",
        "-show_entries", "format=duration",
        "-of", "json",
        str(file_path),
    ]
    res = subprocess.run(cmd, capture_output=True, text=True, check=True)
    data = json.loads(res.stdout)
    return float(data["format"]["duration"])


def get_audio_channels(file_path: Path) -> int:
    """Antal ljudkanaler i en fil (för kanalhanterings-effekter)."""
    _check_binaries()
    cmd = [
        ffprobe_bin(),
        "-v", "error",
        "-select_streams", "a:0",
        "-show_entries", "stream=channels",
        "-of", "json",
        str(file_path),
    ]
    res = subprocess.run(cmd, capture_output=True, text=True, check=True)
    data = json.loads(res.stdout)
    return int(data["streams"][0]["channels"])


def measure_track_levels(file_path: Path) -> tuple[float | None, float | None]:
    """Mäter integrerad loudness (LUFS) och sample-peak (dB) för en ljudfil.

    Kör ebur128 och volumedetect i samma FFmpeg-pass (asplit) så att ljudet
    bara avkodas en gång. Returnerar (lufs, peak_db); None betyder att måttet
    kunde inte hämtas (ogiltig fil, saknat ljudspår eller tolkningsfel).
    """
    _check_binaries()
    cmd = [
        ffmpeg_bin(), "-hide_banner", "-i", str(file_path),
        "-filter_complex",
        "[0:a]asplit=2[a][b];[a]ebur128=framelog=quiet[e];[b]volumedetect[v]",
        "-map", "[e]", "-map", "[v]", "-f", "null", "-",
    ]
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, check=True)
    except (subprocess.CalledProcessError, OSError):
        return (None, None)
    stderr = res.stderr or ""
    m_lufs = re.search(r"^\s*I:\s+(-?\d+(?:\.\d+)?)\s*LUFS", stderr, re.MULTILINE)
    m_peak = re.search(r"max_volume:\s+(-?\d+(?:\.\d+)?)\s*dB", stderr)
    lufs = float(m_lufs.group(1)) if m_lufs else None
    peak = float(m_peak.group(1)) if m_peak else None
    return (lufs, peak)


def normalize_import(input_path: Path, output_wav: Path) -> float:
    _check_binaries()
    cmd = [
        ffmpeg_bin(), "-y",
        "-i", str(input_path),
        "-ar", "44100",
        "-ac", "2",
        "-c:a", "pcm_s16le",
        str(output_wav),
    ]
    subprocess.run(cmd, capture_output=True, text=True, check=True)
    return get_audio_duration(output_wav)


def normalize_for_stt(input_path: Path, output_wav: Path) -> float:
    """Konverterar till 16 kHz mono PCM16 WAV — Whispers optimala indataformat.
    Webbläsarens MediaRecorder ger webm/opus, som ffmpeg dekodar här (ffmpeg
    läser innehållet, inte filändelsen)."""
    _check_binaries()
    cmd = [
        ffmpeg_bin(), "-y",
        "-i", str(input_path),
        "-ar", "16000",
        "-ac", "1",
        "-c:a", "pcm_s16le",
        str(output_wav),
    ]
    subprocess.run(cmd, capture_output=True, text=True, check=True)
    return get_audio_duration(output_wav)


def trim_clip(input_wav: Path, output_wav: Path, start: float, end: float) -> None:
    """Klipper till ett intervall — samma FFmpeg-kommando som trim-actionen.

    Separat hjälpfunktion så att konsumenter (t.ex. export av markeringar) kan
    klippa utan att bygga en EditOperation.
    """
    _check_binaries()
    total_dur = get_audio_duration(input_wav)
    start = max(0.0, start)
    end = min(end, total_dur)
    cmd = [
        ffmpeg_bin(), "-y", "-i", str(input_wav),
        "-ss", str(start), "-to", str(end), "-c:a", "pcm_s16le", str(output_wav),
    ]
    subprocess.run(cmd, capture_output=True, text=True, check=True)


def _loudnorm_af(op: EditOperation) -> str:
    """loudnorm-filter för normalize/voice_enhance; saknade fält = förval."""
    return (
        f"loudnorm=I={op.loudness_i if op.loudness_i is not None else -16}"
        f":TP={op.true_peak_db if op.true_peak_db is not None else -1.5}"
        f":LRA={op.loudness_range if op.loudness_range is not None else 11}"
    )


def _run_single_op(op: EditOperation, src: Path, dst: Path) -> None:
    total_dur = get_audio_duration(src)

    if op.action == "trim":
        trim_clip(src, dst, op.start_sec or 0.0, op.end_sec or total_dur)
        return

    elif op.action == "cut":
        start = max(0.0, op.start_sec or 0.0)
        end = min(op.end_sec or 0.0, total_dur)
        if start <= 0.01:
            fc = f"[0:a]atrim=start={end},asetpts=PTS-STARTPTS[out]"
        elif end >= total_dur - 0.01:
            fc = f"[0:a]atrim=0:{start},asetpts=PTS-STARTPTS[out]"
        else:
            fc = (
                f"[0:a]atrim=0:{start},asetpts=PTS-STARTPTS[a];"
                f"[0:a]atrim=start={end},asetpts=PTS-STARTPTS[b];"
                f"[a][b]concat=n=2:v=0:a=1[out]"
            )
        cmd = [ffmpeg_bin(), "-y", "-i", str(src), "-filter_complex", fc, "-map", "[out]", "-c:a", "pcm_s16le", str(dst)]

    elif op.action == "volume":
        db = op.gain_db if op.gain_db is not None else 0.0
        if op.start_sec is None and op.end_sec is None:
            cmd = [ffmpeg_bin(), "-y", "-i", str(src), "-af", f"volume={db}dB", "-c:a", "pcm_s16le", str(dst)]
        else:
            # Dela i [0,start), [start,end) och [end,slut) och volymjustera
            # mitten — sampel-exakt. Filtrets timeline-stöd (enable=...) gav
            # fel gain i praktiska mätningar med ffmpeg 9.1 och används därför
            # inte, trots att gatingen i sig fungerar.
            s = max(0.0, op.start_sec or 0.0)
            e = total_dur if op.end_sec is None else min(op.end_sec, total_dur)
            if e <= s:
                shutil.copyfile(src, dst)
                return
            else:
                n = 1 + (1 if s > 0.01 else 0) + (1 if e < total_dur - 0.01 else 0)
                outs = [f"[s{i}]" for i in range(n)]
                chains = ["[0:a]asplit=" + str(n) + "".join(outs)]
                i = 0
                if s > 0.01:
                    chains.append(f"{outs[0]}atrim=0:{s},asetpts=PTS-STARTPTS[o0]")
                    i = 1
                chains.append(f"{outs[i]}atrim={s}:{e},asetpts=PTS-STARTPTS,volume={db}dB[o{i}]")
                i += 1
                if e < total_dur - 0.01:
                    chains.append(f"{outs[i]}atrim={e},asetpts=PTS-STARTPTS[o{i}]")
                chains.append("".join(f"[o{j}]" for j in range(n)) + f"concat=n={n}:v=0:a=1[out]")
                cmd = [ffmpeg_bin(), "-y", "-i", str(src), "-filter_complex", ";".join(chains),
                       "-map", "[out]", "-c:a", "pcm_s16le", str(dst)]

    elif op.action == "fade":
        dur = min(op.duration_sec or 1.0, total_dur)
        # start_sec styr var fade börjar; fade out ankar till slutet utan start_sec
        st = op.start_sec if op.start_sec is not None else (
            max(0.0, total_dur - dur) if op.fade_type == "out" else 0.0)
        st = min(max(0.0, st), total_dur)
        if op.fade_type == "out":
            af = f"afade=t=out:st={st}:d={dur}"
        else:
            af = f"afade=t=in:st={st}:d={dur}"
        cmd = [ffmpeg_bin(), "-y", "-i", str(src), "-af", af, "-c:a", "pcm_s16le", str(dst)]

    elif op.action == "normalize":
        # loudnorm arbetar internt i 192 kHz; sampla tillbaka till projektstandarden
        cmd = [ffmpeg_bin(), "-y", "-i", str(src), "-af", f"{_loudnorm_af(op)},aresample=44100", "-c:a", "pcm_s16le", str(dst)]

    elif op.action == "speed":
        factor = op.speed_factor or 1.0
        cmd = [ffmpeg_bin(), "-y", "-i", str(src), "-af", f"atempo={factor}", "-c:a", "pcm_s16le", str(dst)]

    elif op.action == "voice_enhance":
        af = (
            f"highpass=f={op.highpass_freq if op.highpass_freq is not None else 80},"
            f"acompressor=threshold={op.compressor_threshold_db if op.compressor_threshold_db is not None else -18}dB:"
            f"ratio={op.compressor_ratio if op.compressor_ratio is not None else 3}:attack=5:release=50,"
            f"{_loudnorm_af(op)},aresample=44100"
        )
        cmd = [ffmpeg_bin(), "-y", "-i", str(src), "-af", af, "-c:a", "pcm_s16le", str(dst)]

    elif op.action == "remove_silence":
        threshold = op.silence_threshold_db if op.silence_threshold_db is not None else -40
        af = (
            f"silenceremove=start_periods=1:"
            f"start_duration={op.silence_start_duration if op.silence_start_duration is not None else 0.2}:"
            f"start_threshold={threshold}dB:stop_periods=-1:"
            f"stop_duration={op.silence_stop_duration if op.silence_stop_duration is not None else 0.4}:"
            f"stop_threshold={threshold}dB"
        )
        cmd = [ffmpeg_bin(), "-y", "-i", str(src), "-af", af, "-c:a", "pcm_s16le", str(dst)]

    elif op.action == "pitch":
        # rubberband: tonhöjd utan hastighetsändring (tempo=1) — kräver ett
        # ffmpeg-bygg med librubberband (t.ex. Gyan full-build); en asetrate-
        # fallback skulle nämligen ändra även tempot.
        semitones = op.pitch_semitones or 0.0
        if abs(semitones) < 1e-9:
            shutil.copyfile(src, dst)
            return
        factor = 2 ** (semitones / 12)
        cmd = [ffmpeg_bin(), "-y", "-i", str(src), "-af",
               f"rubberband=tempo=1:pitch={factor:.6f}", "-c:a", "pcm_s16le", str(dst)]

    elif op.action == "reverse":
        cmd = [ffmpeg_bin(), "-y", "-i", str(src), "-af", "areverse", "-c:a", "pcm_s16le", str(dst)]

    elif op.action == "echo":
        # aecho lägger till en svans efter källan på ≈ fördröjningens längd —
        # klippet blir därmed något längre; processrenderingen räknar om längden.
        delay = int(op.echo_delay_ms or 250)
        cmd = [ffmpeg_bin(), "-y", "-i", str(src), "-af",
               f"aecho={op.echo_in_gain if op.echo_in_gain is not None else 0.8}:"
               f"{op.echo_out_gain if op.echo_out_gain is not None else 0.9}:{delay}:"
               f"{op.echo_decay if op.echo_decay is not None else 0.3}",
               "-c:a", "pcm_s16le", str(dst)]

    elif op.action == "modulation":
        # Chorus/aphaser får explicita gains så att torrsignalen behålls
        # (defaultarna dämpar ~6 dB); flanger/vibrato/tremolo är level-neutrala
        # med sina defaults. modulation_rate/depth tolkas per typ:
        # chorus: speeds/depths; flanger: speed/depth (0-10); aphaser:
        # speed/decay (0-0.99); vibrato/tremolo: f/d (0-1). Värden klampas
        # till filtret tillåtna intervall.
        mod_type = op.modulation_type or "chorus"
        rate = op.modulation_rate
        depth = op.modulation_depth
        if mod_type == "chorus":
            fx = (f"chorus=in_gain=1.0:out_gain=0.7:delays=25:decays=0.4:"
                  f"speeds={rate if rate is not None else 0.5}:"
                  f"depths={depth if depth is not None else 8}")
        elif mod_type == "flanger":
            fx = (f"flanger=speed={min(rate, 10) if rate is not None else 0.5}:"
                  f"depth={min(depth, 10) if depth is not None else 2}")
        elif mod_type == "aphaser":
            fx = (f"aphaser=in_gain=1:out_gain=0.74:delay=3:"
                  f"decay={min(depth, 0.99) if depth is not None else 0.4}:"
                  f"speed={min(rate, 2) if rate is not None else 0.5}")
        elif mod_type == "vibrato":
            fx = f"vibrato=f={rate if rate is not None else 5}:d={min(depth, 1) if depth is not None else 0.5}"
        elif mod_type == "tremolo":
            fx = f"tremolo=f={rate if rate is not None else 5}:d={min(depth, 1) if depth is not None else 0.5}"
        else:
            raise ValueError(f"Okänd modulation_type: {mod_type}")
        cmd = [ffmpeg_bin(), "-y", "-i", str(src), "-af", fx, "-c:a", "pcm_s16le", str(dst)]

    elif op.action == "distortion":
        # mix=0 (hel wet) och aa=0: acrusher:s defaults (mix=0.5, aa=0.5) gör
        # att halva torrsignalen plus aliasing-brus blandas in — då blir
        # "6 bit" i praktiken en svag distorsion istället för en äkta bitcrush.
        crush = f"acrusher=bits={op.crush_bits or 6}:mix=0:aa=0"
        # sample_rate ger decimering (lo-fi/gameboy-karaktär): aresample
        # lågpassfiltrerar och decimerar; upp till 44100 Hz igen
        # (normalize_import:s fasta rate) så att spårblandningen inte påverkas.
        if op.sample_rate:
            crush = f"aresample={op.sample_rate},{crush},aresample=44100"
        cmd = [ffmpeg_bin(), "-y", "-i", str(src), "-af", crush, "-c:a", "pcm_s16le", str(dst)]

    elif op.action == "stereo_width":
        m = op.stereo_factor if op.stereo_factor is not None else 2.0
        cmd = [ffmpeg_bin(), "-y", "-i", str(src), "-af",
               f"extrastereo=m={m}", "-c:a", "pcm_s16le", str(dst)]

    elif op.action == "denoise":
        cmd = [ffmpeg_bin(), "-y", "-i", str(src), "-af",
               f"afftdn=nr={op.noise_reduction if op.noise_reduction is not None else 12}:"
               f"nf={op.noise_floor_db if op.noise_floor_db is not None else -50}",
               "-c:a", "pcm_s16le", str(dst)]

    elif op.action == "deesser":
        # i=0 (filterts default) är passivt — 0.5 ger en diskret -4.5 dB på sibilans.
        cmd = [ffmpeg_bin(), "-y", "-i", str(src), "-af",
               f"deesser=i={op.deesser_intensity if op.deesser_intensity is not None else 0.5}:"
               f"m={op.deesser_max if op.deesser_max is not None else 0.5}",
               "-c:a", "pcm_s16le", str(dst)]

    elif op.action == "declick":
        cmd = [ffmpeg_bin(), "-y", "-i", str(src), "-af",
               f"adeclick=w={op.declick_window if op.declick_window is not None else 55},adeclip",
               "-c:a", "pcm_s16le", str(dst)]

    elif op.action == "channel":
        mode = op.channel_mode or "stereo"
        channels = get_audio_channels(src)
        if mode == "mono":
            if channels <= 1:
                shutil.copyfile(src, dst)
                return
            af = "aformat=channel_layouts=mono"
        elif mode == "stereo":
            if channels == 2:
                shutil.copyfile(src, dst)
                return
            af = "aformat=channel_layouts=stereo"
        elif mode == "swap":
            if channels < 2:
                # Mono har inget vänster/höger att byta plats på.
                shutil.copyfile(src, dst)
                return
            af = "pan=stereo|c0=c1|c1=c0"
        elif mode == "extract":
            idx = op.channel_index
            if idx is None:
                raise ValueError("channel extract kräver channel_index (0-baserad kanal).")
            if idx >= channels:
                raise ValueError(f"Kanal {idx} finns inte — filen har {channels} kanal(er).")
            af = f"pan=mono|c0=c{idx}"
        else:
            raise ValueError(f"Okänt channel_mode: {mode}")
        cmd = [ffmpeg_bin(), "-y", "-i", str(src), "-af", af, "-c:a", "pcm_s16le", str(dst)]

    else:
        raise ValueError(f"Okänd åtgärd: {op.action}")

    subprocess.run(cmd, capture_output=True, text=True, check=True)


def apply_edit_plan(plan: EditPlan, input_wav: Path, output_wav: Path) -> float:
    _check_binaries()
    if not plan.operations:
        # No-op: modellen fann ingen redigeringsinstruktion — kopiera ljudet
        # oförändrat så att versionskontraktet (v{n}.wav finns) gäller.
        shutil.copyfile(input_wav, output_wav)
        return get_audio_duration(output_wav)
    with tempfile.TemporaryDirectory() as tmp_dir:
        current = input_wav
        for idx, op in enumerate(plan.operations):
            next_file = output_wav if idx == len(plan.operations) - 1 else Path(tmp_dir) / f"step_{idx}.wav"
            _run_single_op(op, current, next_file)
            current = next_file
    return get_audio_duration(output_wav)


def export_audio(input_wav: Path, output_file: Path, fmt: ExportFormat) -> None:
    _check_binaries()
    cmd = [ffmpeg_bin(), "-y", "-i", str(input_wav), *EXPORT_CODECS[fmt], str(output_file)]
    subprocess.run(cmd, capture_output=True, text=True, check=True)


def render_track_mix(clips: list[dict], output_file: Path) -> float:
    """Renderar ett spårs klipps-blandning till en fil — Stadie 3:s kärna.

    Varje klipp är en dict med (upplösta) fält: source_path (absolut), start_sec,
    trim_in, trim_out (0 = källans slut), gain_db, fade_type, fade_sec. Trimmen
    appliceras med input -ss/-t, därefter fade + volym, och adelay placerar klippet
    vid sin starttid. amix (normalize=0) lägger ihop signalerna; längden blir det
    längsta klippet (start + klippets längd). Returnerar total längd (0.0 för tom).
    """
    _check_binaries()
    if not clips:
        return 0.0
    chains: list[str] = []
    inputs: list[str] = []
    for i, c in enumerate(clips):
        path = Path(c["source_path"])
        dur = get_audio_duration(path)
        trim_in = max(0.0, float(c.get("trim_in") or 0.0))
        trim_out = float(c.get("trim_out") or 0.0)
        trim_end = min(trim_out if trim_out > 0 else dur, dur)
        clip_len = max(0.0, trim_end - trim_in)
        af: list[str] = []
        fade_type = c.get("fade_type")
        fade_sec = float(c.get("fade_sec") or 0.0)
        if fade_type == "in" and fade_sec > 0:
            af.append(f"afade=t=in:st=0:d={min(fade_sec, clip_len)}")
        if fade_type == "out" and fade_sec > 0:
            fd = min(fade_sec, clip_len)
            af.append(f"afade=t=out:st={max(0.0, clip_len - fd)}:d={fd}")
        gain_db = c.get("gain_db")
        if gain_db is not None and gain_db != 0:
            af.append(f"volume={gain_db}dB")
        start = float(c.get("start_sec") or 0.0)
        if start > 0:
            af.append(f"adelay={round(start * 1000)}:all=1")
        chains.append(f"[{i}:a]" + (",".join(af) if af else "anull") + f"[a{i}]")
        inputs += ["-ss", str(trim_in), "-t", str(clip_len), "-i", str(path)]
    chains.append(
        "".join(f"[a{i}]" for i in range(len(clips)))
        + f"amix=inputs={len(clips)}:duration=longest:normalize=0[out]"
    )
    cmd = [
        ffmpeg_bin(), "-y", *inputs,
        "-filter_complex", ";".join(chains),
        "-map", "[out]", "-c:a", "pcm_s16le", str(output_file),
    ]
    subprocess.run(cmd, capture_output=True, text=True, check=True)
    return get_audio_duration(output_file)


def mix_export(
    track_files: list[tuple[Path, float, float]],
    output_file: Path,
    fmt: ExportFormat,
) -> None:
    """Blandar flera ljudspår (var sin volym + fördröjning) till en fil — export i Stadie 2.

    normalize=0 gör att amix lägger ihop signalen i stället för att dela på
    antal ingångar (kräver ffmpeg ≥ 4.4). Längden blir det längsta spåret
    (fördröjning + spårlängd). adelay lägger tystnad framför spåret så att det
    börjar spela vid angiven tid istället för vid 0.
    """
    _check_binaries()

    def _parts(vol: float, offset: float) -> list[str]:
        parts = []
        if offset > 0:
            parts.append(f"adelay={round(offset * 1000)}:all=1")
        if vol != 1.0:
            parts.append(f"volume={vol}")
        return parts

    if len(track_files) == 1:
        src, vol, offset = track_files[0]
        cmd = [ffmpeg_bin(), "-y", "-i", str(src)]
        parts = _parts(vol, offset)
        if parts:
            cmd += ["-af", ",".join(parts)]
        cmd += [*EXPORT_CODECS[fmt], str(output_file)]
    else:
        chains = [
            f"[{i}:a]{','.join(_parts(vol, offset)) or 'anull'}[a{i}]"
            for i, (_, vol, offset) in enumerate(track_files)
        ]
        inputs = [arg for src, _, _ in track_files for arg in ("-i", str(src))]
        mix = "".join(f"[a{i}]" for i in range(len(track_files)))
        chains.append(
            f"{mix}amix=inputs={len(track_files)}:duration=longest:normalize=0[out]"
        )
        cmd = [
            ffmpeg_bin(), "-y", *inputs,
            "-filter_complex", ";".join(chains),
            "-map", "[out]", *EXPORT_CODECS[fmt], str(output_file),
        ]
    subprocess.run(cmd, capture_output=True, text=True, check=True)