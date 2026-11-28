import array
import contextlib
import hashlib
import io
import json
import os
import shutil
import wave
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

SKILLS = Path(__file__).resolve().parents[1] / "skills"
CAPTURE = SKILLS / "reel-capture/scripts"
sys.path.insert(0, str(CAPTURE))
sys.path.insert(0, str(SKILLS / "reels-settings/scripts"))
sys.path.insert(0, str(SKILLS / "reel-breakdown/scripts"))
import analysis_packet
import analyze
import preferences
from reel_archive.archive import select_archive


class BreakdownTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.project = Path(tmp.name).resolve()
        self.env = patch.dict(os.environ, {"XDG_CONFIG_HOME": str(self.project / "config")})
        self.env.start()
        self.addCleanup(self.env.stop)
        self.archive = select_archive(self.project, "project", "clips")
        self.folder = self.archive / "@editor" / "Reel1"
        self.folder.mkdir(parents=True)
        (self.folder / "speech").mkdir()
        self.srt = self.folder / "speech/speech.srt"
        self.srt.write_text("1\n00:00:00,000 --> 00:00:04,000\nHello\n")
        (self.folder / "media.mp4").write_bytes(b"video")
        self.manifest = {"media": {"file": "media.mp4", "duration": 10, "has_audio": True},
                         "speech": {"path": "speech.srt", "status": "complete"}}
        (self.folder / "manifest.json").write_text(json.dumps(self.manifest))
        self.job = self.project / "job.json"
        self.body = self.project / "body.md"
        self.body.write_text("A completed report.")

    def packet(self, *flags):
        with patch.object(sys, "argv", ["analysis_packet.py", "--url", "https://www.instagram.com/reel/Reel1/",
                                        "--project", str(self.project), *map(str, flags)]):
            with contextlib.redirect_stdout(io.StringIO()) as out:
                analysis_packet.main()
            return json.loads(out.getvalue())

    def prepare(self, direction):
        return self.packet("prepare", "--question", "Review", "--executor", "agent", "--direction", direction,
                           "--language", "English", "--job", self.job, "--start", 2, "--end", 8)

    def save(self):
        return Path(self.packet("save", "--job", self.job, "--body", self.body)["report"])

    def test_history_and_changed_sources(self):
        self.prepare("structure=brief")
        first = self.save()
        second = self.save()
        self.assertNotEqual(first, second)
        self.assertEqual(self.packet("inspect")["reports"][0]["range"], [2, 8])
        self.srt.write_text("new")
        self.assertEqual(self.packet("inspect")["reports"][0]["changed_sources"], ["speech"])
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            self.save()
        self.assertEqual(len(list(first.parent.glob("*.md"))), 2)
        with patch.object(analysis_packet, "history", side_effect=AssertionError):
            self.assertNotIn("reports", self.packet("inspect", "--fresh"))
            self.prepare("visuals=detailed")
            self.srt.unlink()
            self.assertTrue(self.save().exists())

    def test_capture_changes_require_an_explicit_choice_even_on_a_first_analysis(self):
        checksum = hashlib.sha256(self.srt.read_bytes()).hexdigest()
        self.manifest["speech"]["files"] = {"speech.srt": checksum}
        (self.folder / "manifest.json").write_text(json.dumps(self.manifest))
        self.srt.write_text("A corrected transcript")
        self.assertIn("speech", self.packet("inspect", "--fresh")["capture_changes"])
        with self.assertRaises(SystemExit) as blocked:
            self.prepare("structure=detailed")
        self.assertEqual(blocked.exception.code, 3)
        self.assertFalse(self.job.exists())
        self.prepare("visuals=brief")
        self.packet("prepare", "--question", "Use corrected speech", "--language", "English",
                    "--executor", "local", "--direction", "structure=detailed", "--job", self.job,
                    "--accept-changed")
        self.assertIn("speech", json.loads(self.job.read_text())["capture_changes"])

    def test_scoped_frames_and_explicit_partial_reuse(self):
        visual = self.folder / "visual"
        visual.mkdir()
        frames = [{"file": "one.jpg", "time": 3}, {"file": "two.jpg", "time": 9}]
        for f in frames:
            (visual / f["file"]).write_bytes(b"frame")
        self.manifest["visual"] = {"frames": frames}
        (self.folder / "manifest.json").write_text(json.dumps(self.manifest))
        self.prepare("visuals=annotated")
        self.assertEqual(len(json.loads(self.job.read_text())["files"]["frames"]), 1)
        self.body.write_text("Selected finding.\nPrivate unused finding.")
        report = self.save()
        (visual / "two.jpg").write_bytes(b"updated")
        self.assertEqual(self.packet("inspect")["reports"][0]["changed_sources"], [])
        self.packet("prepare", "--question", "Reuse first finding", "--language", "English",
                    "--executor", "local", "--direction", "visuals=annotated", "--job", self.job,
                    "--reused", report.name + ":7-7")
        job = json.loads(self.job.read_text())
        with patch.object(analyze, "observe", return_value=["Primary evidence"]), patch.object(
                analyze.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, "Report", "")) as run:
            body = analyze.analyze(job, {"directory": "/weights", "runtime": "vision",
                                         "completion": "text"}, self.project)
        self.assertIn("Selected finding.", str(run.call_args))
        self.assertNotIn("Private unused finding.", str(run.call_args))
        self.assertNotIn("Private unused finding.", body)
        (visual / "one.jpg").unlink()
        self.assertIn("frames", self.packet("inspect", "--fresh")["capture_changes"])
        with self.assertRaises(SystemExit) as missing:
            self.prepare("visuals=annotated")
        self.assertEqual(missing.exception.code, 3)

    def test_project_precedence_and_one_off_survives_new_process(self):
        preferences.edit(self.project, "global", "executor", "local")
        preferences.edit(self.project, "project", "executor", "agent")
        preferences.edit(self.project, "project", "confirm_next_depth", True)
        show = subprocess.check_output([sys.executable, str(SKILLS / "reels-settings/scripts/preferences.py"), "--project",
                                        str(self.project), "show"])
        self.assertTrue(json.loads(show)["confirm_next_depth"])
        self.assertEqual(json.loads(show)["executor"], {"value": "agent", "source": "project"})
        preferences.edit(self.project, "project", "executor", None)
        self.assertEqual(preferences.show(self.project)["executor"]["source"], "global")
        self.assertEqual(preferences.show(self.project)["archive"]["path"], str(self.archive))

    def test_retimed_frame_blocks_save_and_invalidates_history_even_when_bytes_match(self):
        visual = self.folder / "visual"
        visual.mkdir()
        (visual / "first.jpg").write_bytes(b"same pixels")
        frame = {"file": "first.jpg", "time": 3}
        self.manifest["visual"] = {"frames": [frame]}
        manifest = self.folder / "manifest.json"
        manifest.write_text(json.dumps(self.manifest))
        self.prepare("visuals=annotated")
        report = self.save()
        frame["time"] = 3.5
        manifest.write_text(json.dumps(self.manifest))
        self.assertIn("frame_times", self.packet("inspect")["reports"][0]["changed_sources"])
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            self.save()
        self.assertEqual(list(report.parent.glob("*.md")), [report])

    def test_legacy_report_without_frame_times_requires_timing_verification(self):
        visual = self.folder / "visual"
        visual.mkdir()
        (visual / "one.jpg").write_bytes(b"frame")
        self.manifest["visual"] = {"frames": [{"file": "one.jpg", "time": 3}]}
        (self.folder / "manifest.json").write_text(json.dumps(self.manifest))
        self.prepare("visuals=annotated")
        path = self.save()
        header, body = path.read_text().split("\n", 1)
        metadata = json.loads(header[len(analysis_packet.HEADER):-4])
        metadata.pop("frame_times", None)
        metadata.pop("capture_provenance", None)
        path.write_text(analysis_packet.HEADER + json.dumps(metadata) + " -->\n" + body)
        previous = self.packet("inspect")["reports"][0]
        self.assertEqual(previous["unverified_sources"], ["frame_times"])
        self.assertEqual(previous["changed_sources"], [])

    def test_agent_range_job_only_exposes_overlapping_subtitles_and_ocr(self):
        rows = [(0, 2, "opening"), (1, 3, "crosses start"), (7, 9, "crosses end"), (8, 10, "closing")]
        visual = self.folder / "visual"
        visual.mkdir()
        entries = [{"start": s, "end": e, "text": text, "confidence": 83} for s, e, text in rows]
        (visual / "ocr.json").write_text(json.dumps({"segments": entries}))
        cues = "\n".join(f"{i}\n00:00:{s:02},000 --> 00:00:{e:02},000\n{text}\n" for i, (s, e, text) in enumerate(rows, 1))
        self.srt.write_text(cues)
        (visual / "captions.srt").write_text(cues)
        self.manifest["visual"] = {"on_screen_text": "ocr.json", "screen_captions": "captions.srt"}
        (self.folder / "manifest.json").write_text(json.dumps(self.manifest))
        self.prepare("hook=annotated")
        job = json.loads(self.job.read_text())
        for name in ("speech", "captions", "ocr"):
            self.assertNotIn(name, job["files"])
            self.assertEqual([x["text"] for x in job["timed_sources"][name]], ["crosses start", "crosses end"])
            self.assertEqual(job["timed_sources"][name][0]["start"], 1)
        self.assertEqual(job["timed_sources"]["ocr"][0]["confidence"], 83)
        self.assertNotIn("crosses start", self.save().read_text())  # temporary inputs stay outside report metadata

    def test_changed_audio_availability_invalidates_sound_analysis_only(self):
        self.prepare("visuals=brief")
        visuals = self.save()
        self.prepare("sound=brief")
        sound = self.save()
        self.manifest["metadata"] = {"audio_removed": True}
        (self.folder / "manifest.json").write_text(json.dumps(self.manifest))
        history = {r["file"]: r["changed_sources"] for r in self.packet("inspect")["reports"]}
        self.assertIn("audio_removed_by_instagram", history[sound.name])
        self.assertEqual(history[visuals.name], [])
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            self.save()

    def test_scoped_capture_provenance_must_match_the_state_accepted_at_prepare(self):
        manifest = self.folder / "manifest.json"
        source_digest = hashlib.sha256((self.folder / "media.mp4").read_bytes()).hexdigest()
        self.manifest["speech"]["key"] = [2, source_digest]
        manifest.write_text(json.dumps(self.manifest))
        self.prepare("visuals=brief")
        visual = self.save()
        self.prepare("structure=brief")
        speech = self.save()
        self.manifest["speech"]["key"][1] = "old-source-A"
        manifest.write_text(json.dumps(self.manifest))
        inspected = self.packet("inspect")
        changes = {r["file"]: r["changed_sources"] for r in inspected["reports"]}
        self.assertIn("speech", inspected["capture_changes"])
        self.assertEqual(changes[speech.name], ["speech"])
        self.assertEqual(changes[visual.name], [])
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            self.save()

        self.manifest["speech"].pop("key")
        manifest.write_text(json.dumps(self.manifest))
        changes = {r["file"]: r["changed_sources"] for r in self.packet("inspect")["reports"]}
        self.assertEqual(changes[speech.name], ["speech"])
        self.manifest["speech"]["key"] = [2, "old-source-A"]
        manifest.write_text(json.dumps(self.manifest))
        self.packet("prepare", "--question", "Use this transcript", "--executor", "agent",
                    "--direction", "structure=brief", "--language", "English", "--job", self.job, "--accept-changed")
        accepted = self.save()
        changes = {r["file"]: r["changed_sources"] for r in self.packet("inspect")["reports"]}
        self.assertEqual(changes[accepted.name], [])
        header, body = accepted.read_text().split("\n", 1)
        legacy_meta = json.loads(header[len(analysis_packet.HEADER):-4])
        legacy_meta.pop("capture_provenance")
        legacy = accepted.with_name("legacy.md")
        legacy.write_text(analysis_packet.HEADER + json.dumps(legacy_meta) + " -->\n" + body)
        previous = next(r for r in self.packet("inspect")["reports"] if r["file"] == legacy.name)
        self.assertEqual(previous["changed_sources"], [])
        self.assertEqual(previous["unverified_sources"], ["speech"])
        self.manifest["speech"]["key"][1] = "old-source-B"
        manifest.write_text(json.dumps(self.manifest))
        changes = {r["file"]: r["changed_sources"] for r in self.packet("inspect")["reports"]}
        self.assertEqual(changes[accepted.name], ["speech"])
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            self.save()
    def test_partial_reuse_history_identifies_the_changed_or_missing_dependency(self):
        self.prepare("visuals=brief")
        self.body.write_text("First finding.\nSecond finding.")
        source = self.save()
        independent = self.save()
        self.packet("prepare", "--question", "Revise first finding", "--executor", "agent", "--direction",
                    "visuals=brief", "--language", "English", "--job", self.job, "--reused", source.name + ":7-7")
        derived = self.save()
        def changes():
            return {r["file"]: r["changed_sources"] for r in self.packet("inspect")["reports"]}
        self.assertEqual(changes()[derived.name], [])
        original = source.read_text()
        source.write_text(original.replace("First finding.", "Updated finding."))
        self.assertEqual(changes()[derived.name], ["reused:" + source.name])
        self.assertEqual(changes()[independent.name], [])
        source.write_text(original)
        self.assertEqual(changes()[derived.name], [])
        source.unlink()
        self.assertEqual(changes()[derived.name], ["reused:" + source.name])
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            self.save()

    @unittest.skipUnless(shutil.which("ffmpeg"), "FFmpeg required")
    def test_local_inputs_cover_requested_range_with_separate_audio(self):
        video = self.folder / "media.mp4"
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i",
                        "color=blue:s=64x96:r=10:d=4", "-f", "lavfi", "-i",
                        "sine=duration=4", "-c:v", "mpeg4", "-c:a", "aac", str(video)], check=True)
        evidence = []
        def inspect(prompt, flag, source):
            self.assertTrue(source.is_file())
            if flag == "--audio":
                with wave.open(str(source)) as track:
                    self.assertAlmostEqual(track.getnframes() / track.getframerate(), 2, places=1)
            evidence.append((flag, prompt))
            return "Observed."
        job = {"files": {"media": str(video)}, "range": [1, 3], "has_audio": True,
               "directions": {"delivery": "detailed"}}
        notes = analyze.observe(job, self.project, inspect)
        self.assertEqual([flag for flag, _ in evidence], ["--audio", "--image"])
        self.assertIn("1.000", evidence[1][1])
        self.assertIn("00:01.000–00:03.000", notes[0])

    def test_chat_banner_cannot_be_published_as_local_analysis(self):
        self.prepare("structure=brief")
        job = json.loads(self.job.read_text())
        banner = "Running in chat mode, available commands:"
        runtime = {"directory": "/weights", "runtime": "vision", "completion": "text"}
        with patch.object(analyze, "observe", return_value=["Timed note"]), patch.object(
                analyze.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, banner, "")):
            with self.assertRaisesRegex(ValueError, "final answer"):
                analyze.analyze(job, runtime, self.project)

    @unittest.skipUnless(shutil.which("ffmpeg"), "FFmpeg required")
    def test_structure_uses_audio_when_the_interval_has_no_speech_transcript(self):
        video = self.folder / "structure.mkv"
        subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=s=32x48:d=2",
                        "-f", "lavfi", "-i", "sine=duration=2", "-c:v", "ffv1",
                        "-c:a", "pcm_s16le", str(video)], check=True)
        self.srt.write_text("1\n00:00:00,000 --> 00:00:00,500\nOpening only\n")
        for speech in (None, str(self.srt)):
            with self.subTest(speech=speech):
                modalities = []
                job = {"files": {"media": str(video), "speech": speech}, "has_audio": True,
                       "directions": {"structure": "brief"}, "range": [1, 2]}
                analyze.observe(job, self.project, lambda _, mode, path: modalities.append(mode) or "Observed.")
                self.assertIn("--audio", modalities)

    @unittest.skipUnless(shutil.which("ffmpeg"), "FFmpeg required")
    def test_fractional_frame_rate_with_delayed_video_uses_container_clock(self):
        video = self.folder / "delayed.mp4"
        subprocess.run(["ffmpeg", "-v", "error", "-itsoffset", "0.356", "-f", "lavfi", "-i",
                        "color=s=32x48:r=30000/1001:d=3", "-f", "lavfi", "-i", "sine=duration=4.35",
                        "-c:v", "mpeg4", "-c:a", "aac", "-output_ts_offset", "5.123", str(video)], check=True)
        job = {"files": {"media": str(video)}, "has_audio": True, "directions": {"visuals": "brief"}}
        for start, end, expected in [(0, .15, None), (.91, 2.111, "--image"), (3.7, 4, None)]:
            with self.subTest(start=start):
                modes = []
                analyze.observe(dict(job, range=[start, end]), self.project,
                                lambda prompt, flag=None, path=None: modes.append(flag) or "Observed.")
                self.assertEqual(set(modes), {expected})

    def test_audio_tail_after_final_frame_with_legacy_ffprobe_duration(self):
        def old_probe(command, **kwargs):
            self.assertEqual(command[0], "ffprobe")
            # Older FFprobe builds expose the duration under this field when requested.
            selection = command[command.index("-show_entries") + 1]
            frame = {"best_effort_timestamp_time": "5.000000"}
            if "pkt_duration_time" in selection:
                frame["pkt_duration_time"] = "0.040000"
            output = {"format": {"start_time": "5"}, "frames": [frame]}
            return subprocess.CompletedProcess(command, 0, json.dumps(output), "")
        job = {"files": {"media": "legacy.mp4"}, "has_audio": True, "directions": {"visuals": "brief"}, "range": [.1, 1]}
        with patch("analyze.subprocess.run", side_effect=old_probe):
            notes = analyze.observe(job, self.project, lambda prompt: "No video frame.")
        self.assertEqual(len(notes), 1)
        self.assertIn("No video frame.", notes[0])

    @unittest.skipUnless(shutil.which("ffmpeg"), "FFmpeg required")
    def test_local_visual_interval_includes_displayed_frame_and_excludes_the_next_cut(self):
        video = self.folder / "cut.mkv"
        subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=blue:s=32x48:r=25:d=2",
                        "-f", "lavfi", "-i", "color=red:s=32x48:r=25:d=1",
                        "-filter_complex", "[0:v][1:v]concat=n=2:v=1:a=0", "-c:v", "ffv1",
                        "-output_ts_offset", "5", str(video)], check=True)
        job = {"files": {"media": str(video)}, "has_audio": False, "directions": {"visuals": "annotated"}}
        def inspect(prompt, flag, sheet):
            pixels = subprocess.check_output(["ffmpeg", "-v", "error", "-i", str(sheet), "-vf",
                                              "format=rgb24,scale=4:3:flags=neighbor", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"])
            for tile in range(0, len(pixels), 3):
                red, _, blue = pixels[tile:tile+3]
                if max(red, blue) > 80:
                    colors.append("red" if red > blue else "blue")
            prompts.append(prompt)
            return "Observed."
        for end, expected in [(1.999, ["blue"]), (2, ["blue"]), (2.03, ["blue", "red"])]:
            with self.subTest(end=end):
                prompts, colors = [], []
                analyze.observe(dict(job, range=[1.961, end]), self.project, inspect)
                self.assertEqual(colors, expected)
                self.assertIn("1.960", prompts[0])  # presentation time of the opening image

    @unittest.skipUnless(shutil.which("ffmpeg"), "FFmpeg required")
    def test_long_audio_preserves_a_tone_across_chunk_boundary_and_final_silence(self):
        video = self.folder / "long.mkv"
        subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=s=32x32:r=1:d=26",
                        "-itsoffset", "12.250", "-f", "lavfi", "-i", "sine=duration=0.5",
                        "-c:v", "ffv1", "-c:a", "pcm_s16le", str(video)], check=True)
        chunks = []
        def inspect(prompt, flag, wav):
            with wave.open(str(wav)) as track:
                chunks.append(array.array("h", track.readframes(track.getnframes())))
            return "Observed."
        analyze.observe({"files": {"media": str(video)}, "range": [.5, 25.25], "has_audio": True,
                         "directions": {"sound": "brief"}}, self.project, inspect)
        self.assertEqual([len(chunk) for chunk in chunks], [192000, 192000, 12000])
        self.assertTrue(any(chunks[0][-4000:]))
        self.assertFalse(any(chunks[0][:-4016]))
        self.assertTrue(any(chunks[1][:4000]))
        self.assertFalse(any(chunks[1][4016:]))
        self.assertFalse(any(chunks[2]))

    @unittest.skipUnless(shutil.which("ffmpeg"), "FFmpeg required")
    def test_offset_audio_includes_leading_and_trailing_silence_on_reel_clock(self):
        video = self.folder / "offset.mkv"
        subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=s=32x32:d=4",
                        "-itsoffset", "2.2", "-f", "lavfi", "-i", "sine=duration=0.5",
                        "-c:v", "ffv1", "-c:a", "pcm_s16le", "-output_ts_offset", "5", str(video)], check=True)
        job = {"files": {"media": str(video)}, "has_audio": True, "directions": {"sound": "annotated"}}
        def audio(prompt, flag, path):
            with wave.open(str(path), "rb") as track:
                self.assertEqual(track.getframerate(), 16000)
                samples = array.array("h", track.readframes(track.getnframes()))
            self.assertEqual(len(samples), round((end - start) * 16000))
            if onset is None:
                self.assertFalse(any(samples))
            else:
                audible = [i / 16000 for i, v in enumerate(samples) if abs(v) > 32]
                self.assertAlmostEqual(audible[0], onset, delta=0.001)
                self.assertAlmostEqual(audible[-1], onset + .5, delta=0.001)
            return "Observed."
        for start, end, onset in [(1, 3.5, 1.2), (0, 1, None), (3, 4, None)]:
            with self.subTest(start=start):
                analyze.observe(dict(job, range=[start, end]), self.project, audio)

    def test_switch_within_scope_preserves_the_previous_archive(self):
        other = self.project / "other"
        other.mkdir()
        shutil.copyfile(self.archive / ".reel-archive-format.json", other / ".reel-archive-format.json")
        command = [sys.executable, str(SKILLS / "reels-settings/scripts/preferences.py"),
                   "--project", str(self.project), "archive", "project", "--name", "other"]
        self.assertEqual(json.loads(subprocess.check_output(command))["archive"]["path"], str(other))
        self.assertTrue((self.folder / "media.mp4").exists())
        self.assertFalse((other / "@editor").exists())

    def test_relevant_subtitles_and_invalid_range(self):
        self.assertIn("Hello", analyze.timed_text({"speech": str(self.srt)}, 3, 5))
        self.assertEqual(analyze.timed_text({"speech": str(self.srt)}, 4, 5), "")
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            self.packet("prepare", "--question", "Review", "--language", "English", "--executor", "local",
                        "--direction", "sound=brief", "--job", self.job, "--end", "nan")
        self.assertFalse(self.job.exists())
