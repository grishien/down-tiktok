"""Core TikTok download engine."""

from .archive import DownloadArchive
from .downloader import TikTokDownloader
from .errors import (
    DownloadCancelledError,
    DownloadFailedError,
    TikTokDownloadError,
    VideoAccessError,
)
from .filenames import (
    build_video_filename,
    format_publication_date,
    generate_topic,
    sanitize_component,
    sanitize_filename,
)
from .models import (
    ChannelDownloadResult,
    ChannelMetadata,
    ChannelScan,
    DownloadEvent,
    DownloadEventType,
    DownloadProgress,
    DownloadResult,
    VideoMetadata,
)
from .urls import (
    extract_username,
    extract_username_from_url,
    normalize_profile_url,
)
from .ytdlp_integration import (
    YTDLPClient,
    classify_error_message,
    friendly_access_error_message,
)
from .sync import (
    ArchiveSynchronizer,
    ChannelSyncResult,
    ChannelSyncState,
    ChannelUpdateResult,
)

__all__ = [
    "ArchiveSynchronizer",
    "ChannelDownloadResult",
    "ChannelMetadata",
    "ChannelScan",
    "ChannelSyncResult",
    "ChannelSyncState",
    "ChannelUpdateResult",
    "DownloadArchive",
    "DownloadCancelledError",
    "DownloadEvent",
    "DownloadEventType",
    "DownloadFailedError",
    "DownloadProgress",
    "DownloadResult",
    "TikTokDownloadError",
    "TikTokDownloader",
    "VideoAccessError",
    "VideoMetadata",
    "YTDLPClient",
    "build_video_filename",
    "classify_error_message",
    "extract_username",
    "extract_username_from_url",
    "format_publication_date",
    "friendly_access_error_message",
    "generate_topic",
    "normalize_profile_url",
    "sanitize_component",
    "sanitize_filename",
]
