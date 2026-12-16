"""Tests for the faster-whisper subprocess integration."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

from src.core import TranscriberError, VideoTranscriber


class VideoTranscriberTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="tt_transcriber_"))
        self.addCleanup(
            lambda: __import__("shutil").rmtree(self.tmp, ignore_errors=True)
        )
        self.video = self.tmp / "clip with spaces.mp4"
        self.video.write_bytes(b"video")
        self.script = self.tmp / "transcribe.py"

    def make_transcriber(self, **kwargs):
        return VideoTranscriber(
            project_dir=self.tmp,
            python_executable=Path(sys.executable),
            **kwargs,
        )

    def test_runs_cli_and_reads_json_result(self):
        self.script.write_text(
            "import json, sys\n"
            "from pathlib import Path\n"
            "args = sys.argv[1:]\n"
            "out = Path(args[args.index('--json-result') + 1])\n"
            "out.parent.mkdir(parents=True, exist_ok=True)\n"
            "payload = {\n"
            "  'status': 'ok',\n"
            "  'text': 'Hello\\nworld',\n"
            "  'language': 'en',\n"
            "  'language_probability': 0.91,\n"
            "  'duration': 2.5,\n"
            "  'model': 'tiny',\n"
            "  'segments': [{'start': 0.0, 'end': 1.0, 'text': 'Hello'}],\n"
            "}\n"
            "out.write_text(json.dumps(payload), encoding='utf-8')\n"
            "print('progress noise')\n",
            encoding="utf-8",
        )
        transcriber = self.make_transcriber(model="tiny", device="cpu")
        result = transcriber.transcribe(self.video)
        self.assertEqual(result.text, "Hello\nworld")
        self.assertEqual(result.language, "en")
        self.assertEqual(result.model, "tiny")
        self.assertEqual(len(result.segments), 1)

    def test_non_zero_exit_raises_error_with_stderr(self):
        self.script.write_text(
            "import sys\n"
            "print('Ошибка: InvalidDataError: bad input', file=sys.stderr)\n"
            "sys.exit(1)\n",
            encoding="utf-8",
        )
        transcriber = self.make_transcriber()
        with self.assertRaises(TranscriberError) as ctx:
            transcriber.transcribe(self.video)
        self.assertIn("InvalidDataError", str(ctx.exception))

    def test_missing_environment_or_script_reports_error(self):
        with self.assertRaises(TranscriberError):
            self.make_transcriber().transcribe(self.video)
        self.script.write_text("print('ok')\n", encoding="utf-8")
        transcriber = VideoTranscriber(
            project_dir=self.tmp,
            python_executable=self.tmp / "missing-python.exe",
        )
        with self.assertRaises(TranscriberError) as ctx:
            transcriber.transcribe(self.video)
        self.assertIn("Python environment", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
