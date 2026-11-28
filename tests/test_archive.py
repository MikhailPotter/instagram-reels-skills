import json
import io
import subprocess
import os
import sys
import tempfile
import unittest
from argparse import Namespace
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1] / "skills/reel-capture/scripts"
sys.path.insert(0, str(SCRIPTS))
import archive_reel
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
        self.assertEqual(archive.select_archive(self.project, "project"), root)
        self.assertFalse((self.project / "video_archive").exists())

    def test_settings_switches_to_the_explicit_archive_name(self):
        settings = SCRIPTS.parents[1] / "reels-settings/scripts/preferences.py"
        command = [sys.executable, str(settings), "--project", str(self.project), "archive", "project"]
        original = archive.select_archive(self.project, "project", "original")
        note = original / "notes.txt"
        note.write_text("keep the old archive")
        result = json.loads(subprocess.check_output([*command, "--name", "new campaign"]))
        new_root = self.project / "new campaign"
        self.assertEqual(result["archive"]["path"], str(new_root))
        self.assertEqual(archive.select_archive(self.project), new_root)
        self.assertTrue((new_root / archive.MARKER).is_file())
        self.assertEqual(note.read_text(), "keep the old archive")
        occupied = self.project / "occupied"
        occupied.mkdir()
        (occupied / "personal.txt").write_text("keep")
        refused = subprocess.run([*command, "--name", "occupied"], capture_output=True)
        self.assertNotEqual(refused.returncode, 0)
        self.assertEqual(archive.select_archive(self.project), new_root)
        self.assertEqual((occupied / "personal.txt").read_text(), "keep")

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

    def test_named_reset_rejects_conflict_and_preserves_archive_choice(self):
        settings = SCRIPTS.parents[1] / "reels-settings/scripts/preferences.py"
        command = [sys.executable, str(settings), "--project", str(self.project)]
        original = archive.select_archive(self.project, "project", "one")
        conflict = subprocess.run([*command, "archive", "reset", "--name", "two"],
                                  capture_output=True, text=True)
        self.assertEqual(conflict.returncode, 2)
        self.assertIn("--name", conflict.stderr)
        shown = json.loads(subprocess.check_output([*command, "show"]))
        self.assertEqual(shown["archive"]["path"], str(original))
        reset = json.loads(subprocess.check_output([*command, "archive", "reset"]))
        self.assertIsNone(reset["archive"])

    def test_invalid_preferences_do_not_commit_an_archive_change(self):
        settings = SCRIPTS.parents[1] / "reels-settings/scripts/preferences.py"
        command = [sys.executable, str(settings), "--project", str(self.project)]
        original = archive.select_archive(self.project, "project", "one")
        preferences_file = self.project / ".reels-preferences.json"
        preferences_file.write_text('{"depth":"invalid"}')
        failed = subprocess.run([*command, "archive", "project", "--name", "next"],
                                capture_output=True, text=True)
        self.assertNotEqual(failed.returncode, 0)
        self.assertIn("depth", failed.stderr)
        self.assertEqual(archive.select_archive(self.project), original)
        self.assertFalse((self.project / "next").exists())

    def test_reset_can_recover_an_unreadable_archive_choice(self):
        settings = SCRIPTS.parents[1] / "reels-settings/scripts/preferences.py"
        (self.project / archive.PROJECT_CONFIG).write_text("{broken")
        reset = json.loads(subprocess.check_output(
            [sys.executable, str(settings), "--project", str(self.project), "archive", "reset"]))
        self.assertIsNone(reset["archive"])
        self.assertFalse((self.project / archive.PROJECT_CONFIG).exists())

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
        self.enterContext(patch.object(source, "probe", return_value=dict(duration=2, has_audio=True, probe_revision=source.PROBE_REVISION)))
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

    def capture(self, *options):
        with redirect_stdout(io.StringIO()) as output:
            status = archive_reel.main([self.args.url, "--project", str(self.project), *options])
        return status, json.loads(output.getvalue())

    def test_edited_card_survives_refresh_and_later_retries(self):
        status, receipt = self.capture()
        self.assertEqual(status, 0)
        card = Path(receipt["card"])
        edited = card.read_bytes() + b"\nEditor's notes\r\n"
        card.write_bytes(edited)
        occupied = card.with_name("index.md.before-rebuild")
        occupied.write_bytes(b"older notes")
        self.views = 83
        self.assertEqual(self.capture("--stats", "refresh")[0], 0)
        self.assertIn("| Views | 83 |", card.read_text())
        self.assertEqual(occupied.read_bytes(), b"older notes")
        self.assertEqual(card.with_name("index.md.before-rebuild~").read_bytes(), edited)
        self.views = 84
        self.assertEqual(self.capture("--stats", "refresh")[0], 0)
        self.assertEqual(self.capture("--stats", "saved")[0], 0)
        self.assertEqual(len(list(card.parent.glob("index.md.before-rebuild*"))), 2)

    def test_first_refresh_of_an_older_archive_only_backs_up_edited_cards(self):
        for code, was_edited in (("OldClean", False), ("OldEdited", True)):
            with self.subTest(code=code):
                self.args.url = f"https://www.instagram.com/reel/{code}/"
                self.views = 1
                _, receipt = self.capture()
                card = Path(receipt["card"])
                manifest = Path(receipt["manifest"])
                legacy = json.loads(manifest.read_text())
                legacy.pop("card_sha256", None)
                manifest.write_text(json.dumps(legacy))
                if was_edited:
                    card.write_text("A personal note from before the update.")
                self.views = 2
                self.assertEqual(self.capture("--stats", "refresh")[0], 0)
                self.assertIn("| Views | 2 |", card.read_text())
                backup = card.with_name("index.md.before-rebuild")
                self.assertEqual(backup.exists(), was_edited)
                if was_edited:
                    self.assertEqual(backup.read_text(), "A personal note from before the update.")

    def test_media_repair_preserves_edits_after_failed_and_successful_downloads(self):
        _, receipt = self.capture()
        media = Path(receipt["card"]).parent / "media.mp4"
        media.write_bytes(b"personal video cut")
        occupied = media.with_name("media.mp4.before-rebuild")
        occupied.write_bytes(b"previous cut")
        self.fetch.side_effect = source.SourceError("network_error", "Offline")
        self.assertEqual(self.capture("--stats", "saved")[0], 1)
        self.assertEqual(media.read_bytes(), b"personal video cut")
        self.fetch.side_effect = self.fake_fetch
        self.assertEqual(self.capture("--stats", "saved")[0], 0)
        self.assertEqual(media.read_bytes(), b"example")
        self.assertEqual(occupied.read_bytes(), b"previous cut")
        self.assertEqual(media.with_name("media.mp4.before-rebuild~").read_bytes(), b"personal video cut")
        self.assertEqual(self.capture("--stats", "saved")[0], 0)
        self.assertEqual(len(list(media.parent.glob("media.mp4.before-rebuild*"))), 2)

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

    def test_personal_files_survive_reuse_and_stage_replacement(self):
        folder = Path(self.run_item()["card"]).parent
        notes = folder / "speech/edits/review.txt"
        notes.parent.mkdir()
        notes.write_text("personal notes")
        self.args.stats = "saved"
        self.run_item()
        self.speech.assert_called_once()
        self.args.model = "changed"
        self.run_item()
        self.assertEqual(self.speech.call_count, 2)
        self.assertEqual(notes.read_text(), "personal notes")
        receipt = json.loads((folder / "speech/stage.json").read_text())
        self.assertNotIn("edits/review.txt", receipt["files"])

    def test_damaged_receipt_and_unavailable_model_keep_transcript(self):
        folder = Path(self.run_item()["card"]).parent
        (folder / "speech/stage.json").write_text("{")
        self.args.stats, self.args.model = "saved", "unavailable-model"
        self.speech.side_effect = lambda *args: dict(status="unavailable", detail="Weights missing.")
        result = self.run_item()
        self.assertEqual(result["status"], "partial")
        self.assertEqual((folder / "speech/speech.srt").read_text(), "speech")
        self.assertEqual(json.loads((folder / "manifest.json").read_text())["speech"]["path"], "speech.srt")

    def test_failed_rebuild_keeps_other_files_in_damaged_stage(self):
        folder = Path(self.run_item()["card"]).parent
        (folder / "visual/on-screen-text.json").unlink()
        self.visual.side_effect = RuntimeError("Cannot rebuild")
        self.args.stats = "saved"
        result = self.run_item()
        self.assertEqual(result["status"], "partial")
        self.assertEqual((folder / "visual/screen-captions.srt").read_text(), "screen")
        report = Path(result["card"]).read_text()
        self.assertIn("(visual/screen-captions.srt)", report)
        self.assertNotIn("(visual/on-screen-text.json)", report)

    def test_missing_sheet_keeps_independently_verifiable_recovery_input(self):
        def initial(media, out, duration, languages, *, previous=None):
            (out / "contact-sheet.jpg").write_bytes(b"sheet")
            cache = out / "ocr-recovery"
            cache.mkdir()
            (cache / "cache.json").write_text("{}")
            return {**self.fake_visual(media, out, duration, languages), "status": "partial",
                    "retryable": True, "contact_sheet": "contact-sheet.jpg"}

        self.visual.side_effect = initial
        folder = Path(self.run_item()["card"]).parent
        (folder / "visual/contact-sheet.jpg").unlink()

        def retry(media, out, duration, languages, *, previous=None):
            self.assertEqual(previous, folder / "visual")
            self.assertEqual((previous / "ocr-recovery/cache.json").read_text(), "{}")
            return self.fake_visual(media, out, duration, languages)

        self.visual.side_effect = retry
        self.args.stats = "saved"
        self.assertEqual(self.run_item()["status"], "complete")

    def test_repairs_missing_sheet_while_retaining_complete_ocr_until_retry_succeeds(self):
        def initial(media, out, duration, languages, *, previous=None):
            result = self.fake_visual(media, out, duration, languages)
            (out / "contact-sheet.jpg").write_bytes(b"sheet")
            (out / "on-screen-text.json").write_text('{"segments":["both captions"]}')
            (out / "screen-captions.srt").write_text("first and second")
            return {**result, "screen_status": "complete", "contact_sheet": "contact-sheet.jpg"}

        self.visual.side_effect = initial
        folder = Path(self.run_item()["card"]).parent
        sheet = folder / "visual/contact-sheet.jpg"
        sheet.unlink()

        def incomplete(media, out, duration, languages, *, previous=None):
            result = self.fake_visual(media, out, duration, languages)
            (out / "screen-captions.srt").write_text("only first")
            (out / "contact-sheet.jpg").write_bytes(b"sheet")
            return {**result, "status": "partial", "screen_status": "partial", "retryable": True,
                    "contact_sheet": "contact-sheet.jpg", "used_previous_ocr_cache": sheet.exists()}

        self.args.stats = "saved"
        self.visual.side_effect = incomplete
        for _ in range(2):
            self.assertEqual(self.run_item()["status"], "partial")
            self.assertEqual(sheet.read_bytes(), b"sheet")
            self.assertIn("(visual/contact-sheet.jpg)", (folder / "index.md").read_text())
            self.assertEqual((folder / "visual/screen-captions.srt").read_text(), "first and second")
            self.assertIn("both captions", (folder / "visual/on-screen-text.json").read_text())
        self.visual.side_effect = self.fake_visual
        self.assertEqual(self.run_item()["status"], "complete")
        self.assertEqual((folder / "visual/screen-captions.srt").read_text(), "screen")

    def test_sheet_failure_publishes_new_successful_ocr(self):
        def initial(media, out, duration, languages, *, previous=None):
            result = self.fake_visual(media, out, duration, languages)
            (out / "screen-captions.srt").write_text("")
            return {**result, "screen_status": "no_captions_detected"}

        self.visual.side_effect = initial
        folder = Path(self.run_item()["card"]).parent

        def retry(media, out, duration, languages, *, previous=None):
            return {**self.fake_visual(media, out, duration, languages), "status": "partial",
                    "retryable": True, "screen_status": "complete", "notes": ["Sheet unavailable."]}

        self.args.ocr_language, self.args.stats = "rus", "saved"
        self.visual.side_effect = retry
        result = self.run_item()
        self.assertEqual(result["visual"], "partial")
        self.assertEqual((folder / "visual/screen-captions.srt").read_text(), "screen")
        self.assertIn("Sheet unavailable.", (folder / "index.md").read_text())

    def test_editor_changes_are_kept_when_a_generated_file_is_repaired(self):
        folder = Path(self.run_item()["card"]).parent
        speech = folder / "speech/speech.srt"
        speech.write_text("my corrections")
        backup = speech.with_name("speech.srt.before-rebuild")
        backup.write_text("an earlier correction")
        self.args.stats = "saved"
        self.run_item()
        self.assertEqual(speech.read_text(), "speech")
        self.assertEqual(backup.read_text(), "an earlier correction")
        self.assertEqual(backup.with_name(backup.name + "~").read_text(), "my corrections")

    def test_private_link_uses_base_folder_and_upgrades_older_packet(self):
        long_code = "ReEl_1" + "X" * 28
        self.args.url = source.reel_url(long_code)
        result = self.run_item()
        self.assertEqual(result["shortcode"], "ReEl_1")
        self.assertEqual(self.fetch.call_args.args[0], self.args.url)
        folder = Path(result["card"]).parent
        self.assertNotIn(long_code, (folder / "manifest.json").read_text())
        self.assertNotIn(long_code, (folder / "statistics.json").read_text())
        legacy = folder.rename(folder.with_name(long_code))
        history = json.loads((legacy / "statistics.json").read_text())
        history[0]["source"] = self.args.url
        (legacy / "statistics.json").write_text(json.dumps(history))
        (legacy / "research.txt").write_text("my notes")
        self.args.url = source.reel_url("ReEl_1")
        with self.assertRaises(archive.Choice):
            self.run_item()
        self.args.stats = "saved"
        self.assertEqual(self.run_item()["card"], result["card"])
        self.assertEqual((folder / "research.txt").read_text(), "my notes")
        self.assertNotIn(long_code, (folder / "statistics.json").read_text())
        self.assertFalse(legacy.exists())
        self.fetch.assert_called_once()

    def test_old_media_timing_is_rechecked_before_reusing_frames(self):
        folder = Path(self.run_item()["card"]).parent
        for file in ("publication.json", "manifest.json"):
            location = folder / file
            record = json.loads(location.read_text())
            record["media"].pop("probe_revision")
            record["media"]["duration"] = 7
            location.write_text(json.dumps(record))
        old = json.loads((folder / "visual/stage.json").read_text())
        old["key"] = old["key"][:3]
        (folder / "visual/stage.json").write_text(json.dumps(old))
        self.args.stats = "saved"
        self.run_item()
        self.assertEqual(self.visual.call_count, 2)
        self.assertEqual(self.visual.call_args.args[2], 2)
        self.run_item()
        self.assertEqual(self.visual.call_count, 2)
        self.speech.assert_called_once()

    def test_failed_refresh_keeps_last_successful_measurement(self):
        self.views = 45
        folder = Path(self.run_item()["card"]).parent
        self.args.stats = "refresh"
        self.fetch.side_effect = source.SourceError("network_error", "Connection lost.")
        self.assertEqual(self.run_item()["status"], "partial")
        self.args.stats = None
        with self.assertRaises(archive.Choice) as asked:
            self.run_item()
        receipt = asked.exception.receipt
        self.assertEqual(receipt["saved"]["metrics"]["views"], 45)
        self.assertEqual(receipt["last_attempt"]["reason"], "network_error")
        self.args.stats = "saved"
        self.assertEqual(self.run_item()["status"], "complete")
        report = (folder / "index.md").read_text()
        self.assertIn("| Views | 45 |", report)
        self.assertIn("network_error", report)
        self.assertEqual(len(json.loads((folder / "statistics.json").read_text())), 2)

    def test_invalid_url_has_no_project_side_effects(self):
        with tempfile.TemporaryDirectory() as name:
            result = subprocess.run([sys.executable, str(SCRIPTS / "archive_reel.py"), "bad-link",
                                     "--project", name, "--scope", "project", "--name", "video_archive"],
                                    capture_output=True, text=True)
            self.assertEqual(json.loads(result.stdout)["kind"], "invalid_url")
            self.assertEqual(list(Path(name).iterdir()), [])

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

    def test_restores_corrupted_generated_receipt_without_reprocessing(self):
        folder = Path(self.run_item()["card"]).parent
        (folder / "visual/stage.json").write_text("{")
        self.args.stats = "saved"
        self.assertEqual(self.run_item()["status"], "complete")
        self.visual.assert_called_once()
        self.assertEqual(json.loads((folder / "visual/stage.json").read_text())["status"], "complete")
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
