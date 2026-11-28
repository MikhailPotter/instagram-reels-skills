"""Prepare and verify the optional Apple Silicon Gemma 4 E4B runtime."""
import argparse
import hashlib
import json
import os
import platform
import shutil
import tempfile
from pathlib import Path
from urllib.request import urlopen

REVISION = "4b4a2c1d584be7264f87aac328a1bc739ce81b6c"
BASE = f"https://huggingface.co/google/gemma-4-E4B-it-qat-q4_0-gguf/resolve/{REVISION}"
WEIGHTS = {
    "gemma-4-E4B_q4_0-it.gguf": "676c35070db6dbe52f93e9c864ee0fba4eddea94b9c875d9cb10daff453fbaee",
    "gemma-4-E4B-it-mmproj.gguf": "7498a37cb619e55f2fcf87eb931f56e99389ed6d432e4c5c66110694c0d65578",
}


def model_dir():
    return Path(os.getenv("REELS_GEMMA_DIR") or
                Path.home() / ".local/share/instagram-reels-skills/gemma-4-e4b").expanduser()


def verified(path, checksum):
    if not path.is_file():
        return False
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest() == checksum


def check(install=False):
    supported = platform.system() == "Darwin" and platform.machine() == "arm64"
    runtime = shutil.which(os.getenv("REELS_LLAMA_CLI") or "llama-mtmd-cli")
    directory = model_dir()
    missing = []
    for name, checksum in WEIGHTS.items():
        path = directory / name
        if verified(path, checksum):
            continue
        if install and supported:
            directory.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(dir=directory, delete=False) as stream:
                pending = Path(stream.name)
            try:
                with urlopen(f"{BASE}/{name}", timeout=120) as response, pending.open("wb") as out:
                    shutil.copyfileobj(response, out)
                if not verified(pending, checksum):
                    raise ValueError(f"Checksum mismatch for {name}")
                pending.replace(path)
            finally:
                pending.unlink(missing_ok=True)
        else:
            missing.append(name)
    completion = shutil.which(str(Path(runtime).with_name("llama-completion"))) if runtime else None
    ready = bool(supported and runtime and completion and shutil.which("ffmpeg") and not missing)
    return dict(ready=ready, supported=supported, runtime=runtime, completion=completion, directory=str(directory),
                ffmpeg=shutil.which("ffmpeg"), missing_weights=missing)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("doctor", "install"))
    try:
        status = check(parser.parse_args().action == "install")
        print(json.dumps(status))
        raise SystemExit(0 if status["ready"] else 2)
    except (OSError, ValueError) as error:
        parser.exit(1, f"{error}\n")
