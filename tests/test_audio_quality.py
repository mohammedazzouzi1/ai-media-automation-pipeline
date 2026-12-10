"""Offline signal, story and media QA tests."""

import json
import shutil
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase, skipUnless
from unittest.mock import patch

import numpy as np

from media_pipeline.audio.mix import gated_rms, mix
from media_pipeline.audio.stems import build_stems
from media_pipeline.audio.synths import SR, STYLES, music_piece, place
from media_pipeline.config import load_config
from media_pipeline.demo import STORIES, main
from media_pipeline.quality.lint import lint
from media_pipeline.quality.variety import check, grams, jaccard
from media_pipeline.quality.video_qa import check_video
from media_pipeline.quality.voice_qa import MockTranscriber, check_voice


class AudioTests(TestCase):
    def test_music_lock_and_effects_peak_cap_survive_output_scaling(self):
        voice = np.r_[np.zeros(SR // 2), np.full(SR // 2, 0.9)]
        music = np.full(SR, 0.8)
        effects = np.full(SR, 0.01)
        effects[-1] = 10
        result = mix(voice, music, effects)
        self.assertAlmostEqual(20 * np.log10(gated_rms(result.music) / gated_rms(result.voice)), -16)
        self.assertAlmostEqual(np.max(abs(result.effects)) / np.max(abs(result.voice)), 0.7)
        self.assertLessEqual(gated_rms(result.effects), gated_rms(result.voice) * 0.5)
        self.assertLessEqual(np.max(abs(result.samples)), 1.000001)

    def test_silence_empty_and_short_voice(self):
        for size in (0, 1, SR):
            result = mix(np.zeros(size), np.ones(SR), np.ones(SR))
            self.assertEqual(len(result.samples), size)
            self.assertFalse(np.any(result.samples))
        self.assertEqual(gated_rms(np.array([0.25]), sample_rate=20), 0.25)

    def test_cue_trimming_and_deterministic_stems(self):
        buffer = np.zeros(3)
        place(buffer, np.array([1, 2, 3]), -1 / SR)
        self.assertEqual(buffer.tolist(), [2, 3, 0])
        story = STORIES["example-project-one"]
        args = (story, 1.0, [0.0, 0.5], [[0, 0.1], [0.5, 0.6, 0.7]])
        first, second = build_stems(*args), build_stems(*args)
        for stem, repeated in zip(first, second):
            self.assertEqual(len(stem), SR)
            self.assertTrue(np.array_equal(stem, repeated))
            self.assertGreater(np.max(abs(stem)), 0)

    def test_every_music_style_generates_a_faded_signal(self):
        for style in STYLES:
            with self.subTest(style=style):
                samples = music_piece(style, 0.4, np.random.default_rng(3))
                self.assertEqual(len(samples), round(0.4 * SR))
                self.assertGreater(np.max(abs(samples)), 0)
                self.assertEqual(samples[-1], 0)


class QualityTests(TestCase):
    def test_lint_checks_bounds_and_required_fields(self):
        self.assertEqual(lint(STORIES["example-project-one"], word_range=(4, 28)), [])
        defects = lint({"scenes": [{"text": "Hello", "props": [{"at": -1}], "card": {"at": 2}}]})
        self.assertEqual(len(defects), 4)
        self.assertTrue(lint({"scenes": []}))
        self.assertTrue(lint({"scenes": [{"text": None}]}))

    def test_variety_rejects_copy_and_accepts_distinct_story(self):
        one = STORIES["example-project-one"]
        two = STORIES["example-project-two"]
        self.assertFalse(check(one, [("example-prior", one)])[0])
        self.assertEqual(check(two, [("example-prior", one)]), (True, []))
        self.assertEqual(jaccard(grams("Café"), grams("CAFE")), 1.0)
        self.assertEqual(jaccard(set(), set()), 0.0)

    def test_voice_recall_with_transcript_mock(self):
        audio = Path("placeholder.wav")
        good = check_voice("A folded sail rises", audio, MockTranscriber("a folded sail"), min_recall=0.75)
        self.assertEqual(good, {"ok": True, "recall": 0.75})
        bad = check_voice("A folded sail rises", audio, MockTranscriber("a different tale"))
        self.assertEqual(bad, {"ok": False, "recall": 0.25})
        repeated = check_voice("sail sail sail sail", audio, MockTranscriber("sail"), min_recall=0.75)
        self.assertEqual(repeated, {"ok": False, "recall": 0.25})

    def test_video_qa_applies_all_checks(self):
        settings = load_config()["video"]
        streams = [{"codec_type": "video", "width": 1080, "height": 1920}, {"codec_type": "audio"}]
        for duration, detector, loudness, size, expected in (
            (3, "", -18, 1080, True),
            (3, "black_start:0", -18, 1080, False),
            (3, "freeze_start:0", -18, 1080, False),
            (3, "", -32, 1080, False),
            (3, "", -18, 720, False),
            (7, "", -18, 1080, False),
        ):
            with self.subTest(duration=duration, detector=detector, loudness=loudness, size=size):
                streams[0]["width"] = size
                probe = json.dumps({"streams": streams, "format": {"duration": duration}})
                outputs = [SimpleNamespace(stdout=probe), SimpleNamespace(stderr=detector),
                           SimpleNamespace(stderr=f"    I: {loudness} LUFS")]
                with patch("media_pipeline.quality.video_qa.subprocess.run", side_effect=outputs):
                    self.assertEqual(check_video("test.mp4", settings)["ok"], expected)


class DemoTests(TestCase):
    def test_demo_skips_render_without_ffmpeg(self):
        with TemporaryDirectory(dir=".") as directory:
            with patch("media_pipeline.demo.shutil.which", return_value=None), patch("builtins.print") as output:
                self.assertEqual(main(["--out", directory]), 0)
            self.assertEqual(output.call_args.args[0], "Projects: 2 | Slots: 6 | Mock uploads: 0")
            self.assertEqual(len(list(Path(directory).rglob("mix.wav"))), 2)
            self.assertFalse((Path(directory) / "uploads.json").exists())

    @skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg and FFprobe are unavailable")
    def test_full_demo(self):
        with TemporaryDirectory(dir=".") as directory:
            self.assertEqual(main(["--out", directory]), 0)
            records = json.loads((Path(directory) / "uploads.json").read_text(encoding="utf-8"))
            self.assertEqual(len(records), 2)
            self.assertTrue(all(record["privacy"] == "private" for record in records.values()))
