"""Smoke-test the cached default speech model on an Apple Silicon Mac."""

import platform
import re
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills/archive-reel/scripts"))
from reel_archive.speech import DEFAULT_REVISION, transcribe


def main():
    if (platform.system(), platform.machine()) != ("Darwin", "arm64"):
        sys.exit("Run this check on an Apple Silicon Mac with the cached Parakeet Ultra model.")
    with tempfile.TemporaryDirectory() as temporary:
        root = Path(temporary)
        clip = root / "voice.aiff"
        subprocess.run(["say", "-v", "Samantha", "-o", str(clip),
                        "The camera records the ocean waves."], check=True, timeout=30)
        out = root / "speech"
        result = transcribe(clip, out)
        if result["status"] != "complete" or result["revision"] != DEFAULT_REVISION:
            sys.exit(f"Default Parakeet Ultra recognition failed: {result}")
        subtitles = (out / result["path"]).read_text(encoding="utf-8")
        words = set(re.findall(r"[a-z]+", subtitles.lower()))
        clock = r"\d{2}:\d{2}:\d{2},\d{3}"
        times = re.findall(rf"^({clock}) --> ({clock})$", subtitles, flags=re.MULTILINE)
        if (not {"camera", "ocean", "waves"}.issubset(words) or not times
                or len(times) != result["cue_count"] or any(start >= end for start, end in times)):
            sys.exit(f"Unexpected transcription: {subtitles}")
        print(f"Parakeet Ultra {result['revision']} produced {result['cue_count']} timed cue(s).")
        print(subtitles.strip())


if __name__ == "__main__":
    main()
