"""Inspect one Reel, prepare a scoped analysis, or publish its versioned report."""
import argparse
import json
import math
import os
import re
import secrets
import sys
from datetime import datetime, timezone
from pathlib import Path

from analyze import timed_sources

# The suite installer places companion skills in sibling directories.
capture_scripts = Path(os.environ.get("REELS_CAPTURE_SCRIPTS") or
                       Path(__file__).resolve().parents[2] / "reel-capture" / "scripts")
if not (capture_scripts / "reel_archive/archive.py").is_file():
    raise SystemExit("Install reel-capture alongside this skill or set REELS_CAPTURE_SCRIPTS.")
sys.path.insert(0, str(capture_scripts))

from reel_archive.archive import Choice, locate, lock, read_json, select_archive, write_json, write_text
from reel_archive.report import plain, timestamp
from reel_archive.source import SourceError, canonical
from reel_archive.stages import digest

SOURCES = {
    "hook": {"media", "speech", "captions", "ocr", "frames"},
    "structure": {"media", "speech", "captions"},
    "delivery": {"media", "speech"},
    "visuals": {"media", "frames"},
    "screen-text": {"media", "captions", "ocr", "frames"},
    "sound": {"media"},
    "custom": {"media", "speech", "captions", "ocr", "frames"},
}
DEPTHS = ("brief", "detailed", "annotated")
HEADER = "<!-- reel-analysis "


def source_files(folder, manifest):
    media, visual, speech = (manifest.get(k, {}) for k in ("media", "visual", "speech"))

    def path(prefix, name):
        if name:
            item = folder / prefix / name
            if item.resolve().is_relative_to(folder) and item.is_file():
                return str(item)
        return None

    files = {"statistics": path("", "statistics.json"), "publication": path("", "publication.json"),
             "media": path("", media.get("file")), "speech": path("speech", speech.get("path")),
             "captions": path("visual", visual.get("screen_captions")),
             "ocr": path("visual", visual.get("on_screen_text")),
             "frames": [p for f in visual.get("frames", [])
                        if (p := path("visual", f["file"]))]}
    return files


def hashes(files):
    result = {}
    for key, value in files.items():
        if isinstance(value, list):
            result[key] = [digest(Path(p)) for p in value]
        else:
            result[key] = digest(Path(value)) if value else None
    return result


def scoped_files(files, frame_times, interval):
    return {**files, "frames": [path for path in files["frames"]
                                if interval[0] <= frame_times[path] < interval[1]]}


def capture_state(folder, manifest, files, fingerprints, interval=None):
    changes, provenance = {}, {}
    media_hash = fingerprints.get("media")
    if manifest["media"].get("sha256"):
        provenance["media"] = {"expected_hash": manifest["media"]["sha256"]}
        if manifest["media"]["sha256"] != media_hash:
            changes["media"] = "Media missing or changed since capture."
    for key, stage, field in (("speech", "speech", "path"), ("captions", "visual", "screen_captions"),
                              ("ocr", "visual", "on_screen_text"), ("frames", "visual", "frames")):
        if key not in files:
            continue
        record = manifest.get(stage, {})
        stage_key = record.get("key", [])
        if key == "frames":
            available = {Path(path).relative_to(folder / stage).as_posix(): checksum
                         for path, checksum in zip(files[key], fingerprints[key])}
            expected_frames = [f["file"] for f in record.get("frames", [])
                               if interval is None or interval[0] <= f["time"] < interval[1]]
            entries = [(name, available.get(name)) for name in expected_frames]
        else:
            entries = [(record[field], fingerprints[key])] if record.get(field) else []
        if entries and len(stage_key) > 1:
            provenance[key] = {"source_media": stage_key[1]}
            if stage_key[1] != media_hash:
                changes[key] = "Generated from a different version of the media."
        for name, checksum in entries:
            expected = record.get("files", {}).get(name)
            missing_frame = key == "frames" and checksum is None
            if missing_frame:
                changes[key] = "One or more archived frames are missing."
                provenance.setdefault(key, {}).setdefault("missing_frames", []).append(name)
            if expected:
                provenance.setdefault(key, {}).setdefault("expected_hashes", {})[name] = expected
                if expected != checksum and not missing_frame:
                    changes[key] = "Missing or changed since capture."
    return changes, provenance


def capture_differences(record, warnings, provenance):
    previous = record.get("capture_provenance")
    if previous is not None:
        return sorted(k for k in previous.keys() | provenance.keys() if previous.get(k) != provenance.get(k)), []
    # Earlier runs stored only the warning text. Equal warnings cannot identify an accepted mismatch.
    accepted = record.get("capture_changes", {})
    changed = sorted(k for k in accepted.keys() | warnings.keys() if accepted.get(k) != warnings.get(k))
    return changed, sorted(k for k in warnings if k not in changed)


def availability_changes(record, current):
    previous = record.get("availability", {})
    keys = []
    if set(record["directions"]) & {"hook", "sound", "delivery", "structure", "custom"}:
        keys.extend(("has_audio", "audio_removed_by_instagram"))
    if "speech" in record["hashes"]:
        keys.append("speech")
    if set(record["hashes"]) & {"ocr", "captions"}:
        keys.append("screen_text")
    return [key if key not in ("speech", "screen_text") else key + "_status"
            for key in keys if key in previous and previous[key] != current[key]]


def reused_changes(directory, sections, file_hashes):
    changed = []
    for section in sections:
        name = section["file"]
        if not re.fullmatch(r"[^/:\\]+\.md", name):
            raise ValueError("Invalid reused report name.")
        if name not in file_hashes:
            path = directory / name
            try:
                file_hashes[name] = digest(path) if path.is_file() and not path.is_symlink() else None
            except OSError:
                file_hashes[name] = None
        if file_hashes[name] != section["sha256"] and name not in changed:
            changed.append(name)
    return changed


def history(directory, files, fingerprints, frame_times, availability, manifest):
    reports = []
    reused_hashes = {}
    for file in sorted(directory.glob("*.md")):
        if file.is_symlink():
            continue
        record = {"file": file.name}
        with file.open(encoding="utf-8") as stream:
            line = stream.readline()
        if line.startswith(HEADER) and line.rstrip().endswith(" -->"):
            try:
                meta = json.loads(line.rstrip()[len(HEADER):-4])
                current = dict(fingerprints)
                start, end = meta["range"]
                current["frames"] = [value for stamp, value in zip(frame_times.values(), current["frames"])
                                     if start <= stamp < end]
                record.update({key: meta[key] for key in ("created", "question", "directions", "range", "executor", "language")})
                record["changed_sources"] = [key for key, value in meta["hashes"].items()
                                             if current.get(key) != value]
                scoped = scoped_files(files, frame_times, (start, end))
                selected = {key: scoped[key] for key in meta["hashes"]}
                warnings, provenance = capture_state(directory.parent, manifest, selected, current, (start, end))
                changed, unverified = capture_differences(meta, warnings, provenance)
                record["changed_sources"].extend(key for key in changed if key not in record["changed_sources"])
                record["changed_sources"].extend(availability_changes(meta, availability))
                dependencies = reused_changes(directory, meta.get("reused", []), reused_hashes)
                record["changed_sources"].extend("reused:" + name for name in dependencies)
                if "frames" in meta["hashes"]:
                    stamps = [t for t in frame_times.values() if start <= t < end]
                    if "frame_times" in meta and meta["frame_times"] != stamps:
                        record["changed_sources"].append("frame_times")
                    elif "frame_times" not in meta and meta["hashes"]["frames"]:
                        unverified.append("frame_times")
                if unverified:
                    record["unverified_sources"] = unverified
            except (KeyError, ValueError, TypeError):
                record["metadata_status"] = "unreadable"
        reports.append(record)
    return reports


def previous_sections(directory, selectors):
    sections = []
    for selector in selectors:
        match = re.fullmatch(r"([^/:\\]+\.md):(\d+)-(\d+)", selector)
        if not match:
            raise ValueError("Specify the approved excerpt as REPORT.md:FIRST-LAST (one-based lines).")
        name, first, last = match.groups()
        file = directory / name
        if file.is_symlink() or not file.is_file():
            raise ValueError("Choose an existing report from this Reel.")
        lines = file.read_text().splitlines()
        if not 1 <= int(first) <= int(last) <= len(lines) or (lines[0].startswith(HEADER) and int(first) == 1):
            raise ValueError("Choose lines inside the report body.")
        sections.append({"file": name, "lines": [int(first), int(last)], "sha256": digest(file)})
    return sections


def directions(values):
    selected = {}
    for value in values:
        name, _, depth = value.partition("=")
        if name not in SOURCES or depth not in DEPTHS:
            raise ValueError("Use DIRECTION=brief, DIRECTION=detailed or DIRECTION=annotated.")
        selected[name] = depth
    return selected


def run(args):
    code, _ = canonical(args.url)
    root = select_archive(args.project, args.scope, args.name)
    locks = root / ".locks"
    locks.mkdir(exist_ok=True)
    with lock(locks / (code.lower() + ".lock")):
        folder = locate(root, code)
        if not folder or not (folder / "manifest.json").is_file():
            return {"status": "capture_required", "url": args.url}
        manifest = read_json(folder / "manifest.json")
        files = source_files(folder, manifest)
        directory = folder / "analysis"
        if directory.is_symlink():
            raise ValueError("Analysis must be inside the Reel directory.")
        duration = manifest["media"]["duration"]
        frame_times = {str(folder / "visual" / f["file"]): f["time"]
                       for f in manifest.get("visual", {}).get("frames", [])}
        frame_times = {path: frame_times[path] for path in files["frames"]}
        availability = {"has_audio": manifest["media"].get("has_audio"),
                        "audio_removed_by_instagram": bool(manifest.get("metadata", {}).get("audio_removed")),
                        "speech": manifest.get("speech", {}).get("status"),
                        "screen_text": manifest.get("visual", {}).get("screen_status")}
        if args.command == "inspect":
            result = {"status": "ready", "duration": duration, "files": files,
                      "has_audio": manifest["media"].get("has_audio"),
                      "speech_status": manifest.get("speech", {}).get("status"),
                      "visual_status": manifest.get("visual", {}).get("status")}
            fingerprints = hashes(files)
            result["capture_changes"], _ = capture_state(folder, manifest, files, fingerprints)
            result["frame_times"] = frame_times
            if not args.fresh:
                result["reports"] = history(directory, files, fingerprints, frame_times, availability, manifest)
            return result

        if args.command == "prepare":
            selected = directions(args.direction)
            start, end = args.start, duration if args.end is None else args.end
            if not all(map(math.isfinite, (start, end))) or not 0 <= start < end <= duration:
                raise ValueError(f"Choose an interval within 0–{duration} seconds.")
            keys = set(args.include).union(*(SOURCES[name] for name in selected))
            scoped = scoped_files(files, frame_times, (start, end))
            sources = {key: scoped[key] for key in sorted(keys)}
            fingerprints = hashes(sources)
            changes, provenance = capture_state(folder, manifest, sources, fingerprints, (start, end))
            if changes and not args.accept_changed:
                raise Choice("changed_sources", "Some inputs differ from the capture record. How should we proceed?",
                             ["use current files", "repair with Reel Capture"], changes=changes)
            job = dict(shortcode=code, archive=str(root), question=args.question, availability=availability,
                       directions=selected, language=args.language, executor=args.executor,
                       range=[start, end], files=sources, hashes=fingerprints, capture_changes=changes,
                       capture_provenance=provenance,
                       frame_times={p: frame_times[p] for p in sources.get("frames", [])},
                       has_audio=manifest["media"].get("has_audio"), reused=previous_sections(directory, args.reused))
            if args.executor == "agent" and (start > 0 or end < duration):
                job["timed_sources"] = timed_sources(sources, start, end)
                job["files"] = {k: v for k, v in sources.items() if k not in ("speech", "captions", "ocr")}
            write_json(args.job, job)
            return {"status": "prepared", "job": str(args.job)}
        job = read_json(args.job)
        if job["shortcode"] != code or job["archive"] != str(root):
            raise ValueError("The prepared task belongs to another Reel or archive.")
        files = scoped_files(files, frame_times, job["range"])
        if changed_reports := reused_changes(directory, job.get("reused", []), {}):
            raise ValueError("The selected previous report changed or is missing. Confirm reuse again: "
                             + ", ".join(changed_reports))
        sources = {key: files[key] for key in job["hashes"]}
        fingerprints = hashes(sources)
        if job["hashes"] != fingerprints:
            raise ValueError("Source files changed during analysis. Inspect changes and ask how to proceed.")
        warnings, provenance = capture_state(folder, manifest, sources, fingerprints, job["range"])
        changed, unverified = capture_differences(job, warnings, provenance)
        if changed or unverified:
            raise ValueError("Capture provenance changed or could not be verified for "
                             + ", ".join(changed + unverified) + ". Inspect and prepare the analysis again.")
        if changes := availability_changes(job, availability):
            raise ValueError("Source availability changed during analysis: " + ", ".join(changes) + ". Inspect again.")
        stamps = [frame_times[p] for p in files["frames"]] if "frames" in job["hashes"] else []
        if stamps != list(job.get("frame_times", {}).values()):
            raise ValueError("Frame timing changed or could not be verified. Inspect and prepare the analysis again.")
        body = args.body.read_text(encoding="utf-8").strip()
        if not body:
            raise ValueError("The analysis is empty.")
        meta = {k: v for k, v in job.items() if k not in ("files", "archive", "frame_times", "timed_sources")}
        if "frames" in job["hashes"]:
            meta["frame_times"] = stamps
        now = datetime.now(timezone.utc)
        meta["created"] = now.isoformat()
        directory.mkdir(exist_ok=True)
        report = directory / (now.strftime("%Y%m%dT%H%M%SZ-") + secrets.token_hex(6) + ".md")
        header = json.dumps(meta, ensure_ascii=False).replace("<", "\\u003c").replace(">", "\\u003e")
        start, end = job["range"]
        byline = f"{now:%Y-%m-%d %H:%M UTC} · {timestamp(start)}–{timestamp(end)}"
        write_text(report, f"{HEADER}{header} -->\n\n{byline}\n\n> {plain(job['question'])}\n\n{body}\n")

        return {"status": "complete", "report": str(report)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", required=True, type=Path)
    parser.add_argument("--url", required=True)
    parser.add_argument("--scope", choices=("project", "shared"))
    parser.add_argument("--name")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("inspect").add_argument("--fresh", action="store_true")
    prepare = sub.add_parser("prepare")
    prepare.add_argument("--question", required=True)
    prepare.add_argument("--language", required=True)
    prepare.add_argument("--direction", action="append", required=True)
    prepare.add_argument("--executor", required=True, choices=("local", "agent"))
    prepare.add_argument("--include", choices=("statistics", "publication"), action="append", default=[])
    prepare.add_argument("--start", type=float, default=0)
    prepare.add_argument("--end", type=float)
    prepare.add_argument("--accept-changed", action="store_true")
    prepare.add_argument("--reused", action="append", default=[])
    save = sub.add_parser("save")
    for cmd in (save, prepare):
        cmd.add_argument("--job", type=Path, required=True)
    save.add_argument("--body", type=Path, required=True)
    try:
        result = run(parser.parse_args())
    except Choice as choice:
        print(json.dumps(choice.receipt))
        raise SystemExit(3)
    except (SourceError, OSError, ValueError) as error:
        parser.exit(1, f"{error}\n")
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
