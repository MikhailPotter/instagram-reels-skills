import io
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills/reel-capture/scripts"))
import setup


class SetupTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.runtime = Path(self.temp.name) / "data/venv"
        self.patch("RUNTIME", self.runtime)
        self.output = io.StringIO()
        self.enterContext(redirect_stdout(self.output))

    def patch(self, name, *args, **kwargs):
        return self.enterContext(patch.object(setup, name, *args, **kwargs))

    def test_doctor_on_fresh_computer_leaves_no_runtime(self):
        self.patch("system_tools", return_value=True)
        install = self.patch("provision_python")
        self.assertEqual(setup.main(["doctor", "--core-only"]), 1)
        install.assert_not_called()
        self.assertFalse(self.runtime.parent.exists())
        self.assertIn("needs setup", self.output.getvalue())

    def test_missing_system_tools_stop_install_before_download(self):
        self.patch("system_tools", return_value=False)
        install = self.patch("provision_python")
        self.assertEqual(setup.main(["install", "--core-only"]), 1)
        install.assert_not_called()
        self.assertFalse(self.runtime.parent.exists())

    def test_other_platforms_prepare_capture_without_mlx(self):
        self.enterContext(patch.object(setup.platform, "system", return_value="Linux"))
        self.patch("system_tools", return_value=True)
        asr = self.patch("speech")
        self.runtime.mkdir(parents=True)
        (self.runtime / "pyvenv.cfg").touch()
        self.patch("provision_python", return_value=self.runtime / "bin/python")
        self.patch("check_python", return_value=(True, ""))
        self.assertEqual(setup.main(["install"]), 0)
        asr.assert_not_called()
        self.assertIn("Apple Silicon", self.output.getvalue())

    def test_install_preserves_an_unrelated_nonempty_directory(self):
        self.runtime.mkdir(parents=True)
        note = self.runtime / "notes.txt"
        note.write_text("keep")
        with self.assertRaisesRegex(ValueError, "not a virtual environment"):
            setup.provision_python(self.runtime)
        self.assertEqual(note.read_text(), "keep")

    def test_cached_speech_never_installs_or_fetches(self):
        self.patch("check_python", return_value=(True, ""))
        run = self.enterContext(patch.object(subprocess, "run"))
        self.assertTrue(setup.speech(sys.executable, install=True))
        run.assert_not_called()

    def test_cold_model_is_downloaded_then_checked_locally(self):
        self.patch("check_python", side_effect=[(True, ""), (True, ""), (False, ""), (True, "")])
        run = self.enterContext(patch.object(subprocess, "run"))
        with patch.dict(os.environ, {"REEL_ARCHIVE_ASR_PYTHON": ""}):
            self.assertTrue(setup.speech(sys.executable, install=True))
        run.assert_called_once_with([sys.executable, "-B", "-c", setup.FETCH_WEIGHTS],
                                    cwd=setup.SCRIPTS, check=True)

    def test_unusable_external_asr_python_is_never_modified(self):
        self.patch("check_python", return_value=(False, "missing"))
        run = self.enterContext(patch.object(subprocess, "run"))
        with patch.dict(os.environ, {"REEL_ARCHIVE_ASR_PYTHON": "/external/python"}):
            self.assertFalse(setup.speech(sys.executable, install=True))
        run.assert_not_called()
        self.assertIn("Repair REEL_ARCHIVE_ASR_PYTHON", self.output.getvalue())

    def test_ocr_package_hint_only_requests_the_missing_language(self):
        self.enterContext(patch.object(setup.platform, "system", return_value="Linux"))
        self.enterContext(patch.object(setup.shutil, "which", return_value="/usr/bin/apt-get"))
        self.patch("probe", return_value=(True, ""))
        with patch("reel_archive.visual._language_settings", return_value=(
            {"readiness": "partial", "languages": "eng", "engine_version": "5"},
            ["Tesseract language data unavailable for rus."],
        )):
            self.assertFalse(setup.system_tools("rus+eng"))
        self.assertIn("apt-get install -y tesseract-ocr-rus\n", self.output.getvalue())

    def test_system_install_rechecks_ocr_after_installing_missing_packs(self):
        self.enterContext(patch.object(setup.platform, "system", return_value="Darwin"))
        self.enterContext(patch.object(setup.shutil, "which", return_value="/opt/homebrew/bin/brew"))
        self.patch("probe", return_value=(True, ""))
        run = self.enterContext(patch.object(subprocess, "run"))
        readings = [({"readiness": state, "languages": lang, "engine_version": "5"}, [])
                    for state, lang in [("partial", "eng"), ("ready", "rus+eng")]]
        with patch("reel_archive.visual._language_settings", side_effect=readings):
            self.assertTrue(setup.system_tools("rus+eng", install=True))
        run.assert_called_once_with(["brew", "install", "tesseract-lang"], check=True)


if __name__ == "__main__":
    unittest.main()
