"""Archive manager: reconciles SQLite index with the media filesystem."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from ..core.urls import normalize_profile_url

from .db import ArchiveDatabase, DEFAULT_DB_PATH
from .models import ChannelRecord, ChannelStats, DownloadStatus, VideoRecord
from .scanner import ScanResult, ScannedVideo, scan_media

DEFAULT_MEDIA_DIR = Path("media")


@dataclass
class ReconcileResult:
    scan: ScanResult
    added_channels: list[str] = field(default_factory=list)
    updated_channels: list[str] = field(default_factory=list)
    removed_channels: list[str] = field(default_factory=list)
    added_videos: list[str] = field(default_factory=list)
    updated_videos: list[str] = field(default_factory=list)
    removed_videos: list[str] = field(default_factory=list)
    stats: list[ChannelStats] = field(default_factory=list)


def _channel_profile_url(folder_name: str) -> str:
    try:
        return normalize_profile_url(folder_name)
    except ValueError:
        return ""


class ArchiveManager:
    """High-level API combining the SQLite index and the media directory."""

    def __init__(
        self,
        db_path: str | os.PathLike[str] = DEFAULT_DB_PATH,
        media_dir: str | os.PathLike[str] = DEFAULT_MEDIA_DIR,
    ) -> None:
        self.media_dir = Path(media_dir)
        self.db = ArchiveDatabase(db_path)
        self.db_path = self.db.path

    def close(self) -> None:
        self.db.close()

    def __enter__(self) -> "ArchiveManager":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

    # ------------------------------------------------------------------
    # Scanning and reconciliation
    # ------------------------------------------------------------------
    def scan_media(self) -> ScanResult:
        """Scan the media directory without changing the database."""
        return scan_media(self.media_dir)

    def reconcile(self) -> ReconcileResult:
        """Synchronize the database index with the media directory.

        The filesystem is the source of truth: folders become channels, video
        files become video records, and stale database rows are removed. Media
        files are never modified or deleted.
        """
        scan = self.scan_media()
        result = ReconcileResult(scan=scan)

        # Map existing database channels by case-insensitive username.
        existing_channels = {
            channel.username.lower(): channel for channel in self.db.list_channels()
        }
        channel_ids: dict[str, int] = {}
        discovered_names_lower: set[str] = set()

        for scanned_channel in scan.channels:
            key = scanned_channel.username.lower()
            discovered_names_lower.add(key)
            existing = existing_channels.get(key)
            if existing is None:
                created = self.db.create_channel(
                    username=scanned_channel.username,
                    profile_url=_channel_profile_url(scanned_channel.username),
                )
                channel_ids[key] = created.id
                result.added_channels.append(created.username)
            else:
                channel_ids[key] = existing.id
                updates = {}
                if not existing.profile_url:
                    url = _channel_profile_url(existing.username)
                    if url:
                        updates["profile_url"] = url
                if updates:
                    self.db.update_channel(existing.id, **updates)
                    result.updated_channels.append(existing.username)

        existing_videos = {video.video_id: video for video in self.db.list_videos()}

        for username_lower, channel in existing_channels.items():
            if username_lower not in discovered_names_lower:
                self.db.delete_channel(channel.id)
                result.removed_channels.append(channel.username)

        # Reconcile video records.
        scanned_ids: set[str] = set()

        for scanned_video in scan.videos:
            scanned_ids.add(scanned_video.video_id)
            channel_id = channel_ids[scanned_video.channel.lower()]
            existing_video = existing_videos.get(scanned_video.video_id)
            if existing_video is None:
                self.db.create_video(
                    video_id=scanned_video.video_id,
                    channel_id=channel_id,
                    upload_timestamp=scanned_video.upload_timestamp,
                    upload_date=scanned_video.upload_date,
                    filename=scanned_video.filename,
                    filepath=scanned_video.filepath,
                    extension=scanned_video.extension,
                    filesize=scanned_video.filesize,
                    download_status=DownloadStatus.DOWNLOADED,
                )
                result.added_videos.append(scanned_video.video_id)
            else:
                updates = self._video_updates(
                    existing_video, channel_id, scanned_video
                )
                if updates:
                    self.db.update_video(existing_video.video_id, **updates)
                    result.updated_videos.append(existing_video.video_id)

        for video_id in existing_videos:
            if video_id not in scanned_ids:
                self.db.delete_video(video_id)
                result.removed_videos.append(video_id)

        result.stats = self.db.get_all_channel_stats()
        return result

    @staticmethod
    def _video_updates(
        existing: VideoRecord, channel_id: int, scanned: ScannedVideo
    ) -> dict:
        updates: dict = {}
        if existing.channel_id != channel_id:
            updates["channel_id"] = channel_id
        if existing.filename != scanned.filename:
            updates["filename"] = scanned.filename
        if existing.filepath != scanned.filepath:
            updates["filepath"] = scanned.filepath
        if existing.extension != scanned.extension:
            updates["extension"] = scanned.extension
        if existing.filesize != scanned.filesize:
            updates["filesize"] = scanned.filesize
        if existing.download_status != DownloadStatus.DOWNLOADED.value:
            updates["download_status"] = DownloadStatus.DOWNLOADED.value
        # Fill inferred date only when metadata is not already known.
        if existing.upload_timestamp is None and scanned.upload_timestamp is not None:
            updates["upload_timestamp"] = scanned.upload_timestamp
        if scanned.upload_date and existing.upload_date != scanned.upload_date:
            if existing.upload_timestamp is None or not existing.upload_date:
                updates["upload_date"] = scanned.upload_date
        return updates

    # ------------------------------------------------------------------
    # Convenience queries
    # ------------------------------------------------------------------
    def get_channel_stats(self, username: str) -> Optional[ChannelStats]:
        channel = self.db.get_channel_by_username(username)
        if channel is None:
            return None
        return self.db.get_channel_stats(channel.id)

    def list_channel_stats(self) -> list[ChannelStats]:
        return self.db.get_all_channel_stats()

    def get_channel(self, username: str) -> Optional[ChannelRecord]:
        return self.db.get_channel_by_username(username)

    def set_channel_notes(
        self, username: str, notes: str
    ) -> Optional[ChannelRecord]:
        """Persist free-form notes describing what a channel is about."""
        channel = self.db.get_channel_by_username(username)
        if channel is None:
            return None
        return self.db.update_channel(channel.id, notes=(notes or "").strip())

    def list_videos(self, username: Optional[str] = None) -> list[VideoRecord]:
        if username is None:
            return self.db.list_videos()
        channel = self.db.get_channel_by_username(username)
        if channel is None:
            return []
        return self.db.list_videos(channel.id)
