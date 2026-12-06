import unittest

from src.ai.transcriber import Transcriber


class TranscriptQualityTests(unittest.TestCase):
    def test_full_length_audio_with_almost_no_recognized_speech_is_rejected(self):
        transcriber = Transcriber()
        transcriber._last_duration = 9804
        transcriber._media_duration = 9804
        segments = [
            {"text": "实测" * 36},
            {"text": "\n\n[注意：疑似静音]" * 12},
        ]
        with self.assertRaisesRegex(ValueError, "recognized speech"):
            transcriber._check_completeness(" ".join(s["text"] for s in segments), segments)

    def test_short_audio_can_have_brief_speech(self):
        transcriber = Transcriber()
        transcriber._last_duration = 60
        transcriber._media_duration = 60
        transcriber._check_completeness("简短讲话", [{"text": "简短讲话"}])
