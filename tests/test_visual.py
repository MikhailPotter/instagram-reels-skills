import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills/reel-capture/scripts"))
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

    def test_small_changing_interface_labels_stay_out_of_screen_subtitles(self):
        lines = [
            dict(text=text, start=start, end=start+0.2, bbox=[0.3, 0.7, 0.6, 0.71], confidence=90)
            for text, start in [("Pull requests 11", 0), ("Pull requests 12", 0.2)]
        ]
        stage._classify(lines)
        self.assertEqual([line["kind"] for line in lines], ["other_text", "other_text"])

    def test_keyframe_budget_keeps_opening_and_ending_amid_dense_changes(self):
        samples, segments = [], []
        for i in range(225):
            image = self.root / f"{i*200:012d}.jpg"
            image.with_suffix(".ppm").write_bytes(bytes([i % 2 * 255]) * (stage.THUMB_SIZE**2 * 3))
            samples.append(image)
            segments.append(dict(text=f"Price {i}", start=i/5, end=(i+1)/5,
                                 kind="other_text", bbox=[0.2, 0.4, 0.6, 0.45], confidence=90))
        frames = stage._select(samples, segments)
        self.assertLessEqual(len(frames), 31)
        self.assertEqual((frames[0][0], frames[-1][0]), (0, 44.8))

    def make_clip(self, source, extra=()):
        command("ffmpeg", "-v", "error", "-f", "lavfi", "-i", source, *extra,
                "-c:v", "mpeg4", "-g", "200", "-q:v", "3", self.media)

    def test_single_frame_and_unavailable_language(self):
        self.make_clip("color=c=red:s=180x320:r=10:d=0.1")
        result = stage.visual(self.media, self.out, 0.1, "missing_model")
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["screen_status"], "unavailable")
        self.assertFalse(result["retryable"])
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
            self.assertEqual(stage.visual_key("auto")["languages"], "eng+rus+deu")
            setting, notes = stage._language_settings("eng+absent")
            self.assertEqual(setting["languages"], "eng")
            self.assertEqual(setting["readiness"], "partial")
            self.assertIn("absent", notes[0])

    def test_key_changes_when_a_model_is_installed(self):
        packs = ["eng"]
        def query(args):
            if "--version" in args:
                return "Tesseract test version"
            return "Available languages\n" + "\n".join(packs)
        with mock.patch.object(stage.shutil, "which", return_value="tesseract"), \
             mock.patch.object(stage, "_run", side_effect=query):
            explicit = stage.visual_key("eng+rus")
            automatic = stage.visual_key("auto")
            packs.append("rus")
            self.assertNotEqual(explicit, stage.visual_key("eng+rus"))
            self.assertNotEqual(automatic, stage.visual_key("auto"))
            self.assertEqual(stage.visual_key("eng+rus")["readiness"], "ready")

    def test_retry_recognizes_only_failed_images_and_reuses_sheet(self):
        self.make_clip("testsrc2=s=180x320:r=10:d=1.2")
        settings = {"languages": "eng", "readiness": "ready", "engine_version": "test"}
        failed = {"000000000400", "000000000800"}
        def flaky_ocr(path, lang):
            if path.stem in failed:
                raise RuntimeError("OCR interrupted")
            return []
        with mock.patch.object(stage, "_language_settings", return_value=(settings, [])), \
             mock.patch.object(stage, "_ocr", side_effect=flaky_ocr):
            first = stage.visual(self.media, self.out, 1.2, "eng")
        self.assertEqual(first["screen_status"], "partial")
        self.assertTrue(first["retryable"])
        before = {p.relative_to(self.out): p.stat().st_mtime_ns for p in self.out.rglob("*") if p.is_file()}
        retry = self.root/"retry"
        with mock.patch.object(stage, "_language_settings", return_value=(settings, [])), \
             mock.patch.object(stage, "_extract", side_effect=AssertionError("unexpected decode")), \
             mock.patch.object(stage, "_sheet", side_effect=AssertionError("unexpected contact sheet")), \
             mock.patch.object(stage, "_ocr", return_value=[]) as recognize:
            recovered = stage.visual(self.media, retry, 1.2, "eng", previous=self.out)
        self.assertEqual({c.args[0].stem for c in recognize.call_args_list}, failed)
        self.assertEqual(recovered["screen_status"], "no_captions_detected")
        self.assertEqual(recovered["status"], "complete")
        self.assertFalse(recovered["retryable"])
        self.assertFalse((retry/stage.CACHE_DIR).exists())
        self.assertEqual(first["frames"], recovered["frames"])
        for name in ["contact-sheet.jpg", *(f["file"] for f in first["frames"])]:
            self.assertEqual((self.out/name).stat().st_mtime_ns, (retry/name).stat().st_mtime_ns)
        self.assertEqual(before, {p.relative_to(self.out): p.stat().st_mtime_ns
                                  for p in self.out.rglob("*") if p.is_file()})

    def test_installing_missing_language_reuses_samples_and_updates_caption_artifacts(self):
        self.make_clip("color=c=blue:s=180x320:r=10:d=1")
        new = {"languages": "rus", "engine_version": "test", "readiness": "ready"}
        before = stage.visual(self.media, self.out, 1, "not_installed")
        self.assertFalse(before["retryable"])
        line = {"text": "Теперь всё работает", "bbox": [.25, .7, .74, .78], "confidence": 99}
        retry = self.root/"after-install"
        with mock.patch.object(stage, "_language_settings", return_value=(new, [])), \
             mock.patch.object(stage, "_extract", side_effect=AssertionError("unexpected decode")), \
             mock.patch.object(stage, "_sheet", side_effect=AssertionError("unexpected contact sheet")), \
             mock.patch.object(stage, "_ocr", return_value=[line]):
            after = stage.visual(self.media, retry, 1, "rus", previous=self.out)
        self.assertEqual(after["screen_status"], "complete")
        self.assertIn(line["text"], (retry/after["screen_captions"]).read_text())
        self.assertEqual(json.loads((retry/after["on_screen_text"]).read_text())["languages_used"], "rus")

    def test_degraded_ocr_keeps_earlier_readings_and_retries_only_missing_updates(self):
        self.make_clip("testsrc2=s=180x320:r=10:d=1")
        settings = {"languages": "eng", "readiness": "partial", "engine_version": "old"}
        old_line = {"text": "Earlier English caption", "bbox": [.25, .7, .75, .78], "confidence": 96}
        new_line = {**old_line, "text": "Теперь это обновлено"}
        with mock.patch.object(stage, "_language_settings", return_value=(settings, ["Missing rus"])), \
             mock.patch.object(stage, "_ocr", return_value=[old_line]):
            stage.visual(self.media, self.out, 1, "eng+rus")
        original = (self.out/"screen-captions.srt").read_bytes()
        self.assertIn(old_line["text"].encode(), original)

        # A saved archive from before per-image recognition settings were recorded.
        file = self.out/stage.CACHE_DIR/"cache.json"
        cache = json.loads(file.read_text())
        cache["recognized"] = {digest: r["lines"] for digest, r in cache.pop("readings").items()}
        cache["recognition_key"] = [stage.OCR_REVISION, "old", "eng"]
        file.write_text(json.dumps(cache))
        next_settings = {"languages": "eng+rus", "readiness": "ready", "engine_version": "new"}
        retry = self.root/"all-failed"
        with mock.patch.object(stage, "_language_settings", return_value=(next_settings, [])), \
             mock.patch.object(stage, "_ocr", side_effect=RuntimeError("OCR failed")):
            result = stage.visual(self.media, retry, 1, "eng+rus", previous=self.out)
        self.assertEqual(result["screen_status"], "partial")
        self.assertEqual(result["languages"], "eng")
        self.assertTrue(result["used_previous_ocr_cache"])
        self.assertTrue(result["retryable"])
        self.assertEqual((retry/"screen-captions.srt").read_bytes(), original)
        retained = json.loads((retry/"on-screen-text.json").read_text())["retained_ocr"]
        self.assertEqual([(r["languages"], r["engine"]) for r in retained], [("eng", "old")])
        self.assertEqual(len(retained[0]["times"]), result["sample_count"])

        failed = "000000000400"
        def one_failure(path, lang):
            if path.stem == failed:
                raise RuntimeError("Interrupted")
            return [new_line]

        partial = self.root/"one-failure"
        with mock.patch.object(stage, "_language_settings", return_value=(next_settings, [])), \
             mock.patch.object(stage, "_ocr", side_effect=one_failure):
            result = stage.visual(self.media, partial, 1, "eng+rus", previous=retry)
        srt = (partial/"screen-captions.srt").read_text()
        self.assertIn(new_line["text"], srt)
        self.assertIn(old_line["text"], srt)
        retained = json.loads((partial/"on-screen-text.json").read_text())["retained_ocr"]
        self.assertEqual(retained[0]["times"], [0.4])
        with mock.patch.object(stage, "_language_settings", return_value=(next_settings, [])), \
             mock.patch.object(stage, "_ocr", return_value=[new_line]) as update:
            result = stage.visual(self.media, self.root/"complete", 1, "eng+rus", previous=partial)
        self.assertEqual([call.args[0].stem for call in update.call_args_list], [failed])
        self.assertEqual(result["status"], "complete")

    def test_first_sheet_failure_preserves_ocr_and_frames_and_resumes(self):
        self.make_clip("testsrc2=s=180x320:r=10:d=1")
        settings = {"languages": "eng", "readiness": "ready", "engine_version": "test"}
        line = {"text": "Read this subtitle", "bbox": [.25, .7, .74, .78], "confidence": 97}
        def fail_sheet(out, selected, work, indices):
            (out/"contact-sheet.jpg").write_bytes(b"unfinished jpeg")
            raise RuntimeError("FFmpeg interrupted")
        with mock.patch.object(stage, "_language_settings", return_value=(settings, [])), \
             mock.patch.object(stage, "_ocr", return_value=[line]), \
             mock.patch.object(stage, "_sheet", side_effect=fail_sheet):
            first = stage.visual(self.media, self.out, 1, "eng")
        self.assertEqual(first["status"], "partial")
        self.assertTrue(first["retryable"])
        self.assertIsNone(first["contact_sheet"])
        self.assertFalse((self.out/"contact-sheet.jpg").exists())
        self.assertEqual(first["screen_status"], "complete")
        self.assertIn(line["text"], (self.out/first["screen_captions"]).read_text())
        self.assertTrue((self.out/first["on_screen_text"]).is_file())
        for frame in first["frames"]:
            self.assertTrue((self.out/frame["file"]).is_file())
        replay = self.root/"with-sheet"
        with mock.patch.object(stage, "_language_settings", return_value=(settings, [])), \
             mock.patch.object(stage, "_extract", side_effect=AssertionError("unexpected decode")), \
             mock.patch.object(stage, "_ocr", side_effect=AssertionError("unexpected OCR")):
            restored = stage.visual(self.media, replay, 1, "eng", previous=self.out)
        self.assertEqual(restored["status"], "complete")
        self.assertEqual((replay/restored["contact_sheet"]).read_bytes()[:2], b"\xff\xd8")
        self.assertEqual(restored["frames"], first["frames"])

    def test_complete_legacy_sheet_survives_failed_replacement_with_new_evidence(self):
        self.make_clip("color=c=gray:s=180x320:r=10:d=1",
                       ["-vf", "drawbox=x=30:y=35:w=12:h=12:color=black:t=fill:enable='between(t,0.35,0.55)'"])
        settings = {"languages": "eng", "readiness": "ready"}
        with mock.patch.object(stage, "_language_settings", return_value=(settings, [])), \
             mock.patch.object(stage, "_ocr", return_value=[]):
            before = stage.visual(self.media, self.out, 1, "eng")
        self.assertEqual(before["status"], "complete")
        self.assertFalse((self.out/stage.CACHE_DIR).exists())
        # Previous public format, with its only integrity record in stage.json.
        before.pop("contact_sheet_status")
        before.pop("used_previous_ocr_cache")
        before["key"] = [2, stage._digest(self.media), {"revision": 3}]
        before["files"] = {p.relative_to(self.out).as_posix(): stage._digest(p)
                           for p in self.out.rglob("*") if p.is_file()}
        (self.out/"stage.json").write_text(json.dumps(before))
        self.assertEqual(len(before["frames"]), 2)
        def recognize(path, lang):
            if path.stem == "000000000400":
                return [{"text": "$19", "bbox": [.1, .1, .2, .2], "confidence": 99},
                        {"text": "A new caption", "bbox": [.25, .7, .75, .78], "confidence": 99}]
            return []
        failed = self.root/"old-sheet-with-new-frames"
        with mock.patch.object(stage, "_language_settings", return_value=(settings, [])), \
             mock.patch.object(stage, "_ocr", side_effect=recognize), \
             mock.patch.object(stage, "_sheet", side_effect=RuntimeError("Interrupted")):
            partial = stage.visual(self.media, failed, 1, "eng", previous=self.out)
        self.assertEqual(partial["contact_sheet_status"], "retained")
        self.assertEqual(partial["contact_sheet_frames"], [])
        self.assertEqual(partial["screen_status"], "complete")
        self.assertFalse(partial["used_previous_ocr_cache"])
        self.assertIn("A new caption", (failed/partial["screen_captions"]).read_text())
        self.assertEqual((self.out/"contact-sheet.jpg").read_bytes(), (failed/"contact-sheet.jpg").read_bytes())
        self.assertIn(0.4, [f["time"] for f in partial["frames"]])
        retry = self.root/"with-text"
        with mock.patch.object(stage, "_language_settings", return_value=(settings, [])), \
             mock.patch.object(stage, "_extract", side_effect=AssertionError("unexpected decode")), \
             mock.patch.object(stage, "_sheet", wraps=stage._sheet) as sheet, \
             mock.patch.object(stage, "_ocr", side_effect=AssertionError("unexpected OCR")):
            after = stage.visual(self.media, retry, 1, "eng", previous=failed)
        sheet.assert_called_once()
        self.assertEqual(after["status"], "complete")
        self.assertIn(0.4, [f["time"] for f in after["frames"]])
        self.assertNotEqual((retry/"contact-sheet.jpg").read_bytes(), (self.out/"contact-sheet.jpg").read_bytes())

    def test_corrupt_cached_sample_triggers_a_new_decode(self):
        self.make_clip("color=c=gray:s=160x160:r=10:d=0.4")
        stage.visual(self.media, self.out, 0.4, "missing")
        next((self.out/stage.CACHE_DIR/"samples").glob("*.jpg")).write_bytes(b"broken")
        with mock.patch.object(stage, "_extract", wraps=stage._extract) as extraction:
            replay = stage.visual(self.media, self.root/"repaired", 0.4, "missing", previous=self.out)
        extraction.assert_called_once()
        self.assertEqual(len(replay["frames"]), 2)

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
