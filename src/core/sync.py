"""Incremental channel synchronization for the local TikTok archive."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Optional

from ..database import (
    ArchiveManager,
    ChannelRecord,
    DownloadStatus,
    ScanStatus,
    parse_video_filename,
    scan_media,
)
from .downloader import TikTokDownloader
from .models import ChannelScan, DownloadResult
from .urls import TIKTOK_PROFILE_BASE, extract_username, normalize_profile_url
from .ytdlp_integration import YTDLPClient


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass
class ChannelSyncResult:
    """Outcome of a metadata-only refresh for one channel."""

    username: str
    profile_url: str
    status: str
    complete: bool
    remote_video_ids: list[str] = field(default_factory=list)
    local_video_ids: list[str] = field(default_factory=list)
    new_video_ids: list[str] = field(default_factory=list)
    video_urls: dict[str, str] = field(default_factory=dict)
    new_video_count: Optional[int] = None
    last_scan_at: Optional[str] = None
    error: Optional[str] = None


@dataclass
class ChannelUpdateResult:
    """Outcome of refreshing a channel and downloading its missing videos."""

    channel: str
    scan: ChannelSyncResult
    download_results: list[DownloadResult] = field(default_factory=list)
    new_video_count: Optional[int] = None
    error: Optional[str] = None
    cancelled: bool = False


@dataclass
class ChannelSyncState:
    """Persisted synchronization information for an existing channel."""

    username: str
    new_video_count: int
    last_scan_at: Optional[str]
    last_scan_attempt_at: Optional[str]
    last_scan_status: str
    last_scan_error: str
    up_to_date: bool


class ArchiveSynchronizer:
    """Detect new videos remotely and incrementally download missing ones."""

    def __init__(
        self,
        manager: ArchiveManager,
        client: Optional[YTDLPClient] = None,
        downloader: Optional[TikTokDownloader] = None,
        now_func: Optional[Callable[[], str]] = None,
    ) -> None:
        self.manager = manager
        if downloader is None:
            if client is None:
                client = YTDLPClient()
            downloader = TikTokDownloader(
                media_dir=manager.media_dir,
                archive_path=manager.db_path.parent / "download_archive.json",
                client=client,
            )
        self.downloader = downloader
        self.client = client or downloader.client
        self._now_func = now_func or _utc_now

    # ------------------------------------------------------------------
    # Local and remote discovery
    # ------------------------------------------------------------------
    def _local_video_ids(self, username: str) -> list[str]:
        """Read downloaded video IDs from the filesystem for a channel."""
        local_ids: list[str] = []
        seen: set[str] = set()
        target = username.lower()
        for channel in scan_media(self.manager.media_dir).channels:
            if channel.username.lower() != target:
                continue
            for video in channel.videos:
                if video.video_id not in seen:
                    seen.add(video.video_id)
                    local_ids.append(video.video_id)
        return local_ids

    def _ensure_channel(self, username: str, profile_url: str) -> ChannelRecord:
        record = self.manager.db.get_channel_by_username(username)
        if record is None:
            return self.manager.db.create_channel(
                username=username, profile_url=profile_url
            )
        if not record.profile_url and profile_url:
            updated = self.manager.db.update_channel(
                record.id, profile_url=profile_url
            )
            if updated is not None:
                return updated
        return record

    # ------------------------------------------------------------------
    # Refresh (metadata-only scanning)
    # ------------------------------------------------------------------
    def refresh_channel(self, channel_input: str) -> ChannelSyncResult:
        """Scan a channel without downloading video files and update its state."""
        try:
            profile_url = normalize_profile_url(channel_input)
            username = extract_username(channel_input)
        except ValueError as exc:
            return ChannelSyncResult(
                username=str(channel_input or ""),
                profile_url="",
                status=ScanStatus.FAILED.value,
                complete=False,
                error=str(exc),
            )

        record = self._ensure_channel(username, profile_url)
        attempt_at = self._now_func()

        try:
            scan: ChannelScan = self.client.scan_channel_videos(profile_url)
        except Exception as exc:
            message = str(exc) or exc.__class__.__name__
            updated = self._mark_scan_failure(
                record, attempt_at, ScanStatus.FAILED, message
            )
            return ChannelSyncResult(
                username=record.username,
                profile_url=profile_url,
                status=ScanStatus.FAILED.value,
                complete=False,
                new_video_count=None,
                last_scan_at=updated.last_scan_at if updated else record.last_scan_at,
                error=message,
            )

        if not scan.complete:
            message = scan.error or "Incomplete channel scan"
            updated = self._mark_scan_failure(
                record, attempt_at, ScanStatus.INCOMPLETE, message
            )
            return ChannelSyncResult(
                username=record.username,
                profile_url=profile_url,
                status=ScanStatus.INCOMPLETE.value,
                complete=False,
                remote_video_ids=list(scan.video_ids),
                video_urls=dict(scan.video_urls),
                new_video_count=None,
                last_scan_at=updated.last_scan_at if updated else record.last_scan_at,
                error=message,
            )

        remote_ids: list[str] = []
        seen: set[str] = set()
        for video_id in scan.video_ids:
            if video_id not in seen:
                seen.add(video_id)
                remote_ids.append(video_id)
        local_ids = self._local_video_ids(record.username)
        local_set = set(local_ids)
        missing_ids = [
            video_id for video_id in remote_ids if video_id not in local_set
        ]

        updated = self.manager.db.update_channel(
            record.id,
            last_scan_at=attempt_at,
            last_scan_attempt_at=attempt_at,
            last_scan_status=ScanStatus.OK.value,
            last_scan_error="",
            new_video_count=len(missing_ids),
        )
        return ChannelSyncResult(
            username=record.username,
            profile_url=profile_url,
            status=ScanStatus.OK.value,
            complete=True,
            remote_video_ids=remote_ids,
            local_video_ids=local_ids,
            new_video_ids=missing_ids,
            video_urls=dict(scan.video_urls),
            new_video_count=len(missing_ids),
            last_scan_at=updated.last_scan_at if updated else attempt_at,
        )

    def _mark_scan_failure(
        self,
        record: ChannelRecord,
        attempt_at: str,
        status: ScanStatus,
        message: str,
    ) -> Optional[ChannelRecord]:
        """Record a failed/incomplete attempt without changing scan success data."""
        return self.manager.db.update_channel(
            record.id,
            last_scan_attempt_at=attempt_at,
            last_scan_status=status.value,
            last_scan_error=message,
        )

    def refresh_all_channels(self) -> list[ChannelSyncResult]:
        """Refresh every existing channel, continuing if one channel fails."""
        results: list[ChannelSyncResult] = []
        for channel in self.manager.db.list_channels():
            try:
                results.append(self.refresh_channel(channel.username))
            except Exception as exc:
                message = str(exc) or exc.__class__.__name__
                attempt_at = self._now_func()
                updated = self._mark_scan_failure(
                    channel, attempt_at, ScanStatus.FAILED, message
                )
                results.append(
                    ChannelSyncResult(
                        username=channel.username,
                        profile_url=channel.profile_url,
                        status=ScanStatus.FAILED.value,
                        complete=False,
                        last_scan_at=(
                            updated.last_scan_at
                            if updated
                            else channel.last_scan_at
                        ),
                        error=message,
                    )
                )
        return results

    # ------------------------------------------------------------------
    # Incremental downloading
    # ------------------------------------------------------------------
    def sync_channel(
        self,
        channel_input: str,
        cancel_event=None,
        progress_callback: Optional[Callable[[dict], None]] = None,
    ) -> ChannelUpdateResult:
        """Refresh a channel and download only videos missing locally."""

        def notify(event: dict) -> None:
            if progress_callback is not None:
                try:
                    progress_callback(event)
                except Exception:
                    pass

        def is_cancelled() -> bool:
            return cancel_event is not None and cancel_event.is_set()

        if cancel_event is not None:
            self.downloader.cancel_event = cancel_event
        notify({"type": "scan_started", "channel": channel_input})
        scan_result = self.refresh_channel(channel_input)
        if not scan_result.complete:
            notify(
                {
                    "type": "scan_failed",
                    "channel": scan_result.username,
                    "error": scan_result.error,
                }
            )
            return ChannelUpdateResult(
                channel=scan_result.username,
                scan=scan_result,
                new_video_count=None,
                error=scan_result.error,
            )

        record = self.manager.db.get_channel_by_username(scan_result.username)
        if record is None:
            return ChannelUpdateResult(
                channel=scan_result.username,
                scan=scan_result,
                new_video_count=None,
                error="Channel record is missing",
            )

        total = len(scan_result.new_video_ids)
        notify(
            {
                "type": "scan_complete",
                "channel": record.username,
                "total": total,
                "new_video_count": total,
            }
        )
        download_results: list[DownloadResult] = []
        completed_count = 0
        cancelled = False
        for index, video_id in enumerate(scan_result.new_video_ids, start=1):
            if is_cancelled():
                cancelled = True
                break
            notify(
                {
                    "type": "video_started",
                    "channel": record.username,
                    "video_id": video_id,
                    "index": index,
                    "total": total,
                    "downloaded_count": completed_count,
                }
            )
            url = scan_result.video_urls.get(video_id) or (
                f"{TIKTOK_PROFILE_BASE}/@{record.username}/video/{video_id}"
            )
            result = self.downloader.download_video(url, channel=record.username)
            download_results.append(result)
            if result.status in ("completed", "skipped"):
                completed_count += 1
                self._index_downloaded_file(record, video_id, url, result)
            notify(
                {
                    "type": "video_finished",
                    "channel": record.username,
                    "video_id": video_id,
                    "index": index,
                    "total": total,
                    "downloaded_count": completed_count,
                    "status": result.status,
                    "error": result.error,
                }
            )
            if result.status == "cancelled" or is_cancelled():
                cancelled = True
                break

        local_ids = set(self._local_video_ids(record.username))
        remaining = [
            video_id
            for video_id in scan_result.remote_video_ids
            if video_id not in local_ids
        ]
        self.manager.db.update_channel(
            record.id, new_video_count=len(remaining)
        )
        if cancelled:
            notify(
                {
                    "type": "cancelled",
                    "channel": record.username,
                    "total": total,
                    "downloaded_count": completed_count,
                }
            )
        return ChannelUpdateResult(
            channel=record.username,
            scan=scan_result,
            download_results=download_results,
            new_video_count=len(remaining),
            cancelled=cancelled,
        )

    def _index_downloaded_file(
        self,
        channel: ChannelRecord,
        video_id: str,
        url: str,
        result: DownloadResult,
    ) -> None:
        """Keep the SQLite index in step with a newly downloaded file."""
        if not result.filepath:
            return
        filepath = Path(result.filepath)
        if not filepath.is_file():
            return
        try:
            relative = filepath.resolve().relative_to(
                self.manager.media_dir.resolve()
            ).as_posix()
        except (OSError, ValueError):
            return
        try:
            filesize = filepath.stat().st_size
        except OSError:
            filesize = 0
        parsed = parse_video_filename(filepath.name)
        upload_date = parsed.date.replace("-", "") if parsed.date else None
        extension = filepath.suffix.lower().lstrip(".")
        existing = self.manager.db.get_video(video_id)
        if existing is not None:
            self.manager.db.update_video(
                video_id,
                channel_id=channel.id,
                url=url or existing.url,
                filename=filepath.name,
                filepath=relative,
                extension=extension,
                filesize=filesize,
                download_status=DownloadStatus.DOWNLOADED,
                upload_timestamp=(
                    existing.upload_timestamp
                    if existing.upload_timestamp is not None
                    else parsed.timestamp
                ),
                upload_date=existing.upload_date or upload_date,
            )
        else:
            self.manager.db.create_video(
                video_id=video_id,
                channel_id=channel.id,
                upload_timestamp=parsed.timestamp,
                upload_date=upload_date,
                url=url,
                filename=filepath.name,
                filepath=relative,
                extension=extension,
                filesize=filesize,
                download_status=DownloadStatus.DOWNLOADED,
            )

    # ------------------------------------------------------------------
    # New-video count display helpers
    # ------------------------------------------------------------------
    @staticmethod
    def _state_from_record(record: ChannelRecord) -> ChannelSyncState:
        return ChannelSyncState(
            username=record.username,
            new_video_count=record.new_video_count,
            last_scan_at=record.last_scan_at,
            last_scan_attempt_at=record.last_scan_attempt_at,
            last_scan_status=record.last_scan_status,
            last_scan_error=record.last_scan_error,
            up_to_date=(
                record.last_scan_status == ScanStatus.OK.value
                and record.new_video_count == 0
            ),
        )

    def get_channel_sync_state(self, username: str) -> Optional[ChannelSyncState]:
        record = self.manager.db.get_channel_by_username(username)
        if record is None:
            return None
        return self._state_from_record(record)

    def list_channel_sync_states(self) -> list[ChannelSyncState]:
        return [
            self._state_from_record(record)
            for record in self.manager.db.list_channels()
        ]

    def get_new_video_count(self, username: str) -> Optional[int]:
        state = self.get_channel_sync_state(username)
        return state.new_video_count if state is not None else None

    def get_new_video_counts(self) -> dict[str, int]:
        return {
            state.username: state.new_video_count
            for state in self.list_channel_sync_states()
        }
