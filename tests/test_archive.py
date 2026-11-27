import json
import os
import sys
import tempfile
import unittest
from argparse import Namespace
from pathlib import Path
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1] / "skills/archive-reel/scripts"
sys.path.insert(0, str(SCRIPTS))
from reel_archive import archive, pipeline, source
from reel_archive.speech import DEFAULT_MODEL


class ArchiveChoiceTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        self.project = self.home / "project"
        self.project.mkdir()
        other = self.home / "shared-parent"
        other.mkdir()
        self.enterContext(patch.dict(os.environ, XDG_CONFIG_HOME=str(self.home / "settings"),
                                     REEL_ARCHIVE_SHARED_PARENT=str(other)))

    def test_project_prompts_and_remembers_custom_choice_without_shared_access(self):
        with self.assertRaises(archive.Choice) as error:
            archive.select_archive(self.project)
        self.assertEqual(error.exception.receipt["choice"], "archive_scope")
        with self.assertRaises(archive.Choice) as error:
            archive.select_archive(self.project, "project")
        self.assertEqual(error.exception.receipt["choice"], "archive_name")
        settings = self.home / "settings"
        settings.write_text("a project selection must never open the shared registry")
        root = archive.select_archive(self.project, "project", "my reels")
        self.assertEqual(root, self.project / "my reels")
        self.assertEqual(archive.select_archive(self.project), root)
        (self.project / archive.PROJECT_CONFIG).unlink()
        self.assertEqual(archive.select_archive(self.project, "project", "video_archive"), root)
        self.assertFalse((self.project / "video_archive").exists())

    def test_shared_registration_reused_by_another_project_only_after_choosing(self):
        selected = archive.select_archive(self.project, "shared", "shared reels")
        second = self.home / "second"
        second.mkdir()
        with self.assertRaises(archive.Choice) as asked:
            archive.select_archive(second)
        self.assertEqual(asked.exception.receipt["choice"], "archive_scope")
        self.assertEqual(archive.select_archive(second, "shared"), selected)
        isolated = archive.select_archive(second, "project", "local")
        self.assertEqual(archive.select_archive(second), isolated)
        self.assertNotEqual(selected, isolated)

    def test_existing_non_archive_contents_are_preserved(self):
        destination = self.project / "video_archive"
        destination.mkdir()
        (destination / "family.mp4").write_bytes(b"keep")
        with self.assertRaises(ValueError):
            archive.select_archive(self.project, "project", "video_archive")
        self.assertEqual((destination / "family.mp4").read_bytes(), b"keep")
        with self.assertRaises(ValueError):
            archive.select_archive(self.project, "project", "../escape")

    def test_shared_archive_recovers_custom_name_without_registry(self):
        shared = archive.select_archive(self.project, "shared", "saved reels")
        (self.home / "settings/instagram-reels-skills/shared.json").unlink()
        second = self.home / "second"
        second.mkdir()
        self.assertEqual(archive.select_archive(second, "shared"), shared)


class PacketTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.project = Path(tmp.name).resolve()
        self.root = archive.select_archive(self.project, "project", "video_archive")
        self.args = Namespace(url="https://www.instagram.com/reel/ReEl_1/", stats=None,
                              cookies=None, media=None, ocr_language="auto", model=DEFAULT_MODEL)
        self.author = None
        self.views = None
        self.fetch = self.enterContext(patch.object(source, "fetch", side_effect=self.fake_fetch))
        self.enterContext(patch.object(source, "probe", return_value=dict(duration=2, has_audio=True)))
        self.visual = self.enterContext(patch.object(pipeline, "visual", side_effect=self.fake_visual))
        self.speech = self.enterContext(patch.object(pipeline, "transcribe", side_effect=self.fake_speech))

    def fake_fetch(self, url, work, cookies, *, download):
        media = work / "media.mp4"
        if download:
            media.write_bytes(b"example")
        return {"media": str(media) if download else None,
                "metadata": {"author": self.author, "caption": "original text", "coauthors": ["member"]},
                "metrics": {"views": self.views, "likes": 0, "comments": 9}}

    @staticmethod
    def fake_visual(media, out, duration, languages, *, previous=None):
        (out / "screen-captions.srt").write_text("screen")
        (out / "on-screen-text.json").write_text("{}")
        return dict(status="complete", frames=[], screen_captions="screen-captions.srt",
                    on_screen_text="on-screen-text.json", notes=[])

    @staticmethod
    def fake_speech(media, out, model, has_audio, audio_removed):
        (out / "speech.srt").write_text("speech")
        return dict(status="complete", path="speech.srt", model=model, language="en")

    def run_item(self):
        return pipeline.process(self.root, self.args)

    def test_aliases_stats_history_unknown_author_and_reuse(self):
        first = self.run_item()
        old = Path(first["card"]).parent
        self.assertEqual(old.parent.name, "unknown-author")
        self.args.url = "https://www.instagram.com/other/reel/ReEl_1/?igsh=abc"
        with self.assertRaises(archive.Choice) as caught:
            self.run_item()
        saved = caught.exception.receipt["saved"]["metrics"]
        self.assertIsNone(saved["views"])
        self.assertEqual(saved["likes"], 0)
        self.args.stats = "saved"
        self.assertEqual(self.run_item()["card"], first["card"])
        self.fetch.assert_called_once()
        self.author, self.views = "Example", 8100
        self.args.stats = "refresh"
        found = Path(self.run_item()["card"]).parent
        self.assertFalse(old.exists())
        self.assertEqual(found.parent.name, "@example")
        self.assertFalse(self.fetch.call_args.kwargs["download"])
        self.views = None
        self.run_item()
        history = json.loads((found / "statistics.json").read_text())
        self.assertEqual([s["metrics"]["views"] for s in history], [None, 8100, None])
        self.visual.assert_called_once()
        self.speech.assert_called_once()
        self.assertIn("| Views | unavailable |", (found / "index.md").read_text())

    def test_corrupt_stage_rebuilds_only_that_stage(self):
        folder = Path(self.run_item()["card"]).parent
        (folder / "visual/screen-captions.srt").write_text("broken")
        self.args.stats = "saved"
        self.run_item()
        self.assertEqual(self.visual.call_count, 2)
        self.speech.assert_called_once()
        self.fetch.assert_called_once()

    def test_statistics_refresh_preserves_explicit_processing_choices(self):
        self.args.ocr_language, self.args.model = "eng", "custom-model"
        self.run_item()
        self.args.ocr_language = self.args.model = None
        self.args.stats = "refresh"
        folder = Path(self.run_item()["card"]).parent
        result = json.loads((folder / "manifest.json").read_text())
        self.assertEqual(result["settings"], {"ocr_language": "eng", "model": "custom-model"})
        self.visual.assert_called_once()
        self.speech.assert_called_once()

    def test_failed_new_model_keeps_last_successful_transcript(self):
        folder = Path(self.run_item()["card"]).parent
        self.args.stats, self.args.model = "saved", "missing-model"
        self.speech.side_effect = lambda *args: dict(status="unavailable", detail="Weights missing.")
        self.assertEqual(self.run_item()["status"], "partial")
        result = json.loads((folder / "manifest.json").read_text())["speech"]
        self.assertEqual(result["last_attempt"]["status"], "unavailable")
        self.assertEqual((folder / "speech/speech.srt").read_text(), "speech")
        self.assertEqual(result["model"], DEFAULT_MODEL)

    def test_missing_audio_removal_flag_preserves_earlier_evidence(self):
        self.assertTrue(pipeline._merge({"audio_removed": True}, {"audio_removed": None})["audio_removed"])
        self.assertFalse(pipeline._merge({"audio_removed": True}, {"audio_removed": False})["audio_removed"])

    def test_initial_packet_upgrade_keeps_settings_and_valid_transcript(self):
        self.args.ocr_language, self.args.model = "eng", "older-model"
        folder = Path(self.run_item()["card"]).parent
        manifest = json.loads((folder / "manifest.json").read_text())
        manifest.pop("settings")
        sha = manifest["media"]["sha256"]
        for name, key in (("speech", [1, sha, "older-model", False]), ("visual", [1, sha, "eng"])):
            manifest[name]["key"] = key
            (folder / name / "stage.json").write_text(json.dumps(manifest[name]))
        (folder / "manifest.json").write_text(json.dumps(manifest))
        self.speech.side_effect = lambda *args: dict(status="unavailable", detail="Weights missing.")
        self.args.model = self.args.ocr_language = None
        self.args.stats = "saved"
        self.assertEqual(self.run_item()["status"], "partial")
        updated = json.loads((folder / "manifest.json").read_text())
        self.assertEqual(updated["settings"], {"ocr_language": "eng", "model": "older-model"})
        self.assertEqual((folder / "speech/speech.srt").read_text(), "speech")

    def test_rebuilds_corrupted_generated_receipt(self):
        folder = Path(self.run_item()["card"]).parent
        (folder / "visual/stage.json").write_text("{")
        self.args.stats = "saved"
        self.assertEqual(self.run_item()["status"], "complete")
        self.assertEqual(self.visual.call_count, 2)
        self.speech.assert_called_once()

    def test_failed_partial_retry_keeps_visual_artifacts(self):
        def incomplete(media, out, duration, languages, *, previous=None):
            return {**self.fake_visual(media, out, duration, languages),
                    "status": "partial", "retryable": True}
        self.visual.side_effect = incomplete
        folder = Path(self.run_item()["card"]).parent
        self.visual.side_effect = RuntimeError("Contact sheet generation failed")
        self.args.stats = "saved"
        self.assertEqual(self.run_item()["status"], "partial")
        result = json.loads((folder / "manifest.json").read_text())["visual"]
        self.assertEqual(result["last_attempt"]["status"], "failed")
        self.assertEqual((folder / "visual/screen-captions.srt").read_text(), "screen")

    def test_case_sensitive_shortcodes_coexist_on_casefolding_volumes(self):
        self.author = "Example"
        a = Path(self.run_item()["card"]).parent
        self.args.url = self.args.url.replace("ReEl_1", "reel_1")
        b = Path(self.run_item()["card"]).parent
        self.assertFalse(a.samefile(b))
        self.assertEqual(json.loads((a / "manifest.json").read_text())["shortcode"], "ReEl_1")
        self.assertEqual(json.loads((b / "manifest.json").read_text())["shortcode"], "reel_1")
        self.assertTrue(archive.locate(self.root, "reel_1").samefile(b))
        self.assertTrue(archive.locate(self.root, "ReEl_1").samefile(a))

    def test_login_error_preserves_supplied_local_media_and_can_recover(self):
        self.fetch.side_effect = source.SourceError("login_required", "Instagram requires sign-in.")
        self.args.media = self.project / "sample.mp4"
        self.args.media.write_bytes(b"example")
        first = self.run_item()
        self.assertEqual(first["status"], "partial")
        self.args.media = None
        self.args.stats = "refresh"
        self.fetch.side_effect = self.fake_fetch
        self.author = "example"
        self.assertEqual(self.run_item()["status"], "complete")
        self.assertFalse(self.fetch.call_args.kwargs["download"])
        self.visual.assert_called_once()
