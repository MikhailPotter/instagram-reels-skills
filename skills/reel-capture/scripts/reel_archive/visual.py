"""Local, presentation-time-based visual evidence extraction for one Reel."""

from __future__ import annotations

import collections
import csv
import hashlib
import io
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import unicodedata

SAMPLE_SECONDS = 0.2
THUMB_SIZE = 32
VISUAL_REVISION = 4
SAMPLE_REVISION = 1
OCR_REVISION = 1
CACHE_DIR = "ocr-recovery"


def _run(args):
    try:
        result = subprocess.run(args, capture_output=True, text=True, encoding="utf-8",
                                errors="replace", env={**os.environ, "OMP_THREAD_LIMIT": "1"})
    except FileNotFoundError as exc:
        raise RuntimeError(f"{args[0]} is required for visual processing.") from exc
    if result.returncode:
        message = result.stderr.strip()[-1000:]
        raise RuntimeError(f"{args[0]} failed. {message}")
    return result.stdout


def _extract(media, work):
    # Counting decoded frames handles VFR files and containers with no nb_frames field.
    count = _run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-count_frames",
                  "-show_entries", "stream=nb_read_frames", "-of", "json", str(media)])
    try:
        last = int(json.loads(count)["streams"][0]["nb_read_frames"]) - 1
    except (ValueError, KeyError, IndexError) as exc:
        raise RuntimeError("Could not determine the number of decoded video frames.") from exc
    if last < 0:
        raise RuntimeError("The media contains no decoded video frames.")

    # Anchor the grid to playback time. A cut just before a grid boundary
    # adds evidence without shifting the remaining samples.
    sampling = (f"select='eq(n,0)+eq(n,{last})+"
                f"gt(floor(t/{SAMPLE_SECONDS}+0.000001),floor(prev_t/{SAMPLE_SECONDS}+0.000001))+"
                "gt(scene,0.32)'")
    filters = (f"[0:v:0]{sampling},split[large][small];"
               "[large]scale=w='min(1440,iw)':h='min(1440,ih)':"
               "force_original_aspect_ratio=decrease:force_divisible_by=2[image];"
               f"[small]scale={THUMB_SIZE}:{THUMB_SIZE}:flags=area,format=rgb24[signature]")
    # A millisecond presentation timestamp is the filename on both branches.
    cmd = ["ffmpeg", "-nostdin", "-v", "error", "-i", str(media), "-filter_complex", filters]
    for stream, codec, suffix in (("image", "mjpeg", "jpg"), ("signature", "ppm", "ppm")):
        cmd += ["-map", f"[{stream}]", "-c:v", codec, "-threads", "1", "-fps_mode", "passthrough",
                "-enc_time_base", "1:1000", "-frame_pts", "1"]
        if codec == "mjpeg":
            cmd += ["-q:v", "2"]
        cmd.append(str(work / f"%012d.{suffix}"))
    _run(cmd)
    samples = sorted(work.glob("*.jpg"))
    if not samples:
        raise RuntimeError("FFmpeg produced no visual samples.")
    return samples


def _language_settings(requested):
    automatic = requested.strip().lower() == "auto"
    codes = list(dict.fromkeys(x.strip() for x in requested.split("+") if x.strip())) or ["eng"]
    key = {"revision": VISUAL_REVISION, "requested": "auto" if automatic else "+".join(codes),
           "languages": "", "readiness": "unavailable"}
    if not shutil.which("tesseract"):
        return key, ["Tesseract is unavailable. Install it and retry visual processing for OCR."]
    try:
        version = _run(["tesseract", "--version"]).splitlines()
        key["engine_version"] = version[0] if version else "unknown"
        available = {s.strip() for s in _run(["tesseract", "--list-langs"]).splitlines()[1:]
                     if s.strip()}
    except RuntimeError as exc:
        return key, [str(exc)]
    if automatic:
        usable = available - {"osd", "equ", "snum"}
        key["installed"] = sorted(usable)
        # Cap automatic OCR to keep recognition practical on systems with many packs.
        codes = sorted(usable, key=lambda code: (code not in ("eng", "rus"), code))[:3]
        if not codes:
            return key, ["No Tesseract text language is installed. Install language data and retry."]
    selected = [code for code in codes if code in available]
    missing = [code for code in codes if code not in available]
    key["languages"] = "+".join(selected)
    if missing:
        key["readiness"] = "partial" if selected else "unavailable"
        return key, [f"Tesseract language data unavailable for {', '.join(missing)}. "
                     "Install the missing data and retry visual processing."]
    key["readiness"] = "ready"
    return key, []


def visual_key(languages: str) -> dict:
    """Return current OCR readiness, selected language packs and processing revision."""
    return _language_settings(languages)[0]


def _ocr(path, languages):
    data = _run(["tesseract", str(path), "stdout", "-l", languages, "--psm", "11", "tsv"])
    groups = collections.defaultdict(list)
    width = height = 0
    for row in csv.DictReader(io.StringIO(data), delimiter="\t", quoting=csv.QUOTE_NONE):
        if row["level"] == "1":
            width, height = int(row["width"]), int(row["height"])
        if row["level"] == "5" and row["text"].strip() and float(row["conf"]) >= 35:
            key = row["block_num"], row["par_num"], row["line_num"]
            groups[key].append(row)
    lines = []
    for words in groups.values():
        boxes = [(int(w["left"]), int(w["top"]), int(w["width"]), int(w["height"])) for w in words]
        x1, y1 = min(b[0] for b in boxes), min(b[1] for b in boxes)
        x2 = max(b[0] + b[2] for b in boxes)
        y2 = max(b[1] + b[3] for b in boxes)
        confidence = round(sum(float(w["conf"]) for w in words) / len(words), 1)
        bbox = [round(v, 4) for v in (x1 / width, y1 / height, x2 / width, y2 / height)]
        lines.append(dict(text=" ".join(w["text"].strip() for w in words), bbox=bbox,
                          confidence=confidence))
    return lines


def _center(line):
    left, top, right, bottom = line["bbox"]
    return ((left + right) / 2, (top + bottom) / 2)


def _key(text):
    return " ".join(unicodedata.normalize("NFKC", text).casefold().split())


def _extend(active, observed, stamp, segments):
    # Pair equal strings by geometry as one UI label can occur twice.
    remaining = list(active)
    next_active = []
    for current in observed:
        x, y = _center(current)
        matches = []
        for i, old in enumerate(remaining):
            ox, oy = _center(old)
            if _key(old["text"]) == _key(current["text"]) and abs(x-ox) < 0.12 and abs(y-oy) < 0.045:
                matches.append((abs(x-ox) + abs(y-oy), i))
        if matches:
            _, index = min(matches)
            segment = remaining.pop(index)
            if current["confidence"] > segment["confidence"]:
                segment.update(current)
        else:
            segment = dict(current, start=stamp)
            segments.append(segment)
        next_active.append(segment)
    for old in remaining:
        old["end"] = stamp
    return next_active


def _classify(segments):
    # Text amount, anchoring, and temporal replacement help separate subtitles
    # from prices, static buttons and other interface labels.
    recently_ended = collections.deque()
    candidates = []
    ui_words = {"like", "share", "subscribe", "follow", "comment", "comments", "save",
                "add to cart", "shop now", "buy now", "learn more"}
    for line in segments:
        text = line["text"]
        x, y = _center(line)
        height = line["bbox"][3] - line["bbox"][1]
        # Tiny moving interface labels frequently occupy the subtitle band in
        # screen recordings. Keep them in the OCR evidence, outside the SRT.
        if (height < 0.021 or line["confidence"] < 67 or
                not 0.35 <= y <= 0.92 or not 0.25 <= x <= 0.75 or
                not any(c.isalpha() for c in text) or re.search(r"[@#€£¥$₽₹]|https?://", text) or
                _key(text) in ui_words):
            continue
        # A short lower-centered phrase can stand alone throughout a short Reel.
        if y >= 0.57 and abs(x-0.5) <= 0.17 and len(text.split()) >= 3:
            line["kind"] = "screen_caption"
        candidates.append(line)
    ended = iter(sorted(candidates, key=lambda s: s["end"]))
    following = next(ended, None)
    for line in candidates:
        start = line["start"]
        while following is not None and following["end"] <= start:
            recently_ended.append(following)
            following = next(ended, None)
        while recently_ended and recently_ended[0]["end"] < start-0.35:
            recently_ended.popleft()
        x, y = _center(line)
        for old in recently_ended:
            ox, oy = _center(old)
            if (abs(x-ox) <= 0.14 and abs(y-oy) <= 0.037 and
                    _key(old["text"]) != _key(line["text"])):
                old["kind"] = line["kind"] = "screen_caption"
    for line in segments:
        line.setdefault("kind", "other_text")


def _srt_time(seconds):
    value = round(1000 * seconds)
    hours, value = divmod(value, 3600000)
    minutes, value = divmod(value, 60000)
    secs, millis = divmod(value, 1000)
    return f"{hours:02}:{minutes:02}:{secs:02},{millis:03}"


def _caption_srt(segments):
    events = collections.defaultdict(list)
    for i, line in enumerate(segments):
        if line["kind"] == "screen_caption":
            events[line["start"]].append((i, True))
            events[line["end"]].append((i, False))
    active = set()
    cues = []
    prev = 0
    for now, changes in sorted(events.items()):
        if active and prev < now:
            lines = sorted((segments[i] for i in active), key=lambda s: (s["bbox"][1], s["bbox"][0]))
            text = "\n".join(s["text"] for s in lines)
            if cues and cues[-1][2] == text and cues[-1][1] == prev:
                cues[-1] = cues[-1][0], now, text
            else:
                cues.append((prev, now, text))
        for i, visible in changes:
            if visible:
                active.add(i)
            else:
                active.discard(i)
        prev = now
    return "".join(f"{i}\n{_srt_time(a)} --> {_srt_time(b)}\n{text}\n\n"
                   for i, (a, b, text) in enumerate(cues, 1))


def _change(first, second):
    # Global mean color change and the largest mean across 8x8-pixel tiles
    # on a 32x32 thumbnail. A demonstrated result may occupy just one tile.
    sums = [0] * 16
    for i, (a, b) in enumerate(zip(first, second)):
        y, x = divmod(i // 3, THUMB_SIZE)
        sums[(y//8)*4 + x//8] += abs(a-b)
    return sum(sums) / (len(second) * 255), max(sums) / (8*8*3*255)


def _select(samples, segments):
    changes = {}
    for line in segments:
        height = line["bbox"][3] - line["bbox"][1]
        text = line["text"]
        if (line["kind"] == "other_text" and height >= 0.017 and line["confidence"] >= 70
                and any(c.isalnum() for c in text)):
            # A short price, time or score can matter even within a steady shot.
            weight = 2 + min(height * 12, 1) + (1 if any(c.isdigit() for c in text) else 0)
            changes[line["start"]] = max(changes.get(line["start"], 0), weight)
    selected = []
    previous = anchor = None
    anchor_time = 0
    previous_was_stable = True
    for i, path in enumerate(samples):
        stamp = int(path.stem)/1000
        rgb = path.with_suffix(".ppm").read_bytes()[-THUMB_SIZE*THUMB_SIZE*3:]
        reasons = []
        if i == 0:
            reasons.append("Opening frame")
        if previous is not None:
            global_delta, local_delta = _change(previous, rgb)
            if global_delta >= 0.25:
                reasons.append("Scene change")
            elif previous_was_stable and local_delta >= 0.23:
                reasons.append("Within-shot visual change")
            elif stamp-anchor_time >= 0.8:
                mean, local = _change(anchor, rgb)
                if mean >= 0.10 or local >= 0.23:
                    reasons.append("Within-shot visual change")
            previous_was_stable = global_delta < 0.035 and local_delta < 0.12
            if stamp in changes:
                reasons.append("On-screen text changed")
        if i == len(samples)-1:
            reasons.append("Ending frame")
        if reasons:
            selected.append((stamp, path, ". ".join(reasons)))
            anchor, anchor_time = rgb, stamp
        previous = rgb
    duration = selected[-1][0] - selected[0][0]
    limit = min(48, max(12, math.ceil(duration / 2) + 8))
    if len(selected) <= limit or duration <= 0:
        return selected
    # Allocate the card's frame budget across the whole video. The OCR and
    # subtitle timelines retain their original sampling density.
    slots = {}
    for frame in selected[1:-1]:
        stamp, _, reason = frame
        slot = min(limit-3, int((stamp-selected[0][0])/duration*(limit-2)))
        strength = (5 if "Scene change" in reason else 0) + changes.get(stamp, 0)
        if "Within-shot visual change" in reason:
            strength += 1
        middle = selected[0][0] + (slot+0.5)*duration/(limit-2)
        priority = (strength, -abs(stamp-middle))
        if slot not in slots or slots[slot][0] < priority:
            slots[slot] = (priority, frame)
    return [selected[0], *(slots[i][1] for i in sorted(slots)), selected[-1]]


def _sheet_indices(count):
    size = min(36, count)
    return [round(i * (count-1) / max(1, size-1)) for i in range(size)]


def _sheet(out, selected, work, indices):
    size = len(indices)
    for num, idx in enumerate(indices, 1):
        shutil.copyfile(selected[idx][1], work / f"tile-{num:03d}.jpg")
    cols = min(6, math.ceil(math.sqrt(size)))
    rows = math.ceil(size/cols)
    filters = ("scale=180:240:force_original_aspect_ratio=decrease,"
               f"pad=180:240:(ow-iw)/2:(oh-ih)/2,tile={cols}x{rows}:padding=3")
    _run(["ffmpeg", "-nostdin", "-v", "error", "-framerate", "1", "-i", str(work/"tile-%03d.jpg"),
          "-vf", filters, "-frames:v", "1", "-q:v", "3", "-update", "1", str(out/"contact-sheet.jpg")])


def _digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _load_recovery(previous, media_hash):
    if previous is None or previous.is_symlink():
        return {}
    try:
        cache_path = previous/CACHE_DIR/"cache.json"
        receipt_path = previous/"stage.json"
        if cache_path.is_symlink() or cache_path.parent.is_symlink() or receipt_path.is_symlink():
            return {}
        if receipt_path.is_file():
            receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
            expected = receipt["files"][f"{CACHE_DIR}/cache.json"]
            if _digest(cache_path) != expected:
                return {}
        cache = json.loads(cache_path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError, KeyError):
        return {}
    if (not isinstance(cache, dict) or cache.get("media_sha256") != media_hash
            or cache.get("sampling_revision") != SAMPLE_REVISION):
        return {}
    return cache


def _cached_samples(previous, cache):
    """Use only a complete, intact set of original presentation-time samples."""
    records = cache.get("samples")
    if not isinstance(records, dict) or not records:
        return []
    parent = previous/CACHE_DIR/"samples"
    if parent.is_symlink():
        return []
    samples = []
    try:
        for name in sorted(records, key=int):
            if not re.fullmatch(r"-?\d{1,18}", name):
                return []
            path = parent/(name + ".jpg")
            signature = path.with_suffix(".ppm")
            if (path.is_symlink() or signature.is_symlink() or records[name]["image"] != _digest(path)
                    or records[name]["signature"] != _digest(signature)):
                return []
            samples.append(path)
    except (OSError, ValueError, KeyError, TypeError):
        return []
    return samples


def _recognize(samples, records, settings, cache):
    lang = settings["languages"]
    key = [OCR_REVISION, settings.get("engine_version"), lang]
    # Older recovery files recorded one configuration for all successful images.
    saved = cache.get("readings")
    if saved is None:
        saved = {digest: {"key": cache["recognition_key"], "lines": lines}
                 for digest, lines in cache.get("recognized", {}).items()}
    readings = {}
    failures = 0
    retained = collections.defaultdict(list)
    for path in samples:
        digest = records[path.stem]["image"]
        if digest not in readings:
            reading = saved.get(digest)
            if lang and (reading is None or reading["key"] != key):
                try:
                    lines = _ocr(path, lang)
                except RuntimeError:
                    pass  # A previous reading of this exact image is still usable.
                else:
                    if lines or settings["readiness"] == "ready" or not (reading and reading["lines"]):
                        reading = {"key": key, "lines": lines}
            readings[digest] = reading
        reading = readings[digest]
        if reading is None or reading["key"] != key:
            if lang:
                failures += 1
            if reading:
                retained[tuple(reading["key"])].append(int(path.stem) / 1000)
    readings = {digest: reading for digest, reading in readings.items() if reading is not None}
    sources = [{"revision": revision, "engine": engine, "languages": packs, "times": times}
               for (revision, engine, packs), times in retained.items()]
    return readings, failures, sources


def _segments(samples, records, readings, duration):
    segments = []
    active = []
    for path in samples:
        stamp = int(path.stem)/1000
        reading = readings.get(records[path.stem]["image"])
        lines = reading["lines"] if reading else []
        active = _extend(active, lines, stamp, segments)
    for old in active:
        old["end"] = max(round(duration, 3), stamp + 0.001)
    _classify(segments)
    return segments


def _cached_sheet(previous, cache, media_hash):
    if not previous or previous.is_symlink():
        return None, []
    sheet = previous/"contact-sheet.jpg"
    expected = cache.get("sheet_sha256")
    images = cache.get("sheet_images", [])
    try:
        if not expected:
            # Complete stages have no recovery cache. Their receipt identifies
            # the sheet and the exact JPEG contents used to make each tile.
            path = previous/"stage.json"
            if path.is_symlink():
                return None, []
            receipt = json.loads(path.read_text(encoding="utf-8"))
            if receipt["key"][1] != media_hash or receipt.get("contact_sheet") != sheet.name:
                return None, []
            files = receipt["files"]
            expected = files[sheet.name]
            paths = receipt.get("contact_sheet_frames", [])
            if not all(re.fullmatch(r"frames/frame-[0-9]+\.jpg", name) for name in paths):
                return None, []
            images = [files[name] for name in paths]
        if not sheet.is_symlink() and sheet.is_file() and _digest(sheet) == expected:
            return sheet, images
    except (OSError, ValueError, TypeError, KeyError, IndexError):
        pass
    return None, []


def visual(media: Path, out: Path, duration: float, languages: str, *, previous: Path | None = None) -> dict:
    """Write visual evidence into a new stage directory; times are playback seconds.

    Partial stages retain decoded samples and successful OCR for a later retry.
    The optional previous directory remains read-only throughout processing.
    Unreadable media and failures to generate the required images raise RuntimeError.
    """
    out.mkdir(parents=True, exist_ok=True)
    (out / "frames").mkdir()
    settings, notes = _language_settings(languages)
    media_hash = _digest(media)
    cache = _load_recovery(previous, media_hash)
    with tempfile.TemporaryDirectory(prefix="visual-", dir=out) as scratch:
        work = Path(scratch)
        samples = _cached_samples(previous, cache)
        if samples:
            records = cache["samples"]
        else:
            directory = work/"samples"
            directory.mkdir()
            samples = _extract(media, directory)
            records = {p.stem: {"image": _digest(p), "signature": _digest(p.with_suffix(".ppm"))}
                       for p in samples}
        readings, failures, retained = _recognize(samples, records, settings, cache)
        segments = _segments(samples, records, readings, duration)
        if failures:
            notes.append(f"The requested OCR could not update {failures} sampled frames. Retry visual processing.")
        if retained:
            count = sum(len(record["times"]) for record in retained)
            notes.append(f"Using earlier OCR readings for {count} sampled frames. "
                         "Their recognition settings and times are in on-screen-text.json.")
        used = "+".join(dict.fromkeys(pack for reading in readings.values()
                                     for pack in reading["key"][2].split("+") if pack))
        captions = _caption_srt(segments)
        if not readings:
            screen_status = "unavailable"
        elif notes:
            screen_status = "partial"
        else:
            screen_status = "complete" if captions else "no_captions_detected"
        evidence = {"time_unit": "seconds", "bbox_format": "normalized left, top, right, bottom",
                    "sampling_interval_seconds": SAMPLE_SECONDS, "sample_count": len(samples),
                    "timing": "First observed source frame through the next observed change. "
                              "Scene cuts and the final decoded frame are also sampled. "
                              "Text visible only between samples may be missed.",
                    "classification": "OCR line location, word count and same-position replacements. "
                                      "Stylized text and interface labels can be misread or misclassified.",
                    "languages_requested": languages, "languages_used": used, "retained_ocr": retained,
                    "screen_status": screen_status, "segments": segments}
        (out/"on-screen-text.json").write_text(json.dumps(evidence, ensure_ascii=False, indent=2)+"\n",
                                              encoding="utf-8")
        (out/"screen-captions.srt").write_text(captions, encoding="utf-8")
        selected = _select(samples, segments)
        frames = []
        for i, (stamp, image, reason) in enumerate(selected, 1):
            rel = f"frames/frame-{i:04}.jpg"
            shutil.copy2(image, out/rel)
            frames.append({"time": stamp, "file": rel, "reason": reason})
        indices = _sheet_indices(len(selected))
        sheet_images = [records[selected[i][1].stem]["image"] for i in indices]
        sheet = out/"contact-sheet.jpg"
        old_sheet, old_images = _cached_sheet(previous, cache, media_hash)
        sheet_status = "complete"
        try:
            if old_sheet and old_images == sheet_images:
                shutil.copy2(old_sheet, sheet)
            else:
                _sheet(out, selected, work, indices)
        except (OSError, RuntimeError) as error:
            sheet.unlink(missing_ok=True)
            sheet_status = "unavailable"
            notes.append(f"Could not build the current contact sheet. {error}")
            if old_sheet:
                try:
                    shutil.copy2(old_sheet, sheet)
                except OSError:
                    sheet.unlink(missing_ok=True)
                else:
                    sheet_images = old_images
                    sheet_status = "retained"
                    notes.append("The contact sheet shows the previous selection of key frames.")
        if notes:
            recovery = out/CACHE_DIR
            recovery.mkdir()
            if samples[0].parent == work/"samples":
                (work/"samples").rename(recovery/"samples")
            else:
                target = recovery/"samples"
                target.mkdir()
                for sample in samples:
                    shutil.copy2(sample, target/sample.name)
                    signature = sample.with_suffix(".ppm")
                    shutil.copy2(signature, target/signature.name)
            recovery_data = {"media_sha256": media_hash, "sampling_revision": SAMPLE_REVISION,
                             "samples": records, "readings": readings, "sheet_images": sheet_images,
                             "sheet_sha256": _digest(sheet) if sheet.is_file() else None}
            (recovery/"cache.json").write_text(json.dumps(recovery_data, ensure_ascii=False), encoding="utf-8")
    return {"status": "partial" if notes else "complete", "notes": notes, "frames": frames,
            "screen_status": screen_status, "retryable": bool(failures) or sheet_status != "complete",
            "languages": used, "used_previous_ocr_cache": bool(cache.get("readings") or cache.get("recognized")),
            "sample_count": len(samples), "sampling_interval_seconds": SAMPLE_SECONDS,
            "contact_sheet_status": sheet_status,
            "contact_sheet_frames": [frames[i]["file"] for i in indices] if sheet_status == "complete" else [],
            "contact_sheet": sheet.name if sheet_status != "unavailable" else None,
            "on_screen_text": "on-screen-text.json",
            "screen_captions": "screen-captions.srt"}
