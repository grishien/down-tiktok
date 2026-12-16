"""Data models for the SQLite archive index."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Any, Optional


class DownloadStatus(str, Enum):
    """Persisted download state of a video record."""

    DOWNLOADED = "downloaded"
    PENDING = "pending"
    DOWNLOADING = "downloading"
    FAILED = "failed"
    MISSING = "missing"


class ScanStatus(str, Enum):
    """Persisted outcome of the most recent remote channel scan."""

    NEVER = "never"
    OK = "ok"
    INCOMPLETE = "incomplete"
    FAILED = "failed"


@dataclass
class ChannelRecord:
    id: Optional[int]
    username: str
    display_name: str = ""
    profile_url: str = ""
    description: str = ""
    notes: str = ""
    follower_count: Optional[int] = None
    created_at: str = ""
    updated_at: str = ""
    last_scan_at: Optional[str] = None
    last_scan_attempt_at: Optional[str] = None
    last_scan_status: str = ScanStatus.NEVER.value
    last_scan_error: str = ""
    new_video_count: int = 0

    @classmethod
    def from_row(cls, row: Any) -> "ChannelRecord":
        return cls(
            id=row["id"],
            username=row["username"],
            display_name=row["display_name"],
            profile_url=row["profile_url"],
            description=row["description"],
            notes=row["notes"],
            follower_count=row["follower_count"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
            last_scan_at=row["last_scan_at"],
            last_scan_attempt_at=row["last_scan_attempt_at"],
            last_scan_status=row["last_scan_status"],
            last_scan_error=row["last_scan_error"],
            new_video_count=int(row["new_video_count"]),
        )


@dataclass
class VideoRecord:
    id: Optional[int]
    video_id: str
    channel_id: int
    title: str = ""
    caption: str = ""
    upload_timestamp: Optional[float] = None
    upload_date: Optional[str] = None
    duration: Optional[float] = None
    url: str = ""
    filename: str = ""
    filepath: str = ""
    extension: str = ""
    filesize: int = 0
    download_status: str = DownloadStatus.DOWNLOADED.value
    created_at: str = ""
    updated_at: str = ""

    @classmethod
    def from_row(cls, row: Any) -> "VideoRecord":
        return cls(
            id=row["id"],
            video_id=row["video_id"],
            channel_id=row["channel_id"],
            title=row["title"],
            caption=row["caption"],
            upload_timestamp=row["upload_timestamp"],
            upload_date=row["upload_date"],
            duration=row["duration"],
            url=row["url"],
            filename=row["filename"],
            filepath=row["filepath"],
            extension=row["extension"],
            filesize=row["filesize"],
            download_status=row["download_status"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )


@dataclass
class ChannelStats:
    channel_id: int
    username: str
    video_count: int
    total_size: int
