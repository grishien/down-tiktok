"""Filesystem scanning for the media archive."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

VIDEO_EXTENSIONS = {
    ".mp4",
    ".mov",
    ".webm",
    ".mkv",
    ".m4v",
    ".avi",
    ".flv",
    ".ts",
}

_DATE_PREFIX_RE = re.compile(
    r"^(?P<year>\d{4})-(?P<month>\d{2})-(?P<day>\d{2})"
    r"(?:-(?P<hour>\d{2})-(?P<minute>\d{2})-(?P<second>\d{2}))?-"
)
_SIMPLE_ID_RE = re.compile(r"^[A-Za-z0-9_]+$")


@dataclass
class ParsedVideoFilename:
    video_id: str
    date: Optional[str] = None
    timestamp: Optional[float] = None
    topic: str = ""


@dataclass
class ScannedVideo:
    channel: str
    video_id: str
    filename: str
    filepath: str  # relative to the media directory, POSIX separators
    absolute_path: Path
    extension: str
    filesize: int
    upload_timestamp: Optional[float] = None
    upload_date: Optional[str] = None


@dataclass
class ScannedChannel:
    username: str
    path: Path
    videos: list[ScannedVideo] = field(default_factory=list)


@dataclass
class ScanResult:
    channels: list[ScannedChannel] = field(default_factory=list)

    @property
    def videos(self) -> list[ScannedVideo]:
        return [video for channel in self.channels for video in channel.videos]


def parse_video_filename(filename: str) -> ParsedVideoFilename:
    """Extract video ID and publication date from ``<DATE>-<TOPIC>-<VIDEO_ID>.<ext>``.

    Files that do not follow the convention are still recognized: the whole
    stem is used as the video ID so manually placed files are not lost.
    """
    path = Path(filename)
    stem = path.stem
    match = _DATE_PREFIX_RE.match(stem)
    if match:
        rest = stem[match.end():]
        if "-" in rest:
            topic, _, video_id = rest.rpartition("-")
            if topic and _SIMPLE_ID_RE.match(video_id):
                try:
                    year = int(match.group("year"))
                    month = int(match.group("month"))
                    day = int(match.group("day"))
                    hour = match.group("hour")
                    if hour is not None:
                        dt = datetime(
                            year,
                            month,
                            day,
                            int(hour),
                            int(match.group("minute")),
                            int(match.group("second")),
                            tzinfo=timezone.utc,
                        )
                        return ParsedVideoFilename(
                            video_id=video_id,
                            date=dt.strftime("%Y-%m-%d"),
                            timestamp=dt.timestamp(),
                            topic=topic,
                        )
                    datetime(year, month, day)
                    return ParsedVideoFilename(
                        video_id=video_id,
                        date=f"{year:04d}-{month:02d}-{day:02d}",
                        timestamp=None,
                        topic=topic,
                    )
                except ValueError:
                    pass
    return ParsedVideoFilename(video_id=stem)


def _iter_video_files(channel_dir: Path) -> list[Path]:
    files: list[Path] = []
    for root, dirs, filenames in os.walk(channel_dir):
        dirs[:] = sorted(d for d in dirs if not d.startswith("."))
        for name in sorted(filenames):
            if name.startswith("."):
                continue
            path = Path(root) / name
            if path.suffix.lower() not in VIDEO_EXTENSIONS:
                continue
            if not path.is_file():
                continue
            files.append(path)
    return files


def scan_media(media_dir: str | os.PathLike[str]) -> ScanResult:
    """Scan the entire media directory without consulting the database."""
    root = Path(media_dir)
    result = ScanResult()
    if not root.exists() or not root.is_dir():
        return result

    try:
        entries = sorted(root.iterdir(), key=lambda p: p.name.lower())
    except OSError:
        return result

    for entry in entries:
        if entry.name.startswith(".") or not entry.is_dir():
            continue
        channel = ScannedChannel(username=entry.name, path=entry)
        for file_path in _iter_video_files(entry):
            try:
                filesize = file_path.stat().st_size
            except OSError:
                continue
            parsed = parse_video_filename(file_path.name)
            upload_date = (
                parsed.date.replace("-", "") if parsed.date else None
            )
            channel.videos.append(
                ScannedVideo(
                    channel=entry.name,
                    video_id=parsed.video_id,
                    filename=file_path.name,
                    filepath=file_path.relative_to(root).as_posix(),
                    absolute_path=file_path,
                    extension=file_path.suffix.lower().lstrip("."),
                    filesize=filesize,
                    upload_timestamp=parsed.timestamp,
                    upload_date=upload_date,
                )
            )
        result.channels.append(channel)
    return result
