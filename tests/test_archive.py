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
    def fake_visual(media, out, duration, languages):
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
