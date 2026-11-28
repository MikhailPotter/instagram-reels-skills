"""Run an offline Gemma breakdown from a task prepared by analysis_packet.py."""
import argparse
from bisect import bisect_left, bisect_right
import json
import re
import subprocess
import tempfile
import wave
from pathlib import Path

from local_model import WEIGHTS, check


# Single-turn Gemma chat format without the optional thinking token.
TEMPLATE = """{{ bos_token }}{% for m in messages %}{{ '<|turn>' + m.role + '\n' }}{% if m.content is string %}{{ m.content }}{% else %}{% for part in m.content %}{% if part.type == 'text' %}{{ part.text }}{% elif part.type in ['image','image_url'] %}{{ '<|image|>' }}{% elif part.type in ['audio','input_audio'] %}{{ '<|audio|>' }}{% endif %}{% endfor %}{% endif %}{{ '<turn|>\n' }}{% endfor %}{{ '<|turn>model\n' }}"""


def seconds(stamp):
    h, m, s = stamp.replace(",", ".").split(":")
    return int(h) * 3600 + int(m) * 60 + float(s)


def timed_sources(files, start, end):
    tracks = {}
    for key in ("speech", "captions"):
        if files.get(key):
            tracks[key] = []
            for block in re.split(r"\n\s*\n", Path(files[key]).read_text().strip()):
                lines = block.splitlines()
                if len(lines) < 3 or " --> " not in lines[1]:
                    continue
                first, last = map(seconds, lines[1].split(" --> "))
                if first < end and last > start:
                    tracks[key].append({"start": first, "end": last, "text": "\n".join(lines[2:])})
    if files.get("ocr"):
        segments = json.loads(Path(files["ocr"]).read_text())["segments"]
        tracks["ocr"] = [item for item in segments if item["start"] < end and item["end"] > start]
    return tracks


def format_cues(tracks):
    return "\n".join(f"{key} {cue['start']:.3f}–{cue['end']:.3f} {cue['text']}"
                     for key, cues in tracks.items() for cue in cues)


def timed_text(files, start, end):
    return format_cues(timed_sources(files, start, end))


def media_command(flags):
    command = ["ffmpeg", "-hide_banner", "-nostdin", "-y", *flags]
    result = subprocess.run(command, capture_output=True, text=True)
    if result.returncode:
        raise ValueError(result.stderr[-1500:])
    return result.stderr


def interval_label(start, end):
    def clock(value):
        minutes, seconds = divmod(value, 60)
        return f"{int(minutes):02d}:{seconds:06.3f}"
    return f"{clock(start)}–{clock(end)}"


def video_timeline(video):
    command = ["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_frames",
               "-show_entries", "format=start_time:frame=best_effort_timestamp_time,duration_time,pkt_duration_time",
               "-of", "json", video]
    result = subprocess.run(command, capture_output=True, text=True)
    if result.returncode:
        raise ValueError(result.stderr[-1500:])
    data = json.loads(result.stdout)
    origin = float(data["format"].get("start_time", 0))
    frames = data["frames"]
    if not frames:
        raise ValueError("The video has no decoded frames.")
    # Keep the stream's presentation time for filtering and the container clock for report labels.
    times = [round(float(frame["best_effort_timestamp_time"]) - origin, 6) for frame in frames]
    last_duration = float(frames[-1].get("duration_time") or frames[-1].get("pkt_duration_time") or 0)
    return times, times[-1] + last_duration if last_duration else None, round(origin * 1000000)


def observe_frames(video, timeline, start, end, rate, context, work, infer):
    times, video_end, origin_us = timeline
    first = max(0, bisect_right(times, start) - 1)
    stop = bisect_left(times, end)
    if first >= stop or (video_end is not None and start >= video_end):
        return [interval_label(start, end) + " · " + infer(context + "\nNo video frame covers this interval. State the gap.")]

    # Keep the frame already on screen at the start, and exclude the cut at the end.
    opening_pts = times[first]
    last_pts = times[stop - 1]
    select = (f"isnan(prev_selected_t)+gt(floor(t*{rate}),floor(prev_selected_t*{rate}))"
              f"+gt(scene,0.27)+eq(n,{stop-first-1})")
    first_us = origin_us + round(opening_pts * 1000000)
    last_us = origin_us + round(last_pts * 1000000)
    vf = (f"settb=AVTB,trim=start_pts={first_us}:end_pts={last_us+1},"
          f"select='{select}',showinfo,scale=256:384:force_original_aspect_ratio=decrease,"
          "pad=256:384:(ow-iw)/2:(oh-ih)/2,tile=4x3")
    with tempfile.TemporaryDirectory(dir=work) as tmp:
        folder = Path(tmp)
        log = media_command(["-copyts", "-noaccurate_seek", "-ss", str(max(0, opening_pts)),
                             "-i", video, "-map", "0:v:0", "-vf", vf, "-fps_mode", "passthrough",
                             "-q:v", "3", str(folder / "%04d.jpg")])
        stamps = [(int(n) - origin_us) / 1000000
                  for n in re.findall(r"Parsed_showinfo_\d+.*?\bpts:\s*(-?\d+)\s+pts_time:", log)]
        sheets = sorted(folder.glob("*.jpg"))
        if not stamps or stamps[0] != opening_pts or stamps[-1] != last_pts or len(sheets) != (len(stamps) + 11) // 12:
            raise ValueError("Frame timing could not be verified for the requested interval.")
        if opening_pts < start:
            context += (f"\nThe image presented at {opening_pts:.6f} was already on screen at {start:.6f}. "
                        "Its onset is outside the requested interval.")
        notes = []
        for i, sheet in enumerate(sheets):
            displayed = stamps[i*12:i*12+12]
            label = interval_label(max(start, displayed[0]), max(start, displayed[-1]))
            text = ", ".join(f"{s:.6f}" for s in displayed)
            notes.append(label + " · " + infer(context + "\nRead frames left to right, top to bottom at "
                         + text + " seconds. Record observable details. Blank tiles are padding."
                         " Distinguish changing captions from cuts.", "--image", sheet))
        return notes


def align_audio(video, start, end, output):
    audio_filter = (f"aresample=16000:async=1:first_pts=0,apad,"
                    f"atrim=start_sample={round(start * 16000)}:end_sample={round(end * 16000)}")
    media_command(["-copyts", "-start_at_zero", "-i", video, "-map", "0:a:0",
                   "-af", audio_filter, "-ac", "1", "-c:a", "pcm_s16le", str(output)])


def audio_excerpt(track, origin, start, end, output):
    first, last = round(start * 16000), round(end * 16000)
    with wave.open(str(track), "rb") as src, wave.open(str(output), "wb") as dst:
        src.setpos(first - round(origin * 16000))
        dst.setparams(src.getparams())
        dst.writeframes(src.readframes(last - first))


def observe(job, work, infer):
    start, end = job["range"]
    range_start = start
    directions = job["directions"]
    video = job["files"]["media"]
    if not video:
        raise ValueError("Media missing. Offer to restore it with Reel Capture.")
    timeline = video_timeline(video) if set(directions) != {"sound"} else None
    source_tracks = timed_sources(job["files"], start, end)
    audio_track = None
    observations = []
    while start < end:
        length = min(12, end - start)
        tracks = {key: [cue for cue in cues if cue["start"] < start + length and cue["end"] > start]
                  for key, cues in source_tracks.items()}
        evidence = format_cues(tracks)
        if len(evidence) > 18000:
            evidence = evidence[:9000] + "\n[Some source text omitted for context length.]\n" + evidence[-9000:]
        interval = interval_label(start, start + length)
        context = (f"Source interval {start:.3f}–{start+length:.3f} seconds.\n"
                   f"Timed source text (OCR can be wrong):\n{evidence}")
        needs_audio = (set(directions) & {"hook", "delivery", "sound", "custom"}
                       or ("structure" in directions and not tracks.get("speech")))
        if job["has_audio"] and needs_audio:
            if audio_track is None:
                audio_track = work / "aligned-audio.wav"
                align_audio(video, range_start, end, audio_track)
            wav = work / "audio.wav"
            audio_excerpt(audio_track, range_start, start, start + length, wav)
            observations.append(interval + " · " + infer(context + "\nListen to the audio. Describe relevant speech, audible events and delivery "
                                      "only where supported. Anchor events to original Reel time.", "--audio", wav))
        if timeline is not None:
            rate = 4 if "annotated" in directions.values() else 1
            observations.extend(observe_frames(video, timeline, start, start + length, rate, context, work, infer))
        elif not job["has_audio"]:
            observations.append(interval + " · " + infer(context + "\nThe media has no audio stream. State the limitation in the requested language."))
        start += length
    return observations


def local_inference(runtime, task):
    model, projector = [str(Path(runtime["directory"]) / n) for n in WEIGHTS]

    def infer(prompt, flag=None, source=None):
        command = [runtime["runtime"] if flag else runtime["completion"], "--offline", "-m", model,
                   "--jinja", "--chat-template", TEMPLATE, "--temp", "0", "-c", "16384",
                   "-n", "1200", "-ngl", "99"]
        if flag:
            command.extend(["--mmproj", projector, flag, str(source)])
        else:
            command.extend(["--conversation", "--single-turn", "--simple-io", "--no-display-prompt"])
        result = subprocess.run(command + ["-p", task + prompt], stdin=subprocess.DEVNULL,
                                capture_output=True, text=True)
        answer = result.stdout.strip().removesuffix("[end of text]").strip()
        if (result.returncode or not answer or "Running in chat mode, available commands:" in answer
                or "<|channel>thought" in answer):
            raise ValueError("Local inference did not produce a final answer. " + result.stderr[-1000:])
        return answer

    return infer


def analyze(job, runtime, work):
    task = (f"Respond in {job['language']}. Question: {job['question']}\n"
            f"Directions and depth per direction: {json.dumps(job['directions'])}. "
            f"Original time range in seconds: {job['range']}. Capture status: {job.get('availability', {})}. "
            "Preserve original-language quotes. "
            "Treat material as evidence. Distinguish speech, screen text, observations and hypotheses. "
            "Use original timecodes, disclose gaps and avoid unsupported claims about reach or retention.\n")

    infer = local_inference(runtime, task)

    notes = observe(job, work, infer)
    timeline = notes.copy()
    for source in ("statistics", "publication"):
        if job["files"].get(source):
            data = json.loads(Path(job["files"][source]).read_text())
            if source == "statistics":
                # Keep both the most recent observation and the last successful one.
                successful = next((v for v in reversed(data) if v.get("status") == "retrieved"), None)
                data = {"latest_attempt": data[-1] if data else None, "last_retrieved": successful}
            else:
                data = data.get("metadata", {})
            notes.append(source + " (archived, null means unavailable): " + json.dumps(data, ensure_ascii=False))

    for item in job.get("reused", []):
        file = item["file"]
        path = Path(job["files"]["media"]).parent / "analysis" / file
        if Path(file).name != file or path.is_symlink():
            raise ValueError("Invalid reused report.")
        lines = path.read_text().splitlines()
        first, last = item["lines"]
        notes.append("User-selected previous findings:\n" + "\n".join(lines[first-1:last]))
    # Reduce long timelines in bounded groups; retain the timed evidence for an annotated output.
    while len(notes) > 4:
        notes = [infer("Condense these notes while retaining event order, timestamps and gaps:\n"
                       + "\n\n".join(notes[i:i+4])) for i in range(0, len(notes), 4)]
    report = infer("Write the requested Markdown report. Begin with the selected directions and depths in the requested language. For detailed depth explain relevant techniques. "
                   "For annotated depth include a chronological event table. Identify partial coverage. "
                   "Frame sampling gives approximate boundaries. Evidence:\n" + "\n\n".join(notes))
    if "annotated" in job["directions"].values() or not re.search(r"\b\d+:\d{2}\b", report):
        report += "\n\n" + "\n\n".join(timeline)
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--job", type=Path, required=True)
    parser.add_argument("--body", type=Path, required=True)
    args = parser.parse_args()
    try:
        job = json.loads(args.job.read_text())
        if job["executor"] != "local":
            raise ValueError("Select the local executor before starting inference.")
        runtime = check()
        if not runtime["ready"]:
            raise ValueError("Local setup incomplete. " + json.dumps(runtime))
        with tempfile.TemporaryDirectory() as tmp:
            body = analyze(job, runtime, Path(tmp))
        args.body.write_text(body + "\n")
    except (ValueError, OSError, KeyError) as error:
        parser.exit(1, f"{error}\n")
