"""Data models for the core download engine."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Optional


@dataclass
class VideoMetadata:
    id: str
    title: str
    caption: str
    timestamp: Optional[float]
    upload_date: Optional[str]
    duration: Optional[float]
    url: str
    ext: str = "mp4"


@dataclass
class ChannelMetadata:
    username: str
    url: str
    display_name: str = ""
    description: str = ""
    follower_count: Optional[int] = None
    video_count: Optional[int] = None


@dataclass
class ChannelScan:
    """Metadata-only scan of the videos currently available for a channel."""

    username: str
    profile_url: str = ""
    video_ids: list[str] = field(default_factory=list)
    video_urls: dict[str, str] = field(default_factory=dict)
    declared_video_count: Optional[int] = None
    complete: bool = True
    error: Optional[str] = None


class DownloadEventType(str, Enum):
    CHANNEL_STARTED = "channel_started"
    CHANNEL_COMPLETED = "channel_completed"
    STARTED = "started"
    PROGRESS = "progress"
    RETRY = "retry"
    COMPLETED = "completed"
    SKIPPED = "skipped"
    ERROR = "error"


@dataclass
class DownloadProgress:
    video_id: str
    filename: str
    status: str
    downloaded_bytes: int = 0
    total_bytes: Optional[int] = None
    speed: Optional[float] = None
    eta: Optional[float] = None
    fragment_index: Optional[int] = None
    fragment_count: Optional[int] = None
    percent: Optional[float] = None


@dataclass
class DownloadEvent:
    event_type: DownloadEventType
    video_id: Optional[str] = None
    url: Optional[str] = None
    channel: Optional[str] = None
    filename: Optional[str] = None
    message: str = ""
    reason: Optional[str] = None
    progress: Optional[DownloadProgress] = None
    filepath: Optional[str] = None


@dataclass
class DownloadResult:
    video_id: str
    url: str
    status: str  # "completed", "skipped", or "failed"
    filename: Optional[str] = None
    filepath: Optional[str] = None
    channel: Optional[str] = None
    attempts: int = 0
    error: Optional[str] = None
    reason: Optional[str] = None


@dataclass
class ChannelDownloadResult:
    channel: Optional[ChannelMetadata]
    results: list[DownloadResult] = field(default_factory=list)
    error: Optional[str] = None
