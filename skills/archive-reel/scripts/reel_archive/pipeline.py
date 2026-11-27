"""Build or resume one Reel packet within a selected archive."""

import hashlib
import shutil
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from . import source
from .archive import Choice, locate, lock, place, read_json, write_json, write_text
from .report import card
from .speech import transcribe
from .visual import visual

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
    receipt = read_json(target / "stage.json", {})
    if (receipt.get("key") == key and receipt.get("status") in complete_states
            and receipt.get("files") == _bundle_files(target)):
        return receipt
    with tempfile.TemporaryDirectory(dir=folder, prefix=f".{name}-") as work:
        pending = Path(work) / name
        pending.mkdir()
        try:
            result = build(pending)
        except (OSError, RuntimeError, ValueError) as error:
            result = {"status": "failed", "notes": [str(error)]}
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
    with lock(locks / (code + ".lock")):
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
        write_json(folder / "publication.json", {"metadata": metadata, "media": stored})
        write_json(folder / "statistics.json", history)

    media_key = stored["sha256"]
    visuals = stage(folder, "visual", [1, media_key, args.ocr_language], {"complete"},
                    lambda out: visual(media, out, stored["duration"], args.ocr_language))
    removed = bool(metadata.get("audio_removed"))
    speech = stage(folder, "speech", [1, media_key, args.model, removed], SPEECH_DONE,
                   lambda out: transcribe(media, out, args.model, stored["has_audio"], removed))
    partial = visuals["status"] != "complete" or speech["status"] not in SPEECH_DONE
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
                "visual": visuals, "speech": speech, "notes": notes}
    write_json(folder / "manifest.json", manifest)
    write_text(folder / "index.md", card(manifest, history))
    return {"status": manifest["status"], "shortcode": code, "card": str(folder / "index.md"),
            "manifest": str(folder / "manifest.json"), "speech": speech["status"], "visual": visuals["status"]}
