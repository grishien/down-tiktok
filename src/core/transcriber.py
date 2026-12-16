"""Subprocess integration with the local faster-whisper transcriber project."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional


class TranscriberError(RuntimeError):
    """Raised when the transcription subprocess fails or returns bad data."""


@dataclass
class TranscriptResult:
    text: str
    language: Optional[str] = None
    language_probability: Optional[float] = None
    duration: Optional[float] = None
    model: str = "base"
    segments: list[dict[str, Any]] = field(default_factory=list)


def default_transcriber_dir() -> Path:
    override = os.environ.get("TIKTOK_TRANSCRIBER_DIR")
    if override:
        return Path(override)
    # src/core/transcriber.py -> project root is parents[2]; sibling project
    # lives next to the down_tiktok folder.
    return Path(__file__).resolve().parents[2].parent / "mp4_transcribe"


class VideoTranscriber:
    """Calls mp4_transcribe's CLI to transcribe a local video file."""

    def __init__(
        self,
        project_dir: Optional[str | os.PathLike[str]] = None,
        python_executable: Optional[str | os.PathLike[str]] = None,
        script_name: str = "transcribe.py",
        model: str = "base",
        device: Optional[str] = None,
        language: Optional[str] = None,
        timeout: Optional[float] = None,
    ) -> None:
        self.project_dir = (
            Path(project_dir)
            if project_dir is not None
            else default_transcriber_dir()
        )
        if python_executable is None:
            if sys.platform.startswith("win"):
                python_executable = (
                    self.project_dir
                    / ".venv"
                    / "Scripts"
                    / "python.exe"
                )
            else:
                python_executable = (
                    self.project_dir / ".venv" / "bin" / "python"
                )
        self.python_executable = Path(python_executable)
        self.script_path = self.project_dir / script_name
        self.model = model
        self.device = device
        self.language = language
        self.timeout = timeout

    def transcribe(self, video_path: str | os.PathLike[str]) -> TranscriptResult:
        video = Path(video_path).expanduser().resolve()
        if not video.is_file():
            raise TranscriberError(f"Video file not found: {video}")
        if not self.python_executable.is_file():
            raise TranscriberError(
                "Transcriber Python environment not found: "
                f"{self.python_executable}"
            )
        if not self.script_path.is_file():
            raise TranscriberError(
                f"Transcriber script not found: {self.script_path}"
            )

        with tempfile.TemporaryDirectory(prefix="tt_transcribe_") as tmp:
            result_path = Path(tmp) / "result.json"
            command = [
                str(self.python_executable),
                str(self.script_path),
                str(video),
                "--json-result",
                str(result_path),
                "--model",
                str(self.model),
            ]
            if self.device:
                command.extend(["--device", str(self.device)])
            if self.language:
                command.extend(["--lang", str(self.language)])
            env = os.environ.copy()
            env["PYTHONIOENCODING"] = "utf-8"
            creationflags = (
                getattr(subprocess, "CREATE_NO_WINDOW", 0)
                if sys.platform.startswith("win")
                else 0
            )
            try:
                proc = subprocess.run(
                    command,
                    cwd=str(self.project_dir),
                    env=env,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=self.timeout,
                    creationflags=creationflags,
                )
            except subprocess.TimeoutExpired as exc:
                raise TranscriberError("Transcription timed out.") from exc
            except OSError as exc:
                raise TranscriberError(
                    f"Could not start transcriber: {exc}"
                ) from exc

            if proc.returncode != 0:
                detail = (proc.stderr or proc.stdout or "").strip()
                lines = [
                    line.strip()
                    for line in detail.splitlines()
                    if line.strip()
                ]
                message = (
                    lines[-1]
                    if lines
                    else f"Transcriber exited with code {proc.returncode}"
                )
                raise TranscriberError(message)

            if not result_path.is_file():
                raise TranscriberError(
                    "Transcriber did not produce a JSON result."
                )
            try:
                payload = json.loads(
                    result_path.read_text(encoding="utf-8")
                )
            except (OSError, ValueError) as exc:
                raise TranscriberError(
                    f"Invalid transcriber result: {exc}"
                ) from exc

        if (
            not isinstance(payload, dict)
            or payload.get("status") != "ok"
            or not isinstance(payload.get("text"), str)
        ):
            raise TranscriberError(
                "Transcriber returned an unexpected result format."
            )
        segments = payload.get("segments")
        if not isinstance(segments, list):
            segments = []
        return TranscriptResult(
            text=payload["text"],
            language=payload.get("language"),
            language_probability=payload.get("language_probability"),
            duration=payload.get("duration"),
            model=str(payload.get("model") or self.model),
            segments=segments,
        )
