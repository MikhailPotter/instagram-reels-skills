import array
import shutil
import subprocess
import sys
import tempfile
import unittest
import wave
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills/reel-capture/scripts"))
from reel_archive import speech


class SpeechTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.media = self.root / "media.wav"
        self.out = self.root / "speech"

    def test_no_track_and_evidenced_removal(self):
        stage = speech.transcribe(self.media, self.out, has_audio=False)
        self.assertEqual(stage["status"], "no_audio_track")
        self.assertIsNone(stage["revision"])
        removed = speech.transcribe(self.media, self.out, has_audio=False, audio_removed=True)
        self.assertEqual(removed["status"], "audio_removed_by_instagram")

    @unittest.skipUnless(shutil.which("ffmpeg"), "requires ffmpeg")
    def test_short_silent_track_does_not_need_a_model(self):
        with wave.open(str(self.media), "wb") as writer:
            writer.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
            writer.writeframes(bytes(160))
        with patch.object(speech, "_worker", side_effect=AssertionError("silent PCM")):
            stage = speech.transcribe(self.media, self.out)
        self.assertEqual(stage["status"], "no_speech_detected")
        self.assertIsNone(stage["path"])
        self.assertIsNone(stage["revision"])

    def test_failed_and_empty_recognition_are_distinct(self):
        with patch.object(speech, "_decode", return_value=(2, False)):
            with patch.object(speech, "_worker", side_effect=ValueError("inference failed")):
                stage = speech.transcribe(self.media, self.out)
            self.assertEqual(stage["status"], "failed")
            with patch.object(speech, "_worker", return_value={"cues": [], "revision": "abc"}):
                stage = speech.transcribe(self.media, self.out)
            self.assertEqual(stage["status"], "no_speech_detected")
            self.assertEqual(stage["revision"], "abc")
            with patch.object(speech, "_worker", side_effect=speech.Unavailable("no model")):
                self.assertEqual(speech.transcribe(self.media, self.out)["status"], "unavailable")

    def test_original_language_and_millisecond_boundaries(self):
        result = {"cues": [[0.0004, 0.9998, "Привет!"], [1.75, 2.01, "Как дела?"]],
                  "revision": "abc", "language": "ru"}
        with patch.object(speech, "_decode", return_value=(2, False)), \
                patch.object(speech, "_worker", return_value=result):
            stage = speech.transcribe(self.media, self.out)
        self.assertEqual(stage["status"], "complete")
        self.assertEqual(stage["language"], "ru")
        self.assertEqual(stage["revision"], "abc")
        self.assertEqual(stage["cue_count"], 2)
        self.assertEqual((self.out / stage["path"]).read_text(),
                         "1\n00:00:00,000 --> 00:00:01,000\nПривет!\n\n"
                         "2\n00:00:01,750 --> 00:00:02,000\nКак дела?\n")

    @unittest.skipUnless(shutil.which("ffmpeg"), "requires ffmpeg")
    def test_late_audio_keeps_its_media_timeline(self):
        media = self.root / "delayed.mkv"
        subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i",
                        "color=size=32x32:duration=2", "-itsoffset", "1.1", "-f", "lavfi",
                        "-i", "sine=frequency=700:duration=0.5", "-c:v", "ffv1",
                        "-c:a", "pcm_s16le", str(media)], check=True)
        wav = self.root / "timed.wav"
        duration, silent = speech._decode(media, wav)
        with wave.open(str(wav), "rb") as stream:
            samples = array.array("h", stream.readframes(stream.getnframes()))
        first = next(i for i, sample in enumerate(samples) if abs(sample) > 32)
        self.assertAlmostEqual(first / 16000, 1.1, delta=0.01)
        self.assertAlmostEqual(duration, 1.6, delta=0.01)
        self.assertFalse(silent)

    def test_custom_model_revision_identifies_both_loaded_files(self):
        self.media.mkdir()
        (self.media / "model.safetensors").write_bytes(b"weights")
        config = self.media / "config.json"
        config.write_text("{}")
        _, first = speech._local_weights(str(self.media))
        config.write_text('{"changed":true}')
        _, second = speech._local_weights(str(self.media))
        self.assertTrue(first.startswith("sha256:"))
        self.assertNotEqual(first, second)


if __name__ == "__main__":
    unittest.main()
