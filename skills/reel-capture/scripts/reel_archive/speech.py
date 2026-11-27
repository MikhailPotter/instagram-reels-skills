"""Local, timestamped Parakeet transcription. The archive process needs only FFmpeg."""

from __future__ import annotations

import hashlib
import json
import math
import os
import platform
import subprocess
import sys
import tempfile
import wave
from importlib.metadata import version
from pathlib import Path

DEFAULT_MODEL = "ramakairi/parakeet-ultra-mlx"
DEFAULT_REVISION = "1cdea4c056d9a50eea95b8834f1dcd843f0cf8f3"


class Unavailable(Exception):
    """A local runtime, executable or prefetched model is missing."""


def _decode(media: Path, wav: Path) -> tuple[float, bool]:
    # Keep timestamps relative to the start of the Reel. Resampling inserts PCM
    # silence for a late first audio packet and for gaps between audio packets.
    command = [
        "ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-xerror",
        "-copyts", "-start_at_zero", "-protocol_whitelist", "file,pipe",
        "-i", str(media.resolve()), "-map", "0:a:0", "-vn", "-sn", "-dn",
        "-af", "aresample=16000:async=1:first_pts=0", "-ac", "1", "-ar", "16000",
        "-c:a", "pcm_s16le", str(wav),
    ]
    process = subprocess.run(command, capture_output=True, text=True, timeout=600)
    if process.returncode:
        raise ValueError(process.stderr.strip()[-500:] or "FFmpeg could not decode the audio.")
    with wave.open(str(wav), "rb") as stream:
        frames = stream.getnframes()
        if not frames:
            raise ValueError("The audio track yielded no decoded samples.")
        duration = frames / stream.getframerate()
        for block in iter(lambda: stream.readframes(65536), b""):
            if block.strip(b"\x00"):
                return duration, False
    return duration, True


def _local_weights(model: str) -> tuple[Path, str]:
    directory = Path(model).expanduser()
    if directory.is_dir():
        directory = directory.resolve()
        local_dir = True
    else:
        if directory.is_absolute() or model.startswith("."):
            raise Unavailable("The selected local model directory does not exist.")
        from huggingface_hub import snapshot_download
        from huggingface_hub.errors import LocalEntryNotFoundError

        requested = DEFAULT_REVISION if model == DEFAULT_MODEL else None
        try:
            directory = Path(snapshot_download(model, revision=requested, local_files_only=True))
        except LocalEntryNotFoundError as exc:
            revision = f" --revision {requested}" if requested else ""
            raise Unavailable(f"Prefetch the model with 'hf download {model}{revision}'.") from exc
        local_dir = False
    files = [directory / "config.json", directory / "model.safetensors"]
    if not all(file.is_file() for file in files):
        raise Unavailable("The cached model needs config.json and model.safetensors.")
    if not local_dir:
        return directory, directory.name
    # A separately supplied directory has no verified upstream commit. Identify
    # the actual pair of files consumed by parakeet-mlx with a content digest.
    digest = hashlib.sha256()
    for file in files:
        digest.update(file.stat().st_size.to_bytes(8, "big"))
        with file.open("rb") as stream:
            for chunk in iter(lambda: stream.read(1 << 20), b""):
                digest.update(chunk)
    return directory, "sha256:" + digest.hexdigest()


def _language(text: str) -> tuple[str, str | None]:
    # Parakeet emits multilingual text without identifying its language.
    if sum(c.isalpha() for c in text) >= 30:
        try:
            from py3langid.langid import LanguageIdentifier, MODEL_FILE
            identifier = LanguageIdentifier.from_model_file(MODEL_FILE, norm_probs=True)
            code, confidence = identifier.classify(text)
            if confidence >= 0.90:
                return code, "py3langid transcript estimate"
        except (ImportError, OSError, ValueError):
            pass
    return "und", None


def _recognize(wav: Path, model: str) -> dict:
    if platform.system() != "Darwin" or platform.machine() != "arm64":
        raise Unavailable("This Parakeet MLX backend requires Apple Silicon macOS.")
    from parakeet_mlx import from_pretrained
    from parakeet_mlx.alignment import SentenceConfig
    from parakeet_mlx.parakeet import DecodingConfig

    directory, revision = _local_weights(model)
    recognizer = from_pretrained(str(directory))
    config = DecodingConfig(sentence=SentenceConfig(max_words=14, silence_gap=0.8))
    result = recognizer.transcribe(str(wav), chunk_duration=60, overlap_duration=10,
                                   decoding_config=config)
    cues = [(float(s.start), float(s.end), s.text) for s in result.sentences if s.text.strip()]
    if result.text.strip() and not cues:
        raise ValueError("Recognition returned text without aligned speech segments.")
    language, source = _language(result.text)
    return dict(cues=cues, revision=revision, runtime="parakeet-mlx", runtime_version=version("parakeet-mlx"),
                language=language, language_source=source)


def _worker(wav: Path, model: str) -> dict:
    # Isolate native MLX/Metal failures so a crashed recognizer cannot abort
    # the archive or prevent independent visual stages from running.
    output = wav.with_suffix(".json")
    python = os.environ.get("REEL_ARCHIVE_ASR_PYTHON") or sys.executable
    env = {**os.environ, "HF_HUB_OFFLINE": "1", "HF_HUB_DISABLE_TELEMETRY": "1"}
    process = subprocess.run([python, str(Path(__file__).resolve()), str(wav), model, str(output)],
                             capture_output=True, text=True, env=env, timeout=1800)
    if process.returncode or not output.is_file():
        message = process.stderr.strip()[-500:] or f"Process exited with code {process.returncode}."
        raise ValueError(f"Local recognition did not finish. {message}")
    result = json.loads(output.read_text(encoding="utf-8"))
    if result.get("status") == "unavailable":
        raise Unavailable(result["detail"])
    if result.get("status") == "failed":
        raise ValueError(result["detail"])
    return result


def _time(milliseconds: int) -> str:
    seconds, fraction = divmod(milliseconds, 1000)
    minutes, seconds = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours:02}:{minutes:02}:{seconds:02},{fraction:03}"


def _subtitles(cues: list, duration: float) -> str:
    lines = []
    previous = 0
    limit = round(duration * 1000)
    for start, end, text in cues:
        if not (math.isfinite(start) and math.isfinite(end) and end >= start):
            raise ValueError("Local recognition returned invalid timestamps.")
        start_ms = max(previous, round(start * 1000))
        end_ms = min(limit, max(start_ms + 1, round(end * 1000)))
        if end_ms <= start_ms:
            raise ValueError("A speech timestamp falls outside the decoded audio.")
        lines.append(f"{len(lines) + 1}\n{_time(start_ms)} --> {_time(end_ms)}\n{text.strip()}\n")
        previous = end_ms
    return "\n".join(lines)


def transcribe(media: Path, out: Path, model: str = DEFAULT_MODEL,
               has_audio: bool = True, audio_removed: bool = False) -> dict:
    """Write speech.srt in a fresh stage directory. Relative paths refer to out."""
    stage = dict(status="failed", model=model, revision=None, language="und", path=None,
                 cue_count=0, requested_revision=DEFAULT_REVISION if model == DEFAULT_MODEL else None)
    if not has_audio:
        return {**stage, "status": "audio_removed_by_instagram" if audio_removed else "no_audio_track"}
    empty_status = "audio_removed_by_instagram" if audio_removed else "no_speech_detected"
    try:
        out.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=out) as temp:
            wav = Path(temp) / "audio.wav"
            duration, silent = _decode(media, wav)
            if silent:
                return {**stage, "status": empty_status, "detail": "Decoded PCM is silent."}
            result = _worker(wav, model)
            cues = result.pop("cues")
            stage.update(result)
            if not cues:
                return {**stage, "status": empty_status, "detail": "Recognition returned no speech."}
            destination = out / "speech.srt"
            draft = Path(temp) / destination.name
            draft.write_text(_subtitles(cues, duration), encoding="utf-8")
            draft.replace(destination)
            return {**stage, "status": "complete", "path": destination.name, "cue_count": len(cues)}
    except (FileNotFoundError, Unavailable) as exc:
        return {**stage, "status": "unavailable", "detail": str(exc)}
    except (ValueError, OSError, subprocess.SubprocessError, wave.Error, EOFError) as exc:
        return {**stage, "status": "failed", "detail": str(exc)}


if __name__ == "__main__":
    wav_path, model_id, output_path = sys.argv[1:]
    try:
        response = _recognize(Path(wav_path), model_id)
    except (ImportError, Unavailable) as exc:
        response = {"status": "unavailable", "detail": str(exc)}
    except Exception as exc:
        response = {"status": "failed", "detail": f"{type(exc).__name__}: {exc}"}
    Path(output_path).write_text(json.dumps(response, ensure_ascii=False), encoding="utf-8")
