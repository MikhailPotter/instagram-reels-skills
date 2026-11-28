#!/usr/bin/env python3
"""Prepare timestamped evidence from a video using local command-line tools."""

import argparse
import bisect
import html
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
from fractions import Fraction
from urllib.parse import urlsplit


class ReviewError(Exception):
    pass


PTS = re.compile(r"\bpts_time:([0-9.eE+-]+)")
CUE = re.compile(r"((?:\d+:)?\d{1,2}:\d{2}[.,]\d+)\s+-->\s+((?:\d+:)?\d{1,2}:\d{2}[.,]\d+)([^\n]*)")
METADATA_FIELDS = ("id", "title", "description", "uploader", "upload_date",
                   "view_count", "like_count", "comment_count", "extractor")
MARKDOWN_TEXT = str.maketrans({char: f"&#{ord(char)};" for char in "&<>[]!`\\|*_~"})


def run(command):
    try:
        result = subprocess.run(command, capture_output=True, text=True, errors="replace")
    except OSError as exc:
        raise ReviewError(f"Could not start {command[0]}: {exc}") from exc
    if result.returncode:
        lines = [line for line in result.stderr.splitlines() if line.strip()]
        detail = "\n".join(lines[-8:]) or f"exit code {result.returncode}"
        raise ReviewError(f"{command[0]}: {detail}")
    return result


def ffmpeg(*args):
    return run(["ffmpeg", "-hide_banner", "-nostdin", "-nostats", *map(str, args)])


def write_json(path, data):
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def timestamp(value):
    parts = str(value).replace(",", ".").split(":")
    try:
        numbers = [float(part) for part in parts]
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"Invalid time: {value}") from exc
    if (len(numbers) > 3 or any(not math.isfinite(n) or n < 0 for n in numbers)
            or (len(numbers) > 1 and any(n >= 60 for n in numbers[1:]))):
        raise argparse.ArgumentTypeError(f"Invalid time: {value}")
    return sum(number * 60 ** place for place, number in enumerate(reversed(numbers)))


def clock(seconds):
    minutes, millis = divmod(round(seconds * 1000), 60000)
    return f"{minutes:02d}:{millis / 1000:06.3f}"


def download(url, workspace, browser):
    parsed = urlsplit(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise ReviewError("Expected an HTTP(S) URL or a readable local video file.")
    command = ["yt-dlp", "--ignore-config", "--no-playlist", "--no-progress",
               "--socket-timeout", "15", "--retries", "1", "--no-cookies",
               "--write-info-json", "--print", "after_move:filepath",
               "--merge-output-format", "mp4", "-f", "bv*+ba/b",
               "-o", str(workspace / "source.%(ext)s")]
    command += ["--cookies-from-browser", browser] if browser else ["--no-cookies-from-browser"]
    downloaded = run([*command, "--", url]).stdout.splitlines()
    paths = [Path(line).resolve() for line in downloaded if line.strip()]
    if len(paths) != 1 or paths[0].parent != workspace or not paths[0].is_file():
        raise ReviewError("yt-dlp did not report one final video file in the output directory.")
    metadata = {}
    info = workspace / "source.info.json"
    if info.is_file():
        data = json.loads(info.read_text(encoding="utf-8"))
        metadata = {key: data[key] for key in METADATA_FIELDS if data.get(key) is not None}
        info.unlink()
    if parsed.hostname in ("instagram.com", "www.instagram.com"):
        url = parsed._replace(query="", fragment="").geturl()
    return paths[0], {"url": url, **metadata}


def probe(media):
    result = run(["ffprobe", "-v", "error", "-show_streams", "-show_format",
                  "-of", "json", str(media)])
    data = json.loads(result.stdout)
    video = next((s for s in data["streams"] if s["codec_type"] == "video"
                  and not s.get("disposition", {}).get("attached_pic")), None)
    if video is None:
        raise ReviewError("The file has no video stream.")
    container = data.get("format", {})
    container_start = container.get("start_time")
    video_start = video.get("start_time")
    container_origin = float(container_start) if container_start not in (None, "N/A") else 0.0
    video_origin = float(video_start) if video_start not in (None, "N/A") else container_origin
    start_delay = max(0, video_origin - container_origin)
    video_duration = video.get("duration")
    duration = float(video_duration) if video_duration not in (None, "N/A") else 0.0
    if duration <= 0:
        # Matroska often reports only a container end, including its timestamp offset
        # and any audio after the final image. Measure the selected video stream.
        result = run(["ffprobe", "-v", "error", "-select_streams", str(video["index"]),
                      "-show_entries", "packet=pts,duration", "-of", "json", str(media)])
        packets = [p for p in json.loads(result.stdout).get("packets", []) if "pts" in p]
        if packets:
            last_tick = max(p["pts"] + (p.get("duration") or 0) for p in packets)
            first_tick = min(p["pts"] for p in packets)
            duration = float((last_tick - first_tick) * Fraction(video["time_base"]))
    if duration <= 0 or not math.isfinite(duration):
        raise ReviewError("Could not determine video duration.")
    audio = next((s for s in data["streams"] if s["codec_type"] == "audio"), None)
    return {"duration": duration, "width": video["width"], "height": video["height"],
            "video_codec": video["codec_name"], "frame_rate": video["avg_frame_rate"],
            "video_stream": video["index"], "audio_stream": audio["index"] if audio else None,
            "audio_codec": audio["codec_name"] if audio else None,
            "video_origin": video_origin, "video_start_delay": start_delay}


def scan_scenes(media, details, start, end):
    filters = (f"setpts=PTS-STARTPTS,trim=start={start}:end={end},scale=320:-2,"
               "select='gt(scene,0.10)',metadata=mode=print:key=lavfi.scene_score")
    log = ffmpeg("-t", end + details["video_start_delay"], "-i", media,
                 "-map", f"0:{details['video_stream']}", "-vf", filters,
                 "-an", "-fps_mode", "passthrough", "-f", "null", "-").stderr
    pattern = r"pts_time:([0-9.eE+-]+).*\n[^\n]*lavfi\.scene_score=([0-9.eE+-]+)"
    return [(float(time), float(score)) for time, score in re.findall(pattern, log)
            if start <= float(time) < end]


def targets_for(start, end, scenes, budget):
    last = max(start, end - min(0.15, (end - start) / 2))
    chosen = {start: "start"}
    if last > start:
        chosen[last] = "end"
    intro_slots = min(6, max(0, budget - len(chosen) - max(1, budget // 3)))
    for i in range(1, intro_slots + 1):
        mark = start + i * 0.5
        if mark + 0.2 < last:
            chosen[mark] = "opening"
    coverage = min(max(0, budget - len(chosen)), max(1, budget // 3))
    for i in range(1, coverage + 1):
        mark = start + (last - start) * i / (coverage + 1)
        if all(abs(mark - existing) >= 0.45 for existing in chosen):
            chosen[mark] = "coverage"
    for mark, _ in sorted(scenes, key=lambda scene: (-scene[1], scene[0])):
        if len(chosen) >= budget:
            break
        mark = min(mark + 0.10, last)
        if all(abs(mark - existing) >= 0.32 for existing in chosen):
            chosen[mark] = "scene"
    while len(chosen) < budget:
        times = sorted(chosen)
        gaps = [(right - left, left, right) for left, right in zip(times, times[1:])]
        if not gaps:
            break
        gap, left, right = max(gaps)
        if gap < 1.5:
            break
        chosen[(left + right) / 2] = "coverage"
    return sorted(chosen.items())


def displayed_frame_index(media, details, start):
    """Find the source frame already on screen when a range starts between timestamps."""
    result = run(["ffprobe", "-v", "error", "-select_streams", str(details["video_stream"]),
                  "-read_intervals", f"%+{details['video_start_delay'] + start + 2}",
                  "-show_frames", "-show_entries", "frame=best_effort_timestamp:stream=time_base",
                  "-of", "json", str(media)])
    info = json.loads(result.stdout)
    frames = info["frames"]
    tick = Fraction(info["streams"][0]["time_base"])
    origin = frames[0].get("best_effort_timestamp") if frames else None
    if origin is None:
        raise ReviewError("Cannot establish the displayed frame at the requested start time.")
    last = 0
    limit = Fraction(str(start)) / tick
    for index, frame in enumerate(frames):
        stamp = frame.get("best_effort_timestamp")
        if stamp is None:
            raise ReviewError("A decoded frame has no presentation timestamp.")
        if stamp - origin > limit:
            break
        last = index
    return last


def extract(media, details, targets, end, destination, *, include_displayed=False):
    times = [time for time, _ in targets]
    clauses = [f"gte(t,{time:.9f})*if(isnan(prev_t),1,lt(prev_t,{time:.9f}))" for time in times]
    if include_displayed and times[0] > 0:
        clauses[0] = f"eq(n,{displayed_frame_index(media, details, times[0])})"
    filters = f"setpts=PTS-STARTPTS,settb=AVTB,trim=end={end},select='{'+'.join(clauses)}',showinfo"
    result = ffmpeg("-i", media,
                    "-map", f"0:{details['video_stream']}", "-an", "-vf", filters,
                    "-fps_mode", "passthrough", "-frames:v", len(times), "-q:v", "2", destination)
    actual = [int(match) / 1_000_000 for match in re.findall(r"Parsed_showinfo_\d+.*?\bpts:\s*(-?\d+)\s+pts_time:", result.stderr)]
    return [(time, "displayed at range start" if include_displayed and time < times[0] else
             targets[max(0, bisect.bisect_right(times, time + 0.00001) - 1)][1])
            for time in actual]


def make_sheets(workspace, count):
    sheets = []
    for index in range(0, count, 12):
        size = min(count - index, 12)
        cols = min(4, size)
        rows = math.ceil(size / cols)
        name = f"sheet-{index // 12 + 1:02d}.jpg"
        ffmpeg("-loglevel", "error", "-start_number", index + 1,
               "-i", workspace / "frames/frame-%03d.jpg", "-vf",
               f"scale=240:320:force_original_aspect_ratio=decrease,pad=240:320:(ow-iw)/2:(oh-ih)/2,"
               f"tile={cols}x{rows}:nb_frames={size}:padding=5:margin=5",
               "-frames:v", "1", "-q:v", "3", workspace / name)
        sheets.append({"file": name, "first_frame": index + 1, "last_frame": index + size})
    return sheets


def read_captions(path, start, end):
    text = path.read_text(encoding="utf-8-sig").replace("\r\n", "\n")
    segments = []
    for block in re.split(r"\n\s*\n", text):
        match = CUE.search(block)
        if not match:
            continue
        left, right = (timestamp(value) for value in match.groups()[:2])
        cue = html.unescape(re.sub(r"<[^>]*>", "", block[match.end():])).strip()
        if cue and left < end and right > start and right > left:
            segments.append({"start": max(left, start), "end": min(right, end), "text": cue})
    return sorted(segments, key=lambda segment: segment["start"])


def speech(args, media, details, start, end, workspace):
    if args.captions:
        segments = read_captions(args.captions, start, end)
        return {"status": "ok" if segments else "empty", "engine": "captions", "segments": segments}
    if args.no_transcript or details["audio_stream"] is None:
        return {"status": "disabled" if args.no_transcript else "no_audio", "segments": []}
    executable = shutil.which(args.whisper_cli)
    model = args.whisper_model or os.getenv("VIDEO_REVIEW_WHISPER_MODEL")
    model_path = Path(model).expanduser().resolve() if model else None
    if not executable or not model_path or not model_path.is_file():
        return {"status": "unavailable", "segments": [],
                "detail": "Install whisper.cpp and supply a GGML model with --whisper-model."}
    try:
        with tempfile.TemporaryDirectory(prefix="asr-", dir=workspace) as temp:
            wav, result = Path(temp) / "audio.wav", Path(temp) / "whisper"
            limit = end + details["video_start_delay"]
            filters = (f"asetpts=PTS-({details['video_origin']})/TB,atrim=start={start}:end={end},"
                       "aresample=16000:async=1000,ashowinfo,asetpts=PTS-STARTPTS")
            log = ffmpeg("-copyts", "-t", limit, "-i", media, "-map", f"0:{details['audio_stream']}",
                         "-af", filters, "-ac", "1", "-ar", "16000", wav).stderr
            match = PTS.search(log)
            if not match:
                return {"status": "empty", "engine": "whisper.cpp", "segments": []}
            audio_start = float(match.group(1))
            run([executable, "-m", str(model_path), "-f", str(wav), "-l", args.language,
                 "-oj", "-of", str(result), "-np"])
            data = json.loads(result.with_suffix(".json").read_text(encoding="utf-8"))
        segments = []
        for item in data["transcription"]:
            text = item["text"].strip()
            left = min(end, max(start, audio_start + item["offsets"]["from"] / 1000))
            right = min(end, audio_start + item["offsets"]["to"] / 1000)
            if text and right > left:
                segments.append({"start": round(left, 3), "end": round(right, 3), "text": text})
    except (ReviewError, OSError, ValueError, KeyError, TypeError) as exc:
        return {"status": "error", "segments": [], "detail": str(exc)}
    return {"status": "ok" if segments else "empty", "engine": "whisper.cpp",
            "model": data.get("model", {}).get("type") or model_path.name,
            "model_file": model_path.name, "language": data.get("result", {}).get("language"),
            "segments": segments}


def ocr(language, frames, workspace):
    if language == "none":
        return {"status": "disabled"}
    if not shutil.which("tesseract"):
        return {"status": "unavailable", "detail": "Tesseract is missing."}
    try:
        available = set(run(["tesseract", "--list-langs"]).stdout.splitlines())
    except ReviewError as exc:
        return {"status": "error", "detail": str(exc)}
    missing = set(language.split("+")) - available
    if missing:
        return {"status": "unavailable", "detail": "Missing OCR languages: " + ", ".join(sorted(missing))}
    errors = 0
    for frame in frames:
        try:
            result = run(["tesseract", str(workspace / frame["file"]), "stdout", "-l", language, "--psm", "11"])
            frame["ocr"] = result.stdout.strip()
        except ReviewError as exc:
            errors += 1
            frame["ocr_error"] = str(exc)
    status = "ok" if not errors else "error" if errors == len(frames) else "partial"
    return {"status": status, "language": language, "frames_with_text": sum(bool(f.get("ocr")) for f in frames)}


def write_timeline(workspace, manifest):
    lines = ["# Video evidence", "", f"Range {clock(manifest['range']['start'])}–{clock(manifest['range']['end'])}",
             f"Speech {manifest['speech']['status']} · OCR {manifest['ocr']['status']}", "",
             "Frame times are from FFmpeg. Speech intervals come from the transcription or captions.", ""]
    for sheet in manifest["sheets"]:
        lines.append(f"- [Frames {sheet['first_frame']}–{sheet['last_frame']}]({sheet['file']}) in row order")
    lines += ["", "| Time | Evidence |", "| --- | --- |"]
    events = []
    for frame in manifest["frames"]:
        text = " ".join(frame.get("ocr", "").split())[:200].translate(MARKDOWN_TEXT)
        events.append((frame["time"], 0, f"[{frame['file']}]({frame['file']}) · {frame['reason']}"
                       + (f" · OCR {text}" if text else "")))
    for segment in manifest["speech"]["segments"]:
        text = " ".join(segment["text"].split()).translate(MARKDOWN_TEXT)
        events.append((segment["start"], 1, f"Speech through {clock(segment['end'])} · {text}"))
    for time, _, text in sorted(events):
        lines.append(f"| {clock(time)} | {text} |")
    (workspace / "timeline.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def prepare(args, media, details, workspace):
    start = args.start
    end = min(args.end, details["duration"]) if args.end is not None else details["duration"]
    if not start < end:
        raise ReviewError("Selected time range is empty or outside the video.")
    scenes = scan_scenes(media, details, start, end)
    targets = targets_for(start, end, scenes, args.max_frames)
    directory = workspace / "frames"
    directory.mkdir()
    actual = extract(media, details, targets, end, directory / "frame-%03d.jpg", include_displayed=True)
    files = sorted(directory.glob("frame-*.jpg"))
    if not files or len(files) != len(actual):
        raise ReviewError("FFmpeg did not return a time for each extracted frame.")
    frames = [{"time": time, "reason": reason, "file": file.relative_to(workspace).as_posix()}
              for file, (time, reason) in zip(files, actual)]
    return {"range": {"start": start, "end": end}, "scene_candidates": len(scenes), "frames": frames,
            "sheets": make_sheets(workspace, len(frames)), "ocr": ocr(args.ocr_language, frames, workspace),
            "speech": speech(args, media, details, start, end, workspace)}


def packet(args):
    out = args.out.expanduser().absolute()
    if out.exists() or out.is_symlink():
        raise ReviewError(f"Output already exists: {out}")
    out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".video-review-", dir=out.parent) as temp:
        workspace = Path(temp).resolve()
        local = Path(args.source).expanduser()
        if args.command == "prepare" and local.is_file():
            media, source = local.resolve(), {}
        else:
            media, source = download(args.source, workspace, args.cookies_from_browser)
        reference = media.name if media.parent == workspace else str(media)
        details = probe(media)
        manifest = {"schema": 1, "media": reference, "source": source, "video": details}
        if args.command == "prepare":
            manifest.update(prepare(args, media, details, workspace))
            write_timeline(workspace, manifest)
        write_json(workspace / "manifest.json", manifest)
        workspace.rename(out)
    return {"media": str(out / reference), "manifest": str(out / "manifest.json"),
            **({"timeline": str(out / "timeline.md")} if args.command == "prepare" else {})}


def single_frame(args):
    media, out = args.source.expanduser().resolve(), args.out.expanduser().absolute()
    if not media.is_file() or out.suffix.lower() not in (".jpg", ".jpeg"):
        raise ReviewError("Frame extraction needs an existing local video and a JPEG destination.")
    if out.exists() or out.is_symlink():
        raise ReviewError(f"Output already exists: {out}")
    details = probe(media)
    if args.at >= details["duration"]:
        raise ReviewError("Requested time is outside the video.")
    out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".video-frame-", dir=out.parent) as temp:
        image = Path(temp) / "frame.jpg"
        actual = extract(media, details, [(args.at, "requested")],
                         min(args.at + 2, details["duration"]), image)
        if not actual or not image.is_file():
            raise ReviewError("No video frame is available at or after the requested time.")
        os.link(image, out)
    return {"frame": str(out), "time": actual[0][0]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("prepare", "download"):
        command = commands.add_parser(name)
        command.add_argument("source")
        command.add_argument("--out", type=Path, required=True)
        command.add_argument("--cookies-from-browser")
        if name == "prepare":
            command.add_argument("--start", type=timestamp, default=0.0)
            command.add_argument("--end", type=timestamp)
            command.add_argument("--max-frames", type=int, default=24, choices=range(2, 81), metavar="2..80")
            command.add_argument("--language", default="auto")
            command.add_argument("--ocr-language", default="eng", metavar="LANG[+LANG]|none")
            command.add_argument("--whisper-cli", default="whisper-cli")
            command.add_argument("--whisper-model")
            transcripts = command.add_mutually_exclusive_group()
            transcripts.add_argument("--captions", type=Path)
            transcripts.add_argument("--no-transcript", action="store_true")
    frame = commands.add_parser("frame")
    frame.add_argument("source", type=Path)
    frame.add_argument("--out", type=Path, required=True)
    frame.add_argument("--at", type=timestamp, required=True)
    args = parser.parse_args()
    try:
        result = single_frame(args) if args.command == "frame" else packet(args)
    except (ReviewError, OSError, ValueError, KeyError) as exc:
        parser.exit(1, f"video-review: {exc}\n")
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
