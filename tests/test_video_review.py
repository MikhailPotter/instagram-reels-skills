import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


CLI = Path(__file__).resolve().parents[1] / "standalone/video-review/scripts/video_review.py"


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg required")
class VideoReviewTests(unittest.TestCase):
    def test_video_end_is_independent_of_mux_offset_and_audio_tail(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            for label, extra in (("offset", ["-output_ts_offset", "5"]),
                                 ("tail", ["-f", "lavfi", "-i", "sine=duration=5", "-c:a", "pcm_s16le"])):
                with self.subTest(label=label):
                    clip = root / (label + ".mkv")
                    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i",
                                    "color=blue:s=64x64:r=2:d=2", *extra, "-c:v", "ffv1", str(clip)], check=True)
                    out = root / (label + "-end")
                    cmd = [sys.executable, str(CLI), "prepare", str(clip), "--ocr-language", "none",
                           "--no-transcript"]
                    subprocess.run([*cmd, "--start", "1.8", "--end", "5", "--out", str(out)],
                                   check=True, capture_output=True)
                    manifest = json.loads((out / "manifest.json").read_text())
                    self.assertEqual(manifest["range"]["end"], 2.0)
                    self.assertEqual([f["time"] for f in manifest["frames"]], [1.5])
                    rejected = subprocess.run([*cmd, "--start", "4", "--end", "5", "--out", str(root / "past")],
                                              capture_output=True, text=True)
                    self.assertNotEqual(rejected.returncode, 0)
                    self.assertIn("outside the video", rejected.stderr)
                    self.assertFalse((root / "past").exists())

    def test_range_between_frames_keeps_displayed_frame_and_original_timestamp(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            clip = root / "cut.mkv"
            subprocess.run([
                "ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=blue:s=64x64:r=2:d=1",
                "-f", "lavfi", "-i", "color=red:s=64x64:r=2:d=1",
                "-filter_complex", "[0:v][1:v]concat=n=2:v=1:a=0", "-c:v", "ffv1", str(clip),
            ], check=True)
            out = root / "review"
            subprocess.run([sys.executable, str(CLI), "prepare", str(clip),
                            "--start", "0.85", "--end", "0.99", "--out", str(out),
                            "--ocr-language", "none", "--no-transcript"], check=True, capture_output=True)
            manifest = json.loads((out / "manifest.json").read_text())
            self.assertEqual(manifest["range"], {"start": 0.85, "end": 0.99})
            self.assertEqual([frame["time"] for frame in manifest["frames"]], [0.5])
            frame = manifest["frames"][0]
            rgb = subprocess.check_output(["ffmpeg", "-v", "error", "-i", str(out / frame["file"]),
                                           "-vf", "scale=1:1", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"])
            self.assertGreater(rgb[2], rgb[0] + 100)
            self.assertIn("displayed at range start", (out / "timeline.md").read_text())

            # The single-frame command promises the first frame at or after the query.
            result = subprocess.check_output([sys.executable, str(CLI), "frame", str(clip),
                                              "--at", "0.85", "--out", str(root / "next.jpg")])
            self.assertEqual(json.loads(result)["time"], 1.0)

            # A range can be shorter than the source clock's millisecond tick.
            exact = root / "at-cut"
            subprocess.run([sys.executable, str(CLI), "prepare", str(clip), "--start", "1",
                            "--end", "1.0001", "--out", str(exact), "--no-transcript",
                            "--ocr-language", "none"], check=True, capture_output=True)
            frames = json.loads((exact / "manifest.json").read_text())["frames"]
            self.assertEqual([f["time"] for f in frames], [1.0])
