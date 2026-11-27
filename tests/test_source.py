import importlib.util
import io
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1] / "skills" / "reel-capture" / "scripts"
sys.path.insert(0, str(SCRIPTS))
from reel_archive import source


URL = "https://www.instagram.com/reel/DdWmIHTC322/"
CODE = "DdWmIHTC322"
SUFFIXED = CODE + "X" * 28


class CanonicalTests(unittest.TestCase):
    def test_paths_and_tracking(self):
        for url in (URL, URL + "?igsh=share#t=1", f"https://instagram.com/person/reels/{CODE}",
                    f"https://m.instagram.com/person/reel/{CODE}/?utm_source=ig"):
            with self.subTest(url=url):
                self.assertEqual(source.canonical(url), (CODE, URL))

    def test_only_direct_https_reels(self):
        for url in ("https://www.instagram.com/p/abc/", "https://www.instagram.com/alice/",
                    "https://instagram.com.evil.test/reel/abc", "https://alice@instagram.com/reel/abc",
                    "https://instagram.com:8123/reel/abc", URL.replace("https", "http"),
                    URL + "abc", "https://instagram.com/reels/audio/123/", URL + "\n",
                    URL.replace(CODE, ".."), "https://instagram.com/reel/%2fA"):
            with self.subTest(url=url), self.assertRaises(source.SourceError) as error:
                source.canonical(url)
            self.assertEqual(error.exception.kind, "invalid_url")

    def test_share_uses_redirect_shortcode(self):
        with patch.object(source, "_share_target", return_value=URL) as resolve:
            self.assertEqual(source.canonical("https://instagram.com/share/reel/opaque/?igsh=x"), (CODE, URL))
        resolve.assert_called_once_with("https://www.instagram.com/share/reel/opaque/")

    def test_long_link_shares_identity_while_preserving_request_path(self):
        public_link = source.reel_url(CODE)
        private_link = source.reel_url(SUFFIXED)
        self.assertEqual(source.canonical(private_link + "?igsh=example"), (CODE, private_link))
        with patch.object(source, "_share_target", return_value=private_link):
            code, request = source.canonical("https://instagram.com/share/reel/example/")
        self.assertEqual(request, private_link)
        self.assertEqual(source.reel_url(code), public_link)

    def test_share_refuses_external_redirect_and_recognizes_login(self):
        for target, kind in [("https://example.org/reel/x", "invalid_url"),
                             ("https://instagram.com/accounts/login/?next=abc", "login_required")]:
            with patch.object(source, "_share_target", return_value=target) as resolve:
                with self.assertRaises(source.SourceError) as error:
                    source.canonical("https://instagram.com/share/reel/opaque/")
            self.assertEqual(error.exception.kind, kind)
            self.assertEqual(resolve.call_count, 1)


class DataTests(unittest.TestCase):
    def test_owner_and_explicit_collaborators(self):
        info = {"channel": "owner", "uploader_id": "12345", "uploader": "Full Name",
                "coauthor_producers": [{"username": "Pair"}, {"username": "Owner"}],
                "coauthors": ["@pair", "friend"],
                "description": "@not_a_collaborator", "upload_date": "20260916"}
        metadata = source._record(info)["metadata"]
        self.assertEqual(metadata["author"], "owner")
        self.assertEqual(metadata["coauthors"], ["Pair", "friend"])
        self.assertEqual(metadata["published_at"], "2026-09-16")
        self.assertEqual(metadata["caption"], "@not_a_collaborator")
        self.assertIsNone(metadata["audio_removed"])
        self.assertIsNone(source._record({"uploader": "Alice", "uploader_id": "12"})["metadata"]["author"])
        self.assertEqual(source._record({"uploader_id": "an_old_handle"})["metadata"]["author"], "an_old_handle")

    def test_audio_removal_requires_an_explicit_boolean(self):
        cases = [
            ({"audio_removed": True}, True), ({"is_audio_removed": True}, True),
            ({"audio_removed": False}, False), ({"is_audio_removed": False}, False),
            ({"audio_removed": None, "is_audio_removed": False}, False),
            ({}, None), ({"audio_removed": None}, None), ({"audio_removed": "false"}, None),
            ({"has_audio": False, "acodec": "none"}, None),
        ]
        for info, expected in cases:
            with self.subTest(info=info):
                self.assertIs(source._record(info)["metadata"]["audio_removed"], expected)

    def test_counts_keep_zero_and_never_infer_views_from_plays(self):
        metrics = source._record({"play_count": 56, "view_count": None, "comment_count": 0,
                                  "like_count": "0", "save_count": -1})["metrics"]
        self.assertEqual(metrics["comments"], 0)
        self.assertEqual(metrics["likes"], 0)
        self.assertEqual(metrics["plays"], 56)
        self.assertIsNone(metrics["views"])
        self.assertIsNone(metrics["shares"])
        self.assertIsNone(metrics["saves"])

    def test_login_and_uncertain_errors_are_distinct_and_scrubbed(self):
        error = source._source_error("Redirected to the login page. sessionid=secret")
        self.assertEqual(error.kind, "login_required")
        self.assertNotIn("secret", str(error))
        self.assertEqual(source._source_error("Not available, rate-limit reached or login required").kind,
                         "unavailable")


class FetchTests(unittest.TestCase):
    def setUp(self):
        self.stage = tempfile.TemporaryDirectory()
        self.addCleanup(self.stage.cleanup)
        self.path = Path(self.stage.name)

    def test_stats_skips_download_and_writes_no_files(self):
        raw = {"id": CODE, "channel": "owner", "like_count": 0, "http_headers": {"Cookie": "secret"}}
        with patch.dict(sys.modules, {"yt_dlp": None}), patch.object(source, "_from_cli", return_value=(raw, None)) as run:
            result = source.fetch(URL, self.path, download=False)
        self.assertEqual(run.call_args.args[2:], (None, False, False))
        self.assertIsNone(result["media"])
        self.assertEqual(result["metrics"]["likes"], 0)
        self.assertEqual(list(self.path.iterdir()), [])
        self.assertNotIn("secret", json.dumps(result))

    def test_long_link_accepts_its_base_id_or_exact_input_id_only(self):
        link = source.reel_url(SUFFIXED)
        for returned_id in (CODE, SUFFIXED, CODE.swapcase(), CODE + "Y" * 28, None):
            with self.subTest(returned_id=returned_id), patch.dict(sys.modules, {"yt_dlp": None}), \
                    patch.object(source, "_from_cli", return_value=({"id": returned_id}, None)) as run:
                if returned_id in (CODE, SUFFIXED):
                    self.assertIsNone(source.fetch(link, self.path, download=False)["media"])
                else:
                    with self.assertRaisesRegex(source.SourceError, "different publication"):
                        source.fetch(link, self.path, download=False)
                self.assertEqual(run.call_args.args[0], link)

    def test_requires_exact_id_and_final_file_even_if_old_file_exists(self):
        (self.path / "media.mp4").write_bytes(b"stale")
        for info, kind in (({"id": "other"}, "unavailable"), ({"id": CODE}, "invalid_media")):
            with patch.dict(sys.modules, {"yt_dlp": None}), patch.object(source, "_from_cli", return_value=(info, None)):
                with self.assertRaises(source.SourceError) as error:
                    source.fetch(URL, self.path)
            self.assertEqual(error.exception.kind, kind)
        self.assertEqual((self.path / "media.mp4").read_bytes(), b"stale")

    def test_login_failure_never_triggers_authenticated_retry(self):
        failure = source.SourceError("login_required", "Sign in")
        with patch.dict(sys.modules, {"yt_dlp": None}), patch.object(source, "_from_cli", side_effect=failure) as run:
            with self.assertRaises(source.SourceError):
                source.fetch(URL, self.path)
        self.assertEqual(run.call_count, 1)
        self.assertIsNone(run.call_args.args[2])

    def test_standalone_cli_cannot_write_user_cookie_jar(self):
        with self.assertRaises(source.SourceError) as error, patch.object(subprocess, "run") as run:
            source._from_cli(URL, self.path, self.path / "credentials", True, False)
        run.assert_not_called()
        self.assertEqual(error.exception.kind, "dependency_missing")

    @unittest.skipUnless(importlib.util.find_spec("yt_dlp"), "requires the yt-dlp Python package")
    def test_explicit_cookie_file_is_read_once_and_never_rewritten(self):
        from yt_dlp import YoutubeDL

        cookie_path = self.path / "input.txt"
        cookie_path.write_text("# Netscape HTTP Cookie File\n"
                               ".instagram.com\tTRUE\t/\tTRUE\t0\tsessionid\tsynthetic-example\n")
        original = cookie_path.read_bytes()

        def inspect_loaded_cookie(ydl, url, **kwargs):
            self.assertEqual(ydl.cookiejar.get_cookie_header(url), "sessionid=synthetic-example")
            ydl.cookiejar.clear()
            return {"id": CODE}

        with patch.object(YoutubeDL, "extract_info", inspect_loaded_cookie):
            info, media = source._from_module(URL, self.path, cookie_path, False, False)
        self.assertEqual(info["id"], CODE)
        self.assertIsNone(media)
        self.assertEqual(cookie_path.read_bytes(), original)
        self.assertEqual(list(self.path.iterdir()), [cookie_path])

    @unittest.skipUnless(importlib.util.find_spec("yt_dlp"), "requires the yt-dlp Python package")
    def test_malformed_cookie_values_cannot_reach_logs(self):
        cookie_path = self.path / "cookies.txt"
        cookie_path.write_text("# Netscape HTTP Cookie File\ninvalid=synthetic-secret\n")
        with io.StringIO() as log, redirect_stderr(log):
            with self.assertRaises(source.SourceError) as error:
                source._from_module(URL, self.path, cookie_path, False, False)
            self.assertNotIn("synthetic-secret", log.getvalue())
        self.assertEqual(error.exception.kind, "invalid_cookies")

    @unittest.skipUnless(shutil.which("ffprobe") and shutil.which("ffmpeg"), "requires FFmpeg")
    def test_playback_duration_with_offset_matches_actual_frame_timeline(self):
        for ext in ("mkv", "mp4"):
            path = self.path / f"offset.{ext}"
            with self.subTest(extension=ext):
                subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=s=64x64:r=10:d=1",
                                "-c:v", "mpeg4", "-output_ts_offset", "5", str(path)], check=True)
                measured = source.probe(path)
                self.assertEqual(measured["probe_revision"], source.PROBE_REVISION)
                self.assertAlmostEqual(measured["duration"], 1, places=3)

    @unittest.skipUnless(shutil.which("ffprobe") and shutil.which("ffmpeg"), "requires FFmpeg")
    def test_valid_video_and_corrupt_file(self):
        subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=s=64x64:r=4:d=0.5",
                        "-c:v", "mpeg4", str(self.path / "test.mp4")], check=True)
        details = source.probe(self.path / "test.mp4")
        self.assertAlmostEqual(details["duration"], 0.5)
        self.assertFalse(details["has_audio"])
        self.assertEqual(details["width"], 64)
        (self.path / "invalid.mp4").write_text("Sign in to continue")
        with self.assertRaises(source.SourceError) as error:
            source.probe(self.path / "invalid.mp4")
        self.assertEqual(error.exception.kind, "invalid_media")


if __name__ == "__main__":
    unittest.main()
