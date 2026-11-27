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


def _languages(requested, notes):
    if not shutil.which("tesseract"):
        notes.append("Tesseract is unavailable. Install it and retry visual processing for OCR.")
        return ""
    try:
        available = set(_run(["tesseract", "--list-langs"]).splitlines()[1:])
    except RuntimeError as exc:
        notes.append(str(exc))
        return ""
    if requested.strip().lower() == "auto":
        usable = available - {"osd", "equ", "snum"}
        preferred = sorted(usable, key=lambda code: (code not in ("eng", "rus"), code))
        if not preferred:
            notes.append("No Tesseract text language is installed. Install language data and retry.")
        # Loading every model on machines with dozens of installed packs can
        # make each sample slow. An explicit list always overrides this default.
        return "+".join(preferred[:3])
    requested = list(dict.fromkeys(x.strip() for x in requested.split("+") if x.strip())) or ["eng"]
    missing = [code for code in requested if code not in available]
    if missing:
        notes.append(f"Tesseract language data unavailable for {', '.join(missing)}. "
                     "Install the missing data and retry visual processing.")
    return "+".join(code for code in requested if code in available)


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
        if (not 0.30 <= y <= 0.92 or not 0.25 <= x <= 0.75 or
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
    changes = set()
    for line in segments:
        if line["kind"] == "other_text" and (line["confidence"] >= 70 or line["end"]-line["start"] > 0.25):
            changes.update((line["start"], line["end"]))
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
    return selected


def _sheet(out, selected, work):
    size = min(36, len(selected))
    indices = [round(i*(len(selected)-1)/max(1, size-1)) for i in range(size)]
    for num, idx in enumerate(indices, 1):
        shutil.copyfile(selected[idx][1], work / f"tile-{num:03d}.jpg")
    cols = min(6, math.ceil(math.sqrt(size)))
    rows = math.ceil(size/cols)
    filters = ("scale=180:240:force_original_aspect_ratio=decrease,"
               f"pad=180:240:(ow-iw)/2:(oh-ih)/2,tile={cols}x{rows}:padding=3")
    _run(["ffmpeg", "-nostdin", "-v", "error", "-framerate", "1", "-i", str(work/"tile-%03d.jpg"),
          "-vf", filters, "-frames:v", "1", "-q:v", "3", "-update", "1", str(out/"contact-sheet.jpg")])
    return indices


def visual(media: Path, out: Path, duration: float, languages: str) -> dict:
    """Write visual evidence into a new stage directory; times are playback seconds.

    Missing OCR languages or failed recognition runs yield partial results.
    Unreadable media and failures to generate the required images raise RuntimeError.
    """
    out.mkdir(parents=True, exist_ok=True)
    frames_dir = out / "frames"
    frames_dir.mkdir()
    notes = []
    lang = _languages(languages, notes)
    with tempfile.TemporaryDirectory(prefix="visual-", dir=out) as scratch:
        work = Path(scratch)
        samples = _extract(media, work)
        segments = []
        active = []
        previous_hash = None
        lines = []
        failures = 0
        for path in samples:
            stamp = int(path.stem)/1000
            if lang:
                digest = hashlib.sha256(path.read_bytes()).digest()
                if digest != previous_hash:
                    try:
                        lines = _ocr(path, lang)
                        previous_hash = digest
                    except RuntimeError:
                        failures += 1
                        previous_hash, lines = None, []
            active = _extend(active, lines, stamp, segments)
        end = max(round(duration, 3), stamp + 0.001)
        for old in active:
            old["end"] = end
        if failures:
            notes.append(f"OCR failed on {failures} sampled frames. Retry visual processing.")
        _classify(segments)
        evidence = {"time_unit": "seconds", "bbox_format": "normalized left, top, right, bottom",
                    "sampling_interval_seconds": SAMPLE_SECONDS, "sample_count": len(samples),
                    "timing": "First observed source frame through the next observed change. "
                              "Scene cuts and the final decoded frame are also sampled. "
                              "Text visible only between samples may be missed.",
                    "classification": "OCR line location, word count and same-position replacements. "
                                      "Stylized text and interface labels can be misread or misclassified.",
                    "languages_requested": languages, "languages_used": lang, "segments": segments}
        (out/"on-screen-text.json").write_text(json.dumps(evidence, ensure_ascii=False, indent=2)+"\n",
                                              encoding="utf-8")
        (out/"screen-captions.srt").write_text(_caption_srt(segments), encoding="utf-8")
        selected = _select(samples, segments)
        frames = []
        for i, (stamp, image, reason) in enumerate(selected, 1):
            rel = f"frames/frame-{i:04}.jpg"
            shutil.copyfile(image, out/rel)
            frames.append({"time": stamp, "file": rel, "reason": reason})
        indices = _sheet(out, selected, work)
    return {"status": "partial" if notes else "complete", "notes": notes, "frames": frames,
            "languages": lang, "sample_count": len(samples), "sampling_interval_seconds": SAMPLE_SECONDS,
            "contact_sheet_frames": [frames[i]["file"] for i in indices],
            "contact_sheet": "contact-sheet.jpg", "on_screen_text": "on-screen-text.json",
            "screen_captions": "screen-captions.srt"}
