"""Build or resume one Reel packet within a selected archive."""

import hashlib
import shutil
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from . import source
from .archive import Choice, locate, lock, place, read_json, write_json, write_text
from .report import card
from .speech import DEFAULT_MODEL, DEFAULT_REVISION, transcribe
from .visual import visual, visual_key

METRICS = ("views", "plays", "likes", "comments", "shares", "reposts", "saves")
SPEECH_DONE = {"complete", "no_audio_track", "no_speech_detected", "audio_removed_by_instagram"}


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _bundle_files(directory):
    return {p.relative_to(directory).as_posix(): digest(p)
            for p in sorted(directory.rglob("*")) if p.is_file() and p.name != "stage.json"}


def stage(folder, name, key, complete_states, build):
    target = folder / name
    previous = folder / f".{name}-previous"
    if previous.exists():
        if target.exists():
            shutil.rmtree(previous)
        else:
            previous.rename(target)
    try:
        receipt = read_json(target / "stage.json", {})
    except ValueError:
        receipt = {}
    if not isinstance(receipt, dict) or not isinstance(receipt.get("key"), list):
        receipt = {}
    intact = bool(receipt) and receipt.get("files") == _bundle_files(target)
    healthy = intact and receipt.get("status") in complete_states
    waiting = receipt.get("status") == "partial" and receipt.get("retryable") is False
    if intact and receipt.get("key") == key and (healthy or waiting):
        return receipt
    with tempfile.TemporaryDirectory(dir=folder, prefix=f".{name}-") as work:
        pending = Path(work) / name
        pending.mkdir()
        try:
            same_media = receipt.get("key", [])[1:2] == key[1:2]
            result = build(pending, target if intact and same_media else None)
        except (OSError, RuntimeError, ValueError) as error:
            result = {"status": "failed", "notes": [str(error)]}
        preserve_partial = (intact and receipt.get("files") and receipt.get("status") == "partial"
                            and result["status"] in {"failed", "unavailable"})
        if same_media and (preserve_partial or (healthy and result["status"] not in complete_states)):
            # A failed override must not erase a usable artifact for the same media.
            return {**receipt, "last_attempt": {"key": key, "status": result["status"]},
                    "notes": [*receipt.get("notes", []), result.get("detail") or
                              "; ".join(result.get("notes", [])) or "Reprocessing failed.",
                              "Using previously saved stage artifacts."]}
        result.update(key=key, directory=name, files=_bundle_files(pending))
        write_json(pending / "stage.json", result)
        if target.exists():
            target.rename(previous)
        try:
            pending.rename(target)
        except BaseException:
            if previous.exists():
                previous.rename(target)
            raise
        if previous.exists():
            shutil.rmtree(previous)
        return result


def _merge(old, fresh):
    result = dict(old)
    for key, value in fresh.items():
        if value is not None and (value or key not in result or key == "audio_removed"):
            result[key] = value
    return result


def _media(folder, state):
    if not folder or not state:
        return None
    name = state.get("file", "")
    candidate = folder / name
    if (Path(name).name == name and candidate.is_file() and not candidate.is_symlink()
            and digest(candidate) == state.get("sha256")):
        return candidate
    return None


def process(root, args):
    code, url = source.canonical(args.url)
    locks = root / ".locks"
    locks.mkdir(exist_ok=True)
    with lock(locks / (code.lower() + ".lock")):
        return _process(root, code, url, args)


def _process(root, code, url, args):
    folder = locate(root, code)
    meta = read_json(folder / "publication.json", {}) if folder else {}
    history = read_json(folder / "statistics.json", []) if folder else []
    if folder and history and not args.stats:
        raise Choice("statistics", "Use saved statistics or fetch the latest statistics?",
                     ["saved", "refresh"], saved=history[-1], shortcode=code)
    stored = meta.get("media", {})
    media = _media(folder, stored)
    notes = []
    first_download = media is None and not args.media
    need_lookup = first_download or not history or args.stats == "refresh"
    metadata = meta.get("metadata", {})
    with tempfile.TemporaryDirectory(dir=root, prefix=".fetch-") as work:
        remote = None
        issue = None
        if need_lookup:
            try:
                remote = source.fetch(url, Path(work), args.cookies, download=first_download)
            except source.SourceError as error:
                if not media and not args.media:
                    raise
                issue = error
                notes.append(str(error))
        if remote:
            metadata = _merge(metadata, remote["metadata"])
        old_folder = folder
        folder = place(root, code, folder, metadata.get("author"))
        if media and old_folder != folder:
            media = folder / media.name
        if media is None:
            incoming = args.media or Path(remote["media"])
            details = source.probe(incoming)
            extension = incoming.suffix.lower()
            if extension not in {".mp4", ".mov", ".mkv", ".webm", ".m4v", ".avi"}:
                extension = ".video"
            media = folder / ("media" + extension)
            staged = Path(work) / ("verified" + extension)
            shutil.copyfile(incoming, staged)
            fingerprint = digest(staged)
            staged.replace(media)
            stored = dict(file=media.name, sha256=fingerprint, **details)
        if not history or args.stats == "refresh":
            values = (remote or {}).get("metrics", {})
            observation = {"observed_at": now(), "source": url,
                           "status": "retrieved" if remote else "source_unavailable",
                           "metrics": {k: values.get(k) for k in METRICS}}
            if issue:
                observation["reason"] = issue.kind
            history.append(observation)
        write_json(folder / "publication.json", {"shortcode": code, "metadata": metadata, "media": stored})
        write_json(folder / "statistics.json", history)

    media_key = stored["sha256"]
    try:
        last = read_json(folder / "manifest.json", {})
    except ValueError:
        last = {}
    if not isinstance(last, dict):
        last = {}
    saved_settings = last.get("settings", {})
    # Initial packets stored the user's choices in the independent stage keys.
    old_visual = last.get("visual", {}).get("key", [])
    old_speech = last.get("speech", {}).get("key", [])
    legacy_language = old_visual[2] if old_visual[:1] == [1] and len(old_visual) > 2 else None
    legacy_model = old_speech[2] if old_speech[:1] == [1] and len(old_speech) > 2 else None
    languages = args.ocr_language or saved_settings.get("ocr_language") or legacy_language or "auto"
    model = args.model or saved_settings.get("model") or legacy_model or DEFAULT_MODEL
    visuals = stage(folder, "visual", [2, media_key, visual_key(languages)], {"complete"},
                    lambda out, prev: visual(media, out, stored["duration"], languages, previous=prev))
    removed = bool(metadata.get("audio_removed"))
    model_version = DEFAULT_REVISION if model == DEFAULT_MODEL else None
    if Path(model).expanduser().is_dir():
        model_version = [[p.name, p.stat().st_size, p.stat().st_mtime_ns]
                         for p in sorted(Path(model).expanduser().glob("*"))
                         if p.is_file() and p.suffix in {".json", ".safetensors", ".model"}]
    speech = stage(folder, "speech", [2, media_key, model, model_version, removed], SPEECH_DONE,
                   lambda out, prev: transcribe(media, out, model, stored["has_audio"], removed))
    partial = visuals["status"] != "complete" or speech["status"] not in SPEECH_DONE
    partial = partial or "last_attempt" in visuals or "last_attempt" in speech
    if history[-1]["status"] != "retrieved":
        partial = True
        if not notes:
            notes.append("The last statistics request could not retrieve publication metadata.")
    if not metadata.get("author"):
        notes.append("The author is unavailable. A successful metadata refresh can resolve the folder.")
    if removed:
        notes.append("Instagram explicitly reported that audio was removed.")
    manifest = {"schema_version": 1, "shortcode": code, "source_url": url,
                "status": "partial" if partial else "complete", "updated_at": now(),
                "metadata": metadata, "media": stored, "statistics": "statistics.json",
                "settings": {"ocr_language": languages, "model": model},
                "visual": visuals, "speech": speech, "notes": notes}
    write_json(folder / "manifest.json", manifest)
    write_text(folder / "index.md", card(manifest, history))
    return {"status": manifest["status"], "shortcode": code, "card": str(folder / "index.md"),
            "manifest": str(folder / "manifest.json"), "speech": speech["status"], "visual": visuals["status"],
            "statistics_status": history[-1].get("reason") or history[-1]["status"]}
