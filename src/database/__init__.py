"""SQLite archive index and filesystem reconciliation."""

from .db import ArchiveDatabase, DEFAULT_DB_PATH
from .manager import ArchiveManager, ReconcileResult
from .models import ChannelRecord, ChannelStats, DownloadStatus, ScanStatus, VideoRecord
from .scanner import (
    VIDEO_EXTENSIONS,
    ParsedVideoFilename,
    ScannedChannel,
    ScannedVideo,
    ScanResult,
    parse_video_filename,
    scan_media,
)

__all__ = [
    "ArchiveDatabase",
    "ArchiveManager",
    "ChannelRecord",
    "ChannelStats",
    "DEFAULT_DB_PATH",
    "DownloadStatus",
    "ParsedVideoFilename",
    "ReconcileResult",
    "ScanResult",
    "ScannedChannel",
    "ScannedVideo",
    "ScanStatus",
    "VIDEO_EXTENSIONS",
    "VideoRecord",
    "parse_video_filename",
    "scan_media",
]
