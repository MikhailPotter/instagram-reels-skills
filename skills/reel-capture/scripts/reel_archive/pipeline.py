"""Build or resume one Reel packet within a selected archive."""

import shutil
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from . import source
from .archive import Choice, locate, lock, place, read_json, write_json, write_text
from .report import card, saved_statistics
from .stages import digest, stage
from .speech import DEFAULT_MODEL, DEFAULT_REVISION, transcribe
from .visual import visual, visual_key

METRICS = ("views", "plays", "likes", "comments", "shares", "reposts", "saves")
SPEECH_DONE = {"complete", "no_audio_track", "no_speech_detected", "audio_removed_by_instagram"}


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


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


def process(root, args, identity=None):
    code, url = identity or source.canonical(args.url)
    locks = root / ".locks"
    locks.mkdir(exist_ok=True)
    with lock(locks / (code.lower() + ".lock")):
        return _process(root, code, url, args)


def _process(root, code, request_url, args):
    url = source.reel_url(code)
    folder = locate(root, code)
    meta = read_json(folder / "publication.json", {}) if folder else {}
    history = read_json(folder / "statistics.json", []) if folder else []
    if folder:
        old_code = folder.name.split("~", 1)[0]
        if old_code != code:
            for item in history:
                if item.get("source") == source.reel_url(old_code):
                    item["source"] = url
    if folder and history and not args.stats:
        context = {"saved": saved_statistics(history), "shortcode": code}
        if history[-1]["status"] != "retrieved":
            context["last_attempt"] = history[-1]
        raise Choice("statistics", "Use saved statistics or fetch the latest statistics?",
                     ["saved", "refresh"], **context)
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
                remote = source.fetch(request_url, Path(work), args.cookies, download=first_download)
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
        elif stored.get("probe_revision") != source.PROBE_REVISION:
            try:
                stored = {**stored, **source.probe(media)}
            except source.SourceError as error:
                notes.append(f"Using saved media timing. {error}")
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
    visual_settings = [2, media_key, visual_key(languages)]
    duration = stored["duration"]
    # Older stage keys omitted duration. Reuse them if the old playback length agrees.
    compatible = None
    if (last.get("media", {}).get("duration") == duration and old_visual[:2] == visual_settings[:2]
            and len(old_visual) == 3 and isinstance(old_visual[2], dict)):
        old_config = old_visual[2].copy()
        if old_config.get("revision") == 3 and last["visual"].get("status") == "complete":
            # Version four changes recovery only. A finished v3 bundle remains usable.
            old_config["revision"] = 4
        if old_config == visual_settings[2]:
            compatible = old_visual
    visuals = stage(folder, "visual", [*visual_settings, duration], {"complete"},
                    lambda out, prev: visual(media, out, duration, languages, previous=prev),
                    fallback=last.get("visual"), equivalent_key=compatible)
    removed = bool(metadata.get("audio_removed"))
    model_version = DEFAULT_REVISION if model == DEFAULT_MODEL else None
    if Path(model).expanduser().is_dir():
        model_version = [[p.name, p.stat().st_size, p.stat().st_mtime_ns]
                         for p in sorted(Path(model).expanduser().glob("*"))
                         if p.is_file() and p.suffix in {".json", ".safetensors", ".model"}]
    speech = stage(folder, "speech", [2, media_key, model, model_version, removed], SPEECH_DONE,
                   lambda out, prev: transcribe(media, out, model, stored["has_audio"], removed),
                   fallback=last.get("speech"))
    partial = visuals["status"] != "complete" or speech["status"] not in SPEECH_DONE
    partial = partial or "last_attempt" in visuals or "last_attempt" in speech
    measurement = history[-1] if args.stats == "refresh" else saved_statistics(history)
    if measurement["status"] != "retrieved":
        partial = True
        if not notes:
            notes.append("A statistics observation is unavailable.")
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
            "statistics_status": measurement.get("reason") or measurement["status"]}
