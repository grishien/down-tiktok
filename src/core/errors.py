"""Exception types used by the core download engine."""

from __future__ import annotations


class TikTokDownloadError(Exception):
    """Base error raised by the download engine integration."""


class VideoAccessError(TikTokDownloadError):
    """A video (or profile) cannot be accessed for a known reason."""

    def __init__(self, reason: str, message: str = "") -> None:
        self.reason = reason
        super().__init__(message or reason)


class DownloadFailedError(TikTokDownloadError):
    """A download failed for a transient or unknown reason and may be retried."""


class DownloadCancelledError(TikTokDownloadError):
    """A download was stopped by a user-requested cancellation."""
