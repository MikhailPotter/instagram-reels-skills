#!/usr/bin/env python3
"""Check or prepare the local runtime for Reel Capture."""

import argparse
import os
import platform
import re
import shutil
import subprocess
import sys
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent
RUNTIME = Path.home() / ".local/share/instagram-reels-skills/venv"
SPEECH_PACKAGES = {"parakeet-mlx": "0.5.2", "py3langid": "0.4.0"}
CHECK_PYTHON = "import sys; sys.exit(sys.version_info < (3, 11))"
CHECK_DOWNLOADER = "from yt_dlp.extractor.instagram import InstagramIE"
CHECK_WEIGHTS = "from reel_archive.speech import DEFAULT_MODEL, _local_weights; _local_weights(DEFAULT_MODEL)"
FETCH_WEIGHTS = """
from huggingface_hub import snapshot_download
from reel_archive.speech import DEFAULT_MODEL, DEFAULT_REVISION
snapshot_download(DEFAULT_MODEL, revision=DEFAULT_REVISION, allow_patterns=["config.json", "model.safetensors"])
"""


def probe(command):
    """Run a local readiness check with downloads disabled."""
    env = {**os.environ, "HF_HUB_OFFLINE": "1", "HF_HUB_DISABLE_TELEMETRY": "1"}
    try:
        result = subprocess.run(command, cwd=SCRIPTS, env=env, capture_output=True, text=True,
                                errors="replace", timeout=60)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return False, str(exc)
    lines = (result.stderr.strip() or result.stdout.strip()).splitlines()
    return result.returncode == 0, lines[-1] if lines else f"exit {result.returncode}"


def check_python(python, code):
    return probe([python, "-B", "-c", code])


def system_tools(language, *, install=False):
    from reel_archive.visual import _language_settings

    missing = []
    for binary in ("ffmpeg", "ffprobe"):
        if not probe([binary, "-version"])[0]:
            missing.append(binary)
    ocr, notes = _language_settings(language)
    print("Media tools:", "missing " + ", ".join(missing) if missing else "FFmpeg and ffprobe ready")
    print("OCR:", ocr["languages"] or "unavailable", *notes)
    if not missing and ocr["readiness"] == "ready":
        return True

    brew = platform.system() == "Darwin"
    packages = ["ffmpeg"] if missing else []
    if ocr["readiness"] != "ready":
        if "engine_version" not in ocr:
            packages.append("tesseract" if brew else "tesseract-ocr")
        codes = ["eng"] if language == "auto" else language.split("+")
        wanted = set(codes) - set(ocr["languages"].split("+"))
        if brew and (wanted - {"eng"} or ("engine_version" in ocr and wanted)):
            packages.append("tesseract-lang")
        elif not brew:
            packages.extend("tesseract-ocr-" + code for code in sorted(wanted)
                            if re.fullmatch("[a-z]{3}", code))
    if brew and packages:
        command = ["brew", "install", *packages]
    elif shutil.which("apt-get") and packages:
        command = ([] if os.geteuid() == 0 else ["sudo"]) + ["apt-get", "install", "-y", *packages]
    else:
        print("Use your system package manager for the missing tools or Tesseract language data.")
        return False
    print("System package command:", *command, flush=True)
    if install and shutil.which(command[0]):
        subprocess.run(command, check=True)
        return system_tools(language)
    return False


def provision_python(runtime):
    python = runtime / "bin/python"
    if runtime.exists() and not (runtime / "pyvenv.cfg").is_file() and any(runtime.iterdir()):
        raise ValueError(f"Existing directory is not a virtual environment: {runtime}")
    if not check_python(python, CHECK_PYTHON)[0]:
        if (runtime / "pyvenv.cfg").exists() and python.exists():
            raise ValueError(f"The existing environment needs Python 3.11 or newer: {runtime}")
        bootstrap = shutil.which("python3.12") or sys.executable
        subprocess.run([bootstrap, "-m", "venv", runtime], check=True)
    if not probe([python, "-m", "pip", "--version"])[0]:
        subprocess.run([python, "-m", "ensurepip"], check=True)
    return python


def speech(python, install):
    external = os.environ.get("REEL_ARCHIVE_ASR_PYTHON")
    interpreter = external or python
    versions = ("import sys, huggingface_hub; from importlib.metadata import version; "
                f"sys.exit(any(version(k) != v for k, v in {SPEECH_PACKAGES!r}.items()))")
    ready = check_python(interpreter, versions)[0]
    if not ready and install and not external:
        packages = [f"{k}=={v}" for k, v in SPEECH_PACKAGES.items()]
        subprocess.run([interpreter, "-m", "pip", "install", *packages, "huggingface_hub"], check=True)
        ready = check_python(interpreter, versions)[0]
    if ready:
        ready, detail = check_python(interpreter, "from parakeet_mlx import from_pretrained; import py3langid")
        if not ready:
            print("Speech runtime failed to load:", detail)
            if "metal" in detail.lower():
                print("Retry doctor in a session with Metal GPU access, or choose --core-only.")
    elif not external:
        print("Prepare the speech packages with setup.py install.")
    print("Speech runtime:", "ready" if ready else "needs attention", f"({interpreter})")
    if not ready and external:
        print("Repair REEL_ARCHIVE_ASR_PYTHON or unset it to use the managed environment.")

    cached = check_python(interpreter, CHECK_WEIGHTS)[0]
    if not cached:
        print("Parakeet Ultra requires a pinned download of about 2.51 GB if absent from the model cache.",
              flush=True)
        if install and ready:
            subprocess.run([interpreter, "-B", "-c", FETCH_WEIGHTS], cwd=SCRIPTS, check=True)
            cached = check_python(interpreter, CHECK_WEIGHTS)[0]
    print("Speech model:", "cached" if cached else "cache unconfirmed")
    return ready and cached


def prepare(runtime, args, install):
    python = runtime / "bin/python"
    if install:
        python = provision_python(runtime)
    available = (runtime / "pyvenv.cfg").is_file() and check_python(python, CHECK_PYTHON)[0]
    downloader = available and check_python(python, CHECK_DOWNLOADER)[0]
    if install and available and not downloader:
        subprocess.run([python, "-m", "pip", "install", "yt-dlp"], check=True)
        downloader = check_python(python, CHECK_DOWNLOADER)[0]
    print("Capture Python:", python, "(ready)" if available else "(needs setup)")
    print("Instagram downloader:", "ready" if downloader else "run setup.py install to prepare yt-dlp")
    if args.core_only:
        print("Speech: skipped by request")
    elif (platform.system(), platform.machine()) != ("Darwin", "arm64"):
        print("Speech: Parakeet Ultra requires an Apple Silicon Mac; video, statistics, frames and OCR are available with their dependencies.")
    else:
        return speech(python, install) and downloader
    return downloader


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", nargs="?", choices=["doctor", "install"], default="doctor")
    parser.add_argument("--core-only", action="store_true", help="Prepare video, statistics, frames and OCR only")
    parser.add_argument("--system", action="store_true", help="Install missing media tools or OCR data with Homebrew or apt")
    parser.add_argument("--ocr-language", default="auto", help="Check a specific Tesseract language, e.g. rus+eng")
    args = parser.parse_args(argv)
    if args.system and args.action != "install":
        parser.error("--system requires install")
    if platform.system() not in {"Darwin", "Linux"}:
        parser.exit(1, "Reel Capture supports macOS and Linux. On Windows use a Linux environment.\n")
    if sys.version_info < (3, 11):
        for candidate in ("python3.12", "python3.11"):
            executable = shutil.which(candidate)
            if executable and check_python(executable, CHECK_PYTHON)[0]:
                os.execv(executable, [executable, __file__, *sys.argv[1:]])
        parser.exit(1, "Install Python 3.11+ with venv support, then rerun setup.\n")
    try:
        tools_ready = system_tools(args.ocr_language, install=args.system)
        if args.action == "install" and tools_ready:
            from reel_archive.archive import lock
            RUNTIME.parent.mkdir(parents=True, exist_ok=True)
            with lock(RUNTIME.parent / "setup.lock"):
                python_ready = prepare(RUNTIME, args, install=True)
        else:
            python_ready = prepare(RUNTIME, args, install=False)
        if tools_ready and python_ready:
            print("Ready for capture.")
            return 0
        if not tools_ready:
            print("Install the listed system dependencies, then rerun setup with the same options.")
    except (OSError, ValueError, subprocess.CalledProcessError) as exc:
        print(f"Setup could not finish: {exc}. Correct the reported issue and rerun install.", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
