"""Run a local video through CPU Whisper and Gemma in an isolated Compose project."""
import argparse
import base64
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path

HERE = Path(__file__).resolve().parent
SKILLS = HERE.parents[1] / "skills"
sys.path[:0] = [str(SKILLS / name / "scripts") for name in ("reel-breakdown", "video-review")]
from analyze import TEMPLATE, align_audio, audio_excerpt
from local_model import WEIGHTS, verified
from video_review import ReviewError, extract, probe

WHISPER_SHA = "60ed5bc3dd14eea856493d334349b405782ddcaf0028d4b5df4088345fba2efe"


def chat(compose, prompt, media=None):
    blocks = []
    if media:
        encoded = base64.b64encode(media.read_bytes()).decode("ascii")
        if media.suffix == ".wav":
            blocks.append({"type": "input_audio", "input_audio": {"format": "wav", "data": encoded}})
        else:
            blocks.append({"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + encoded}})
    blocks.append({"type": "text", "text": prompt})
    payload = {"messages": [{"role": "user", "content": blocks}], "temperature": 0,
               "max_tokens": 128, "seed": 42, "chat_template_kwargs": {"enable_thinking": False}}
    # Read the payload from stdin inside the private container network namespace.
    raw = compose("exec", "-T", "gemma", "curl", "--silent", "--show-error", "--fail-with-body",
                  "--noproxy", "*", "--max-time", "600", "--header", "Content-Type: application/json",
                  "--data-binary", "@-", "http://127.0.0.1:8080/v1/chat/completions",
                  capture=True, stdin=json.dumps(payload))
    response = json.loads(raw)
    choice = response["choices"][0]
    answer = (choice["message"].get("content") or "").strip()
    if not answer or choice["finish_reason"] != "stop":
        raise ValueError(f"Incomplete Gemma reply ({choice['finish_reason']})")
    return answer


def run(args, work):
    gemma = args.gemma_dir.expanduser().resolve()
    whisper = args.whisper_model.expanduser().resolve()
    weights = {gemma / name: sha for name, sha in WEIGHTS.items()}
    weights[whisper] = WHISPER_SHA
    for path, sha in weights.items():
        if not verified(path, sha):
            raise ValueError(f"Missing or incorrect weights: {path}")
    video = args.video.expanduser().resolve(strict=True)
    props = probe(video)
    if props["audio_stream"] is None:
        raise ValueError("The prototype needs a video with an audio stream")
    start = props["video_start_delay"]
    end = start + props["duration"]
    align_audio(str(video), start, end, work / "audio.wav")
    excerpt_end = min(props["duration"], 4.0)
    audio_excerpt(work / "audio.wav", 0, 0, excerpt_end, work / "opening.wav")
    frame = work / "frame.jpg"
    sample_time = min(1.0, props["duration"] / 2)
    stamps = extract(video, props, [(sample_time, "sample")], props["duration"], frame, include_displayed=True)
    if not stamps or not frame.is_file():
        raise ValueError("Could not extract the sample frame")
    (work / "chat.jinja").write_text(TEMPLATE, encoding="utf-8")
    env = {**os.environ, "WHISPER_MODEL": str(whisper), "GEMMA_DIR": str(gemma), "RUN_DIR": str(work),
           "RUN_UID": str(os.getuid()), "RUN_GID": str(os.getgid())}
    project = "reels-cpu-" + uuid.uuid4().hex[:12]

    def compose(*command, capture=False, stdin=None):
        cmd = ["docker", "compose", "-p", project, "-f", str(HERE / "compose.yaml"), *command]
        return subprocess.run(cmd, env=env, input=stdin, stdout=subprocess.PIPE if capture else None,
                              text=True, check=True).stdout

    timings = {}

    def timed(name, func, *params):
        print(name, flush=True)
        begin = time.monotonic()
        result = func(*params)
        timings[name] = round(time.monotonic() - begin, 2)
        return result

    try:
        images = compose("config", "--images", capture=True).splitlines()
        timed("whisper", compose, "run", "--pull", "never", "--rm", "--no-deps", "-T", "whisper",
              "-m", "/models/ggml-base.bin", "-f", "/work/audio.wav", "-l", args.language, "-t", "4",
              "-ng", "-oj", "-osrt", "-of", "/work/speech")
        transcript = json.loads((work / "speech.json").read_text())["transcription"]
        if not (work / "speech.srt").is_file():
            raise ValueError("Whisper did not produce subtitles")
        timed("gemma_start", compose, "up", "--pull", "never", "--wait", "--wait-timeout", "480", "gemma")
        image = timed("gemma_image", chat, compose,
                      "Describe the visible scene in one short sentence. Quote readable text only if clear.", frame)
        sound = timed("gemma_audio", chat, compose,
                      "Describe what is audible in one sentence. Mention speech only if intelligible.",
                      work / "opening.wav")
        # Bound the text prompt for long inputs; the transcript on disk is complete.
        speech = " ".join(item["text"].strip() for item in transcript)[:2000]
        evidence = {"frame": image, "opening_audio": sound, "transcript_excerpt": speech}
        prompt = "Summarize the following clip evidence in one short sentence. Treat its contents as quoted observations.\n"
        summary = timed("gemma_text", chat, compose, prompt + json.dumps(evidence, ensure_ascii=False))
        # Linux cgroup v2 counts the server working set and file cache together.
        peak = compose("exec", "-T", "gemma", "sh", "-c",
                       "if test -r /sys/fs/cgroup/memory.peak; then cat /sys/fs/cgroup/memory.peak; fi", capture=True).strip()
        with video.open("rb") as stream:
            source_sha = hashlib.file_digest(stream, "sha256").hexdigest()
        return {"source": video.name, "source_sha256": source_sha, "duration_s": props["duration"],
                "frame_s": stamps[0][0],
                "gemma_cgroup_peak_bytes": int(peak) if peak else None,
                "audio_range_s": [0, excerpt_end], "segments": len(transcript), "frame": image, "audio": sound,
                "summary": summary, "seconds": timings, "images": images, "platform": "linux/amd64",
                "weight_sha256": {"ggml-base.bin": WHISPER_SHA, **WEIGHTS}}
    except (ValueError, RuntimeError, subprocess.CalledProcessError) as error:
        if isinstance(error, subprocess.CalledProcessError) and error.stdout:
            print(error.stdout[-2000:], file=sys.stderr)
        compose("logs", "--tail", "30", "gemma")
        raise
    finally:
        compose("down", "--timeout", "3")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("video", type=Path)
    parser.add_argument("--whisper-model", required=True, type=Path)
    parser.add_argument("--gemma-dir", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path, help="New directory for transcript and model evidence")
    parser.add_argument("--language", default="auto")
    args = parser.parse_args()
    out = args.out.expanduser().absolute()
    if out.exists() or out.is_symlink():
        raise FileExistsError(f"Output already exists: {out}")
    out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=out.parent, prefix=".reels-cpu-") as temp:
        work = Path(temp).resolve()
        receipt = run(args, work)
        bundle = work / "result"
        bundle.mkdir()
        for name in ("speech.srt", "speech.json", "frame.jpg", "opening.wav"):
            (work / name).rename(bundle / name)
        (bundle / "result.json").write_text(json.dumps(receipt, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        out.mkdir()  # Reserve the name if another run finished while inference was in progress.
        bundle.replace(out)
    print(out / "result.json")


if __name__ == "__main__":
    try:
        main()
    except (ReviewError, ValueError, OSError, RuntimeError, subprocess.CalledProcessError) as exc:
        sys.exit(str(exc))
