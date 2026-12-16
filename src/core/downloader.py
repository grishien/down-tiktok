"""High-level TikTok download engine with archive, retries, and events."""

from __future__ import annotations

import os
import queue
import threading
import time
from pathlib import Path
from typing import Any, Callable, Optional

from .archive import DownloadArchive
from .errors import DownloadCancelledError, VideoAccessError
from .filenames import _sanitize_video_id, build_video_filename, sanitize_component
from .models import (
    ChannelDownloadResult,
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
from .ytdlp_integration import YTDLPClient


class TikTokDownloader:
    """Download TikTok videos and channels into channel-specific directories."""

    def __init__(
        self,
        media_dir: str | os.PathLike[str] = "media",
        archive_path: str | os.PathLike[str] = "data/download_archive.json",
        client: Optional[YTDLPClient] = None,
        max_retries: int = 3,
        retry_delay: float = 1.0,
        sleep_func: Callable[[float], None] = time.sleep,
        event_callback: Optional[Callable[[DownloadEvent], None]] = None,
        cancel_event: Optional[threading.Event] = None,
    ) -> None:
        self.media_dir = Path(media_dir)
        self.archive = DownloadArchive(archive_path)
        self.client = client or YTDLPClient()
        self.max_retries = max(0, int(max_retries))
        self.retry_delay = max(0.0, float(retry_delay))
        self.sleep_func = sleep_func
        self.cancel_event = cancel_event
        self.events: "queue.Queue[DownloadEvent]" = queue.Queue()
        self.last_progress: Optional[DownloadProgress] = None
        self._listeners: list[Callable[[DownloadEvent], None]] = []
        self._listener_lock = threading.Lock()
        if event_callback is not None:
            self.add_event_listener(event_callback)

    def add_event_listener(self, callback: Callable[[DownloadEvent], None]) -> None:
        with self._listener_lock:
            self._listeners.append(callback)

    def _emit(self, event: DownloadEvent) -> None:
        self.events.put(event)
        with self._listener_lock:
            listeners = list(self._listeners)
        for listener in listeners:
            try:
                listener(event)
            except Exception:
                # Listener errors must never abort a download.
                pass

    def channel_directory(self, channel: str) -> Path:
        """Return the channel-specific storage directory inside ``media/``."""
        username = extract_username(channel)
        safe_name = sanitize_component(username, max_length=80) or "unknown"
        return self.media_dir / safe_name

    def _find_existing_file(self, channel_dir: Path, video_id: str) -> Optional[Path]:
        if not channel_dir.exists():
            return None
        safe_id = _sanitize_video_id(video_id)
        matches = sorted(channel_dir.glob(f"*-{safe_id}.*"))
        for match in matches:
            if match.is_file() and match.suffix.lower() != ".part":
                return match
        return None

    def _make_progress_hook(
        self,
        video: VideoMetadata,
        target: Path,
        channel: str,
    ) -> Callable[[dict[str, Any]], None]:
        def hook(data: dict[str, Any]) -> None:
            if self.cancel_event is not None and self.cancel_event.is_set():
                raise DownloadCancelledError("Download cancelled")
            if not isinstance(data, dict):
                return
            status = str(data.get("status") or "")
            downloaded = int(data.get("downloaded_bytes") or 0)
            total = data.get("total_bytes")
            if total is None:
                total = data.get("total_bytes_estimate")
            total_int = int(total) if total is not None else None
            percent = None
            if total_int:
                percent = round(downloaded / total_int * 100, 2)
            speed = data.get("speed")
            eta = data.get("eta")
            progress = DownloadProgress(
                video_id=video.id,
                filename=target.name,
                status=status,
                downloaded_bytes=downloaded,
                total_bytes=total_int,
                speed=float(speed) if speed is not None else None,
                eta=float(eta) if eta is not None else None,
                fragment_index=data.get("fragment_index"),
                fragment_count=data.get("fragment_count"),
                percent=percent,
            )
            self.last_progress = progress
            self._emit(
                DownloadEvent(
                    event_type=DownloadEventType.PROGRESS,
                    video_id=video.id,
                    url=video.url,
                    channel=channel,
                    filename=target.name,
                    progress=progress,
                )
            )

        return hook

    def _is_cancelled(self) -> bool:
        return self.cancel_event is not None and self.cancel_event.is_set()

    @staticmethod
    def _cancelled_result(
        url: str,
        channel: Optional[str] = None,
        video_id: str = "",
        filename: Optional[str] = None,
        attempts: int = 0,
    ) -> DownloadResult:
        return DownloadResult(
            video_id=video_id,
            url=url,
            status="cancelled",
            filename=filename,
            channel=channel,
            attempts=attempts,
            error="Download cancelled",
            reason="cancelled",
        )

    def download_video(self, url: str, channel: Optional[str] = None) -> DownloadResult:
        """Download a single video URL, returning a result instead of raising."""
        if self._is_cancelled():
            return self._cancelled_result(url, channel)
        try:
            video = self.client.extract_video_info(url)
        except VideoAccessError as exc:
            self._emit(
                DownloadEvent(
                    event_type=DownloadEventType.ERROR,
                    url=url,
                    channel=channel,
                    message=str(exc),
                    reason=exc.reason,
                )
            )
            return DownloadResult(
                video_id="",
                url=url,
                status="failed",
                channel=channel,
                error=str(exc),
                reason=exc.reason,
            )
        except Exception as exc:
            self._emit(
                DownloadEvent(
                    event_type=DownloadEventType.ERROR,
                    url=url,
                    channel=channel,
                    message=str(exc),
                )
            )
            return DownloadResult(
                video_id="",
                url=url,
                status="failed",
                channel=channel,
                error=str(exc),
            )

        if self._is_cancelled():
            return self._cancelled_result(url, channel, video_id=video.id)

        channel_name = channel
        if not channel_name:
            try:
                channel_name = extract_username_from_url(video.url) or extract_username_from_url(url)
            except ValueError:
                channel_name = None
        channel_name = channel_name or "unknown"
        try:
            channel_dir = self.channel_directory(channel_name)
        except ValueError:
            safe_name = sanitize_component(channel_name) or "unknown"
            channel_dir = self.media_dir / safe_name

        if self.archive.contains(video.id):
            existing = self._find_existing_file(channel_dir, video.id)
            if existing is not None:
                self._emit(
                    DownloadEvent(
                        event_type=DownloadEventType.SKIPPED,
                        video_id=video.id,
                        url=video.url,
                        channel=channel_name,
                        filename=existing.name,
                        filepath=str(existing),
                        message="Video is already in the download archive",
                        reason="already_downloaded",
                    )
                )
                return DownloadResult(
                    video_id=video.id,
                    url=video.url,
                    status="skipped",
                    filename=existing.name,
                    filepath=str(existing),
                    channel=channel_name,
                    reason="already_downloaded",
                )
            # The filesystem is the source of truth: the archived file is
            # gone, so forget the stale archive entry and download it again.
            self.archive.remove(video.id)

        existing = self._find_existing_file(channel_dir, video.id)
        if existing is not None:
            self.archive.add(video.id)
            self._emit(
                DownloadEvent(
                    event_type=DownloadEventType.SKIPPED,
                    video_id=video.id,
                    url=video.url,
                    channel=channel_name,
                    filename=existing.name,
                    filepath=str(existing),
                    message="Video file already exists in the channel directory",
                    reason="file_exists",
                )
            )
            return DownloadResult(
                video_id=video.id,
                url=video.url,
                status="skipped",
                filename=existing.name,
                filepath=str(existing),
                channel=channel_name,
                reason="file_exists",
            )

        filename = build_video_filename(video)
        target = channel_dir / filename
        try:
            channel_dir.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            message = f"Cannot create channel directory {channel_dir}: {exc}"
            self._emit(
                DownloadEvent(
                    event_type=DownloadEventType.ERROR,
                    video_id=video.id,
                    url=video.url,
                    channel=channel_name,
                    filename=filename,
                    message=message,
                )
            )
            return DownloadResult(
                video_id=video.id,
                url=video.url,
                status="failed",
                filename=filename,
                channel=channel_name,
                error=message,
            )

        self._emit(
            DownloadEvent(
                event_type=DownloadEventType.STARTED,
                video_id=video.id,
                url=video.url,
                channel=channel_name,
                filename=filename,
                filepath=str(target),
            )
        )

        hook = self._make_progress_hook(video, target, channel_name)
        attempt = 0
        while True:
            if self._is_cancelled():
                return self._cancelled_result(
                    url, channel_name, video_id=video.id, filename=filename
                )
            attempt += 1
            try:
                filepath = Path(
                    self.client.download_video(
                        video.url,
                        target,
                        progress_hooks=[hook],
                        retries=self.max_retries,
                    )
                )
                self.archive.add(video.id)
                self._emit(
                    DownloadEvent(
                        event_type=DownloadEventType.COMPLETED,
                        video_id=video.id,
                        url=video.url,
                        channel=channel_name,
                        filename=filepath.name,
                        filepath=str(filepath),
                    )
                )
                return DownloadResult(
                    video_id=video.id,
                    url=video.url,
                    status="completed",
                    filename=filepath.name,
                    filepath=str(filepath),
                    channel=channel_name,
                    attempts=attempt,
                )
            except VideoAccessError as exc:
                self._emit(
                    DownloadEvent(
                        event_type=DownloadEventType.ERROR,
                        video_id=video.id,
                        url=video.url,
                        channel=channel_name,
                        filename=filename,
                        message=str(exc),
                        reason=exc.reason,
                    )
                )
                return DownloadResult(
                    video_id=video.id,
                    url=video.url,
                    status="failed",
                    filename=filename,
                    channel=channel_name,
                    attempts=attempt,
                    error=str(exc),
                    reason=exc.reason,
                )
            except Exception as exc:
                if self._is_cancelled():
                    return self._cancelled_result(
                        url, channel_name, video_id=video.id,
                        filename=filename, attempts=attempt,
                    )
                message = str(exc) or exc.__class__.__name__
                if attempt <= self.max_retries:
                    self._emit(
                        DownloadEvent(
                            event_type=DownloadEventType.RETRY,
                            video_id=video.id,
                            url=video.url,
                            channel=channel_name,
                            filename=filename,
                            message=f"Attempt {attempt} failed, retrying: {message}",
                        )
                    )
                    if self.retry_delay > 0:
                        if self.cancel_event is not None:
                            if self.cancel_event.wait(self.retry_delay):
                                return self._cancelled_result(
                                    url, channel_name, video_id=video.id,
                                    filename=filename, attempts=attempt,
                                )
                        else:
                            self.sleep_func(self.retry_delay)
                    continue
                self._emit(
                    DownloadEvent(
                        event_type=DownloadEventType.ERROR,
                        video_id=video.id,
                        url=video.url,
                        channel=channel_name,
                        filename=filename,
                        message=message,
                    )
                )
                return DownloadResult(
                    video_id=video.id,
                    url=video.url,
                    status="failed",
                    filename=filename,
                    channel=channel_name,
                    attempts=attempt,
                    error=message,
                )

    def download_channel(self, channel_input: str) -> ChannelDownloadResult:
        """Extract channel metadata and download all listed channel videos."""
        try:
            profile_url = normalize_profile_url(channel_input)
        except ValueError as exc:
            self._emit(
                DownloadEvent(
                    event_type=DownloadEventType.ERROR,
                    url=channel_input,
                    message=str(exc),
                )
            )
            return ChannelDownloadResult(channel=None, error=str(exc))

        try:
            channel_metadata = self.client.extract_channel_metadata(profile_url)
        except VideoAccessError as exc:
            self._emit(
                DownloadEvent(
                    event_type=DownloadEventType.ERROR,
                    url=profile_url,
                    message=str(exc),
                    reason=exc.reason,
                )
            )
            return ChannelDownloadResult(channel=None, error=str(exc))
        except Exception as exc:
            self._emit(
                DownloadEvent(
                    event_type=DownloadEventType.ERROR,
                    url=profile_url,
                    message=str(exc),
                )
            )
            return ChannelDownloadResult(channel=None, error=str(exc))

        username = channel_metadata.username or extract_username(profile_url)
        self._emit(
            DownloadEvent(
                event_type=DownloadEventType.CHANNEL_STARTED,
                url=profile_url,
                channel=username,
            )
        )

        try:
            video_urls = self.client.extract_channel_video_urls(profile_url)
        except Exception as exc:
            message = str(exc)
            self._emit(
                DownloadEvent(
                    event_type=DownloadEventType.ERROR,
                    url=profile_url,
                    channel=username,
                    message=message,
                )
            )
            return ChannelDownloadResult(
                channel=channel_metadata,
                error=message,
            )

        results = []
        for video_url in video_urls:
            results.append(self.download_video(video_url, channel=username))

        completed = sum(1 for result in results if result.status == "completed")
        skipped = sum(1 for result in results if result.status == "skipped")
        failed = sum(1 for result in results if result.status == "failed")
        self._emit(
            DownloadEvent(
                event_type=DownloadEventType.CHANNEL_COMPLETED,
                url=profile_url,
                channel=username,
                message=(
                    f"Channel finished: {completed} downloaded, "
                    f"{skipped} skipped, {failed} failed"
                ),
            )
        )
        return ChannelDownloadResult(channel=channel_metadata, results=results)
