import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills/archive-reel/scripts"))
from reel_archive import visual as stage


def command(*args):
    return subprocess.run([str(a) for a in args], capture_output=True, check=True).stdout


def render_page(directory, name, caption, offer):
    # This tiny test fixture uses the PDF standard Helvetica font. pdftoppm is
    # optional for this OCR integration test and is not a runtime dependency.
    lines = [("PRICE $19", 59, 500), (caption, 74, 130)]
    if offer:
        lines.append(("SPECIAL OFFER", 55, 405))
    data = "\n".join(f"BT /F1 29 Tf {x} {y} Td ({text}) Tj ET" for text, x, y in lines)
    objects = ["<< /Type /Catalog /Pages 2 0 R >>",
               "<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
               "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 360 640] "
               "/Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
               "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
               f"<< /Length {len(data)} >>\nstream\n{data}\nendstream"]
    pdf = bytearray(b"%PDF-1.4\n")
    offsets = []
    for i, obj in enumerate(objects, 1):
        offsets.append(len(pdf))
        pdf.extend(f"{i} 0 obj\n{obj}\nendobj\n".encode())
    xref = len(pdf)
    pdf.extend(f"xref\n0 6\n0000000000 65535 f \n".encode())
    for offset in offsets:
        pdf.extend(f"{offset:010} 00000 n \n".encode())
    pdf.extend(f"trailer\n<< /Size 6 /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode())
    (directory/f"{name}.pdf").write_bytes(pdf)
    command("pdftoppm", "-singlefile", "-r", "72", directory/f"{name}.pdf", directory/name)
    return directory/f"{name}.ppm"


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "requires FFmpeg tools")
class VisualEvidenceTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.media = self.root/"clip.mp4"
        self.out = self.root/"stage"

    def make_clip(self, source, extra=()):
        command("ffmpeg", "-v", "error", "-f", "lavfi", "-i", source, *extra,
                "-c:v", "mpeg4", "-g", "200", "-q:v", "3", self.media)

    def test_single_frame_and_unavailable_language(self):
        self.make_clip("color=c=red:s=180x320:r=10:d=0.1")
        result = stage.visual(self.media, self.out, 0.1, "missing_model")
        self.assertEqual(result["status"], "partial")
        self.assertTrue(result["notes"])
        self.assertEqual(len(result["frames"]), 1)
        frame = result["frames"][0]
        self.assertIn("Opening", frame["reason"])
        self.assertIn("Ending", frame["reason"])
        self.assertEqual(frame["time"], 0)
        for name in (frame["file"], "contact-sheet.jpg"):
            self.assertEqual((self.out/name).read_bytes()[:2], b"\xff\xd8")
        self.assertEqual((self.out/"screen-captions.srt").read_text(), "")

    def test_localized_demonstration_between_cuts(self):
        self.make_clip("color=c=gray:s=180x320:r=10:d=1.2",
                       ["-vf", "drawbox=x=45:y=80:w=88:h=120:color=black:t=fill:enable='between(t,0.35,0.55)'"])
        result = stage.visual(self.media, self.out, 1.2, "missing_model")
        frames = {f["time"]: f["reason"] for f in result["frames"]}
        self.assertIn("Within-shot", frames[0.4])
        self.assertIn("Ending", frames[1.1])

    def test_rotation_metadata_produces_portrait_evidence(self):
        self.make_clip("color=c=green:s=320x180:r=10:d=0.3")
        rotated = self.root/"rotated.mp4"
        if b"-display_rotation" in command("ffmpeg", "-hide_banner", "-h", "full"):
            params = ["-display_rotation", "90", "-i", self.media]
        else:
            params = ["-i", self.media, "-metadata:s:v:0", "rotate=90"]
        command("ffmpeg", "-v", "error", *params, "-c", "copy", rotated)
        result = stage.visual(rotated, self.out, 0.3, "missing_model")
        dims = command("ffprobe", "-v", "error", "-show_entries", "stream=width,height", "-of",
                       "csv=p=0", self.out/result["frames"][0]["file"])
        self.assertEqual(dims.strip(), b"180,320")

    def test_off_grid_cut_preserves_presentation_time(self):
        # The video track starts after the audio track and contains a cut on
        # an odd tenth of a second between two grid samples.
        path = self.root/"offset.mkv"
        command("ffmpeg", "-v", "error", "-itsoffset", "0.3", "-f", "lavfi", "-i",
                "color=c=white:s=160x160:r=10:d=0.8", "-f", "lavfi", "-i", "anullsrc=r=48000",
                "-map", "0:v", "-map", "1:a", "-vf",
                "drawbox=x=0:y=0:w=iw:h=ih:color=black:t=fill:enable='gte(t,0.69)'",
                "-c:v", "mpeg4", "-c:a", "pcm_s16le", "-t", "1.2", path)
        result = stage.visual(path, self.out, 1.2, "missing_model")
        frames = {f["time"]: f["reason"] for f in result["frames"]}
        self.assertIn("Opening", frames[0.3])
        self.assertIn("Scene change", frames[0.7])
        self.assertIn("Ending", frames[1.0])

    def test_automatic_language_limit_and_partial_fallback(self):
        output = "Available languages\nosd\nequ\nsnum\neng\nrus\ndeu\nfra\n"
        with mock.patch.object(stage.shutil, "which", return_value="/usr/bin/tesseract"), \
             mock.patch.object(stage, "_run", return_value=output):
            notes = []
            self.assertEqual(stage._languages("auto", notes), "eng+rus+deu")
            self.assertEqual(notes, [])
            self.assertEqual(stage._languages("eng+absent", notes), "eng")
            self.assertIn("absent", notes[0])

    @unittest.skipUnless(shutil.which("pdftoppm") and shutil.which("tesseract"), "requires pdftoppm and OCR")
    def test_short_midshot_offer_and_separate_subtitle_track(self):
        if "eng" not in command("tesseract", "--list-langs").decode().splitlines():
            self.skipTest("requires Tesseract English data")
        baseline = render_page(self.root, "start", "Here we go", False)
        flash = render_page(self.root, "flash", "The next step", True)
        ending = render_page(self.root, "end", "The next step", False)
        for i in range(17):
            source = baseline if i < 6 else flash if i < 8 else ending
            os.link(source, self.root / f"sample-{i:03}.ppm")
        command("ffmpeg", "-v", "error", "-framerate", "10", "-start_number", "0", "-i",
                self.root/"sample-%03d.ppm", "-c:v", "libx264", "-g", "200", "-sc_threshold", "0",
                "-pix_fmt", "yuv420p", self.media)
        keyframes = command("ffprobe", "-v", "error", "-skip_frame", "nokey", "-select_streams",
                            "v:0", "-show_entries", "frame=pts_time", "-of", "csv=p=0", self.media)
        self.assertNotIn(b"0.600000", keyframes)
        result = stage.visual(self.media, self.out, 1.7, "eng")
        self.assertEqual(result["status"], "complete")
        evidence = json.loads((self.out/"on-screen-text.json").read_text())
        segments = evidence["segments"]
        offer = next(s for s in segments if "SPECIAL OFFER" in s["text"])
        self.assertEqual((offer["kind"], offer["start"], offer["end"]), ("other_text", 0.6, 0.8))
        self.assertIn("On-screen text changed", next(f["reason"] for f in result["frames"] if f["time"] == 0.6))
        self.assertTrue(any(s["kind"] == "other_text" and "$19" in s["text"] for s in segments))
        captions = (self.out/"screen-captions.srt").read_text()
        for phrase in ("Here we go", "The next step", "00:00:00,600", "00:00:01,700"):
            self.assertIn(phrase, captions)
        self.assertNotIn("$19", captions)
        self.assertNotIn("SPECIAL OFFER", captions)


if __name__ == "__main__":
    unittest.main()
