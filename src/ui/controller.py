"""Threaded application controller and thread-safe UI event queue."""

from __future__ import annotations

import os
import queue
import shutil
import subprocess
import sys
import threading
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Optional

from ..core import (
    ArchiveSynchronizer,
    DownloadEvent,
    DownloadEventType,
    TikTokCommentsClient,
    VideoTranscriber,
    extract_username,
    format_comments_text,
    normalize_profile_url,
)
from ..database import ArchiveManager, parse_video_filename


@dataclass
class UIEvent:
    """Message produced on a worker thread and consumed by the UI thread."""

    kind: str
    payload: dict[str, Any] = field(default_factory=dict)


@dataclass
class ChannelSummary:
    username: str
    notes: str
    video_count: int
    total_size: int
    new_video_count: int
    last_scan_status: str
    last_scan_error: str
    last_scan_at: Optional[str]
    directory: str


@dataclass
class VideoRow:
    video_id: str
    filename: str
    publication_date: str
    sort_key: Optional[float]
    filesize: int
    filepath: str
    transcript: str = ""
    has_comments: bool = False


def format_file_size(size: int | float) -> str:
    value = float(max(0, int(size or 0)))
    if value < 1024:
        return f"{int(value)} B"
    for unit in ("KB", "MB", "GB", "TB"):
        value /= 1024.0
        if value < 1024 or unit == "TB":
            return f"{value:.1f} {unit}"
    return f"{value:.1f} TB"


def format_speed(speed: Optional[float]) -> str:
    if speed is None or speed <= 0:
        return "—"
    return f"{format_file_size(speed)}/s"


def _date_info(record: Any) -> tuple[str, Optional[float]]:
    upload_date = getattr(record, "upload_date", None)
    upload_timestamp = getattr(record, "upload_timestamp", None)
    if upload_date:
        digits = str(upload_date).strip()
        if len(digits) == 8 and digits.isdigit():
            display = f"{digits[:4]}-{digits[4:6]}-{digits[6:]}"
            sort_key = upload_timestamp
            if sort_key is None:
                try:
                    sort_key = (
                        datetime(
                            int(digits[:4]),
                            int(digits[4:6]),
                            int(digits[6:]),
                            tzinfo=timezone.utc,
                        )
                        .timestamp()
                    )
                except ValueError:
                    sort_key = None
            return display, sort_key
        return digits[:10], upload_timestamp
    if upload_timestamp is not None:
        try:
            display = datetime.fromtimestamp(
                float(upload_timestamp), tz=timezone.utc
            ).strftime("%Y-%m-%d")
            return display, float(upload_timestamp)
        except (OSError, OverflowError, ValueError):
            pass
    parsed = parse_video_filename(getattr(record, "filename", "") or "")
    if parsed.date:
        return parsed.date, parsed.timestamp
    return "Unknown", None


class UIController:
    """Runs archive operations off the UI thread and publishes events."""

    def __init__(
        self,
        manager: ArchiveManager,
        synchronizer: Optional[ArchiveSynchronizer] = None,
        path_opener: Optional[Callable[[str], Any]] = None,
        transcriber: Optional[VideoTranscriber] = None,
        comments_client: Optional[TikTokCommentsClient] = None,
    ) -> None:
        self.manager = manager
        self.synchronizer = synchronizer or ArchiveSynchronizer(manager)
        self.transcriber = transcriber or VideoTranscriber()
        self.comments_client = comments_client or TikTokCommentsClient()
        self.events: "queue.Queue[UIEvent]" = queue.Queue()
        self._path_opener = path_opener or self._default_open_path
        self._failed_lock = threading.Lock()
        self._failed: list[dict[str, str]] = []
        self._download_lock = threading.Lock()
        self._download_thread: Optional[threading.Thread] = None
        self._download_channel: Optional[str] = None
        self._cancel_event: Optional[threading.Event] = None
        self._threads: list[threading.Thread] = []
        self._threads_lock = threading.Lock()
        self._transcribe_lock = threading.Lock()
        self._transcribing_paths: set[str] = set()
        self._comments_lock = threading.Lock()
        self._comments_in_progress: set[str] = set()
        self._shutting_down = False
        self.synchronizer.downloader.add_event_listener(self._on_download_event)

    # ------------------------------------------------------------------
    # Event plumbing
    # ------------------------------------------------------------------
    def _emit(self, kind: str, **payload: Any) -> None:
        self.events.put(UIEvent(kind=kind, payload=payload))

    def drain_events(self) -> list[UIEvent]:
        drained: list[UIEvent] = []
        while True:
            try:
                drained.append(self.events.get_nowait())
            except queue.Empty:
                break
        return drained

    def _spawn(self, name: str, target: Callable[[], None]) -> threading.Thread:
        def run() -> None:
            try:
                target()
            except Exception as exc:  # pragma: no cover - defensive guard
                self._emit(
                    "error",
                    message=str(exc) or exc.__class__.__name__,
                    retryable=False,
                )
            finally:
                with self._threads_lock:
                    try:
                        self._threads.remove(thread)
                    except ValueError:
                        pass

        thread = threading.Thread(target=run, name=name, daemon=True)
        with self._threads_lock:
            self._threads.append(thread)
        thread.start()
        return thread

    def _register_failure(self, kind: str, target: str) -> None:
        with self._failed_lock:
            if not any(
                op["kind"] == kind and op["target"] == target
                for op in self._failed
            ):
                self._failed.append({"kind": kind, "target": target})

    def _clear_failure(self, kind: str, target: Optional[str] = None) -> None:
        with self._failed_lock:
            self._failed = [
                op
                for op in self._failed
                if not (
                    op["kind"] == kind
                    and (target is None or op["target"] == target)
                )
            ]

    def has_failed_operations(self) -> bool:
        with self._failed_lock:
            return bool(self._failed)

    def get_failed_operations(self) -> list[dict[str, str]]:
        with self._failed_lock:
            return [dict(op) for op in self._failed]

    def retry_failed(self) -> int:
        with self._failed_lock:
            operations = [dict(op) for op in self._failed]
            self._failed = []
        for op in operations:
            kind = op["kind"]
            target = op["target"]
            if kind == "load":
                self.start_app()
            elif kind == "add":
                self.add_channel(target)
            elif kind == "refresh":
                if target:
                    self.refresh_channel(target)
                else:
                    self.refresh_all()
            elif kind == "download":
                if target:
                    self.download_channel(target)
            elif kind == "transcribe":
                if target:
                    self.transcribe_video(target)
            elif kind == "comments":
                if target:
                    self.download_comments(
                        target,
                        parse_video_filename(Path(target).name).video_id,
                    )
        return len(operations)

    # ------------------------------------------------------------------
    # Startup loading and scanning
    # ------------------------------------------------------------------
    def start_app(self) -> None:
        self._spawn("startup-scan", self._startup_worker)

    def _startup_worker(self) -> None:
        try:
            self.manager.reconcile()
        except Exception as exc:
            self._register_failure("load", "")
            self._emit(
                "error",
                message=f"Failed to load archive: {exc}",
                retryable=True,
            )
            self._emit("status", message="Archive load failed.")
            return
        self._clear_failure("load", "")
        channels = self.get_channels()
        self._emit("channels")
        self._emit(
            "status",
            message=(
                f"Archive ready: {len(channels)} channel(s) discovered "
                f"in {self.manager.media_dir}"
            ),
        )

    # ------------------------------------------------------------------
    # Data queries used by the UI thread
    # ------------------------------------------------------------------
    def get_channels(self) -> list[ChannelSummary]:
        scan = self.manager.scan_media()
        directories = {ch.username.lower(): ch.path for ch in scan.channels}
        summaries: list[ChannelSummary] = []
        for record in self.manager.db.list_channels():
            stats = self.manager.db.get_channel_stats(record.id)
            key = record.username.lower()
            directory = directories.get(key)
            if directory is None:
                directory = self.manager.media_dir / record.username
            summaries.append(
                ChannelSummary(
                    username=record.username,
                    notes=record.notes,
                    video_count=stats.video_count if stats else 0,
                    total_size=stats.total_size if stats else 0,
                    new_video_count=record.new_video_count,
                    last_scan_status=record.last_scan_status,
                    last_scan_error=record.last_scan_error,
                    last_scan_at=record.last_scan_at,
                    directory=str(directory),
                )
            )
        return summaries

    @staticmethod
    def comments_sidecar_path(video_path: Path) -> Path:
        return video_path.with_name(video_path.stem + "_comments.txt")

    @staticmethod
    def _read_transcript_sidecar(video_path: Path) -> str:
        sidecar = video_path.with_suffix(".txt")
        try:
            if sidecar.is_file():
                return sidecar.read_text(
                    encoding="utf-8", errors="replace"
                ).strip()
        except OSError:
            return ""
        return ""

    def read_comments(self, filepath: str) -> str:
        path = Path(filepath)
        sidecar = self.comments_sidecar_path(path)
        try:
            if sidecar.is_file():
                return sidecar.read_text(
                    encoding="utf-8", errors="replace"
                ).strip()
        except OSError:
            return ""
        return ""

    def get_videos(self, username: str, sort_desc: bool = True) -> list[VideoRow]:
        rows: list[VideoRow] = []
        for record in self.manager.list_videos(username):
            display, sort_key = _date_info(record)
            path = Path(record.filepath)
            if not path.is_absolute():
                path = self.manager.media_dir / path
            rows.append(
                VideoRow(
                    video_id=record.video_id,
                    filename=record.filename,
                    publication_date=display,
                    sort_key=sort_key,
                    filesize=record.filesize,
                    filepath=str(path),
                    transcript=self._read_transcript_sidecar(path),
                    has_comments=self.comments_sidecar_path(path).is_file(),
                )
            )
        known = [row for row in rows if row.sort_key is not None]
        unknown = [row for row in rows if row.sort_key is None]
        known.sort(key=lambda row: row.filename.lower())
        known.sort(key=lambda row: row.sort_key, reverse=sort_desc)
        unknown.sort(key=lambda row: row.filename.lower())
        return known + unknown

    def get_channel_notes(self, username: str) -> str:
        record = self.manager.get_channel(username)
        return record.notes if record is not None else ""

    def set_channel_notes(self, username: str, notes: str) -> bool:
        """Save notes describing what a channel is about."""
        record = self.manager.set_channel_notes(username, notes)
        if record is None:
            self._emit("status", message=f"@{username} was not found.")
            return False
        self._emit("channels")
        self._emit(
            "status", message=f"Saved notes for @{record.username}."
        )
        return True

    def _channel_directory(self, username: str) -> Path:
        target = (username or "").strip().lower()
        for channel in self.manager.scan_media().channels:
            if channel.username.lower() == target:
                return channel.path
        try:
            return self.synchronizer.downloader.channel_directory(username)
        except ValueError:
            return self.manager.media_dir / username

    # ------------------------------------------------------------------
    # Add / refresh operations
    # ------------------------------------------------------------------
    def add_channel(self, channel_input: str) -> bool:
        text = (channel_input or "").strip()
        if not text:
            self._emit("status", message="Enter a TikTok username or profile URL.")
            return False
        self._spawn(f"add-{text}", lambda: self._add_channel_worker(text))
        return True

    def _add_channel_worker(self, text: str) -> None:
        try:
            username = extract_username(text)
            profile_url = normalize_profile_url(text)
        except ValueError as exc:
            self._emit("error", message=f"Cannot add channel: {exc}")
            self._emit("status", message="Invalid channel input.")
            return
        channel_dir = self.synchronizer.downloader.channel_directory(username)
        try:
            channel_dir.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            self._register_failure("add", text)
            self._emit(
                "error",
                message=f"Cannot create channel directory {channel_dir}: {exc}",
                retryable=True,
            )
            return
        existing = self.manager.db.get_channel_by_username(username)
        if existing is None:
            self.manager.db.create_channel(
                username=username, profile_url=profile_url
            )
            message = f"Added @{username}."
        else:
            if not existing.profile_url:
                self.manager.db.update_channel(
                    existing.id, profile_url=profile_url
                )
            message = f"@{username} is already in the archive."
        self._emit("channels")
        self._emit("status", message=f"{message} Scanning profile...")
        try:
            result = self.synchronizer.refresh_channel(username)
        except Exception as exc:
            self._register_failure("refresh", username)
            self._emit(
                "error",
                message=f"Refresh failed for @{username}: {exc}",
                retryable=True,
            )
            self._emit("channels")
            return
        self._emit("channels")
        if not result.complete:
            self._register_failure("refresh", username)
            self._emit(
                "error",
                message=f"Scan failed for @{username}: {result.error}",
                retryable=True,
            )
            self._emit("status", message=f"Could not scan @{username}.")
        else:
            self._clear_failure("refresh", username)
            self._emit("videos", username=username)
            self._emit(
                "status",
                message=(
                    f"@{username} added: "
                    f"{result.new_video_count or 0} new video(s)."
                ),
            )

    def refresh_channel(self, username: str) -> bool:
        if not username:
            self._emit("status", message="Select a channel first.")
            return False
        self._spawn(
            f"refresh-{username}", lambda: self._refresh_worker(username)
        )
        return True

    def _refresh_worker(self, username: str) -> None:
        self._emit("status", message=f"Refreshing @{username}...")
        try:
            result = self.synchronizer.refresh_channel(username)
        except Exception as exc:
            self._register_failure("refresh", username)
            self._emit(
                "error",
                message=f"Refresh failed for @{username}: {exc}",
                retryable=True,
            )
            self._emit("channels")
            return
        self._emit("channels")
        if not result.complete:
            self._register_failure("refresh", username)
            self._emit(
                "error",
                message=f"Scan failed for @{username}: {result.error}",
                retryable=True,
            )
            self._emit(
                "status", message=f"Scan incomplete or failed for @{username}."
            )
        else:
            self._clear_failure("refresh", username)
            self._emit(
                "status",
                message=(
                    f"@{username} refreshed: "
                    f"{result.new_video_count or 0} new video(s)."
                ),
            )

    def refresh_all(self) -> bool:
        self._spawn("refresh-all", self._refresh_all_worker)
        return True

    def _refresh_all_worker(self) -> None:
        self._emit("status", message="Refreshing all channels...")
        try:
            results = self.synchronizer.refresh_all_channels()
        except Exception as exc:
            self._register_failure("refresh", "")
            self._emit(
                "error",
                message=f"Refresh all failed: {exc}",
                retryable=True,
            )
            self._emit("channels")
            return
        failed = 0
        for result in results:
            if not result.complete:
                failed += 1
                self._register_failure("refresh", result.username)
                self._emit(
                    "error",
                    message=(
                        f"Scan failed for @{result.username}: {result.error}"
                    ),
                    retryable=True,
                )
            else:
                self._clear_failure("refresh", result.username)
        self._emit("channels")
        suffix = f", {failed} failed." if failed else "."
        self._emit(
            "status",
            message=f"Refreshed {len(results)} channel(s){suffix}",
        )

    # ------------------------------------------------------------------
    # Download / update operations
    # ------------------------------------------------------------------
    def download_channel(self, username: str) -> bool:
        if not username:
            self._emit("status", message="Select a channel first.")
            return False
        with self._download_lock:
            if (
                self._download_thread is not None
                and self._download_thread.is_alive()
            ):
                self._emit(
                    "status", message="A download is already in progress."
                )
                return False
            cancel_event = threading.Event()
            self._cancel_event = cancel_event
            self._download_channel = username

            def run() -> None:
                try:
                    self._download_worker(username, cancel_event)
                except Exception as exc:
                    self._register_failure("download", username)
                    self._emit(
                        "error",
                        message=f"Download failed for @{username}: {exc}",
                        retryable=True,
                    )
                finally:
                    with self._download_lock:
                        self._download_thread = None
                        self._cancel_event = None
                        self._download_channel = None
                    with self._threads_lock:
                        try:
                            self._threads.remove(thread)
                        except ValueError:
                            pass
                    self._emit(
                        "download_state",
                        active=False,
                        channel=username,
                        cancelling=False,
                    )

            thread = threading.Thread(
                target=run, name=f"download-{username}", daemon=True
            )
            self._download_thread = thread
            with self._threads_lock:
                self._threads.append(thread)
            thread.start()
        return True

    def _download_worker(
        self, username: str, cancel_event: threading.Event
    ) -> None:
        self._emit(
            "download_state", active=True, channel=username, cancelling=False
        )
        self._emit("status", message=f"Updating @{username}...")

        def progress(event: dict[str, Any]) -> None:
            payload = dict(event)
            if cancel_event.is_set():
                payload["cancelling"] = True
            self._emit("sync_progress", **payload)
            if payload.get("type") == "video_finished" and payload.get(
                "status"
            ) in ("completed", "skipped"):
                # The synchronizer has already indexed the file by now, so
                # refresh the downloaded videos list after every video.
                self._emit(
                    "videos",
                    username=payload.get("channel") or username,
                )

        result = self.synchronizer.sync_channel(
            username,
            cancel_event=cancel_event,
            progress_callback=progress,
        )
        self._emit("channels")
        self._emit("videos", username=result.channel or username)
        if result.cancelled:
            self._emit(
                "status",
                message=f"Download cancelled for @{result.channel or username}.",
            )
            return
        if result.error and not result.download_results:
            self._register_failure("download", username)
            self._emit(
                "error",
                message=(
                    f"Update failed for @{result.channel or username}: "
                    f"{result.error}"
                ),
                retryable=True,
            )
            self._emit(
                "status",
                message=f"Update failed for @{result.channel or username}.",
            )
            return
        completed = sum(
            1 for item in result.download_results if item.status == "completed"
        )
        skipped = sum(
            1 for item in result.download_results if item.status == "skipped"
        )
        failed_results = [
            item
            for item in result.download_results
            if item.status == "failed"
        ]
        if failed_results:
            self._register_failure("download", username)
            for item in failed_results:
                label = item.filename or item.video_id or item.url
                self._emit(
                    "error",
                    message=(
                        f"Download failed for {label}: "
                        f"{item.error or 'Unknown error'}"
                    ),
                    retryable=True,
                )
        else:
            self._clear_failure("download", username)
        self._emit(
            "status",
            message=(
                f"@{result.channel or username} updated: {completed} downloaded, "
                f"{skipped} skipped, {len(failed_results)} failed."
            ),
        )

    def cancel_download(self) -> bool:
        with self._download_lock:
            event = self._cancel_event
            active = (
                self._download_thread is not None
                and self._download_thread.is_alive()
            )
            channel = self._download_channel
        if event is not None and active:
            event.set()
            self._emit(
                "download_state",
                active=True,
                channel=channel,
                cancelling=True,
            )
            self._emit("status", message="Stopping download safely...")
            return True
        self._emit("status", message="No download in progress.")
        return False

    # ------------------------------------------------------------------
    # Download progress events from the core engine
    # ------------------------------------------------------------------
    def _on_download_event(self, event: DownloadEvent) -> None:
        if event.event_type == DownloadEventType.PROGRESS and event.progress:
            progress = event.progress
            self._emit(
                "progress",
                channel=event.channel,
                video_id=event.video_id,
                filename=progress.filename or event.filename,
                downloaded_bytes=progress.downloaded_bytes,
                total_bytes=progress.total_bytes,
                percent=progress.percent,
                speed=progress.speed,
                eta=progress.eta,
            )
        elif event.event_type == DownloadEventType.STARTED:
            self._emit(
                "progress",
                channel=event.channel,
                video_id=event.video_id,
                filename=event.filename,
                downloaded_bytes=0,
                total_bytes=None,
                percent=0.0,
                speed=None,
                eta=None,
            )
        elif event.event_type == DownloadEventType.RETRY:
            self._emit(
                "status", message=event.message or "Retrying download..."
            )

    # ------------------------------------------------------------------
    # Transcription
    # ------------------------------------------------------------------
    def transcribe_video(self, filepath: str) -> bool:
        path = Path(filepath)
        if not path.is_file():
            self._emit("error", message=f"Video file not found: {path}")
            return False
        try:
            key = os.path.normcase(str(path.resolve()))
        except OSError:
            key = os.path.normcase(str(path))
        with self._transcribe_lock:
            if key in self._transcribing_paths:
                self._emit(
                    "status",
                    message=f"Transcription already in progress for {path.name}.",
                )
                return False
            self._transcribing_paths.add(key)
        self._spawn(
            f"transcribe-{path.stem}",
            lambda: self._transcribe_worker(path, key),
        )
        return True

    def _transcribe_worker(self, path: Path, key: str) -> None:
        self._emit("status", message=f"Transcribing {path.name}...")
        target = str(path)
        try:
            result = self.transcriber.transcribe(path)
            text = (result.text or "").strip()
            sidecar = path.with_suffix(".txt")
            try:
                sidecar.write_text(
                    text + ("\n" if text else ""),
                    encoding="utf-8",
                )
            except OSError as exc:
                raise RuntimeError(
                    f"Cannot save transcript file: {exc}"
                ) from exc
        except Exception as exc:
            self._register_failure("transcribe", target)
            self._emit(
                "error",
                message=f"Transcription failed for {path.name}: {exc}",
                retryable=True,
            )
            self._emit(
                "status",
                message=f"Transcription failed for {path.name}.",
            )
            return
        finally:
            with self._transcribe_lock:
                self._transcribing_paths.discard(key)
        self._clear_failure("transcribe", target)
        self._emit("videos", username=None)
        self._emit("status", message=f"Transcribed {path.name}")

    # ------------------------------------------------------------------
    # Comments
    # ------------------------------------------------------------------
    def download_comments(self, filepath: str, video_id: str) -> bool:
        path = Path(filepath)
        if not path.is_file():
            self._emit("error", message=f"Video file not found: {path}")
            return False
        video_id = str(video_id or "").strip()
        if not video_id.isdigit():
            self._emit(
                "error",
                message=(
                    f"Cannot download comments for {path.name}: "
                    "TikTok video ID is missing."
                ),
            )
            return False
        try:
            key = os.path.normcase(str(path.resolve()))
        except OSError:
            key = os.path.normcase(str(path))
        with self._comments_lock:
            if key in self._comments_in_progress:
                self._emit(
                    "status",
                    message=f"Comments download already in progress for {path.name}.",
                )
                return False
            self._comments_in_progress.add(key)
        self._spawn(
            f"comments-{path.stem}",
            lambda: self._download_comments_worker(path, video_id, key),
        )
        return True

    def _download_comments_worker(
        self, path: Path, video_id: str, key: str
    ) -> None:
        self._emit("status", message=f"Downloading comments for {path.name}...")
        target = str(path)
        try:
            comments = self.comments_client.fetch_comments(video_id)
            if not comments:
                self._clear_failure("comments", target)
                self._emit(
                    "status",
                    message=f"No comments found for {path.name}.",
                )
                return
            text = format_comments_text(comments)
            sidecar = self.comments_sidecar_path(path)
            try:
                sidecar.write_text(
                    text + ("\n" if text else ""),
                    encoding="utf-8",
                )
            except OSError as exc:
                raise RuntimeError(
                    f"Cannot save comments file: {exc}"
                ) from exc
        except Exception as exc:
            self._register_failure("comments", target)
            self._emit(
                "error",
                message=f"Comments download failed for {path.name}: {exc}",
                retryable=True,
            )
            self._emit(
                "status",
                message=f"Could not download comments for {path.name}.",
            )
            return
        finally:
            with self._comments_lock:
                self._comments_in_progress.discard(key)
        self._clear_failure("comments", target)
        self._emit("videos", username=None)
        self._emit("status", message=f"Comments saved for {path.name}")

    # ------------------------------------------------------------------
    # Opening files / folders
    # ------------------------------------------------------------------
    @staticmethod
    def _default_open_path(path: str) -> None:
        if os.name == "nt":
            os.startfile(path)  # type: ignore[attr-defined]
        else:
            command = "open" if sys.platform == "darwin" else "xdg-open"
            subprocess.Popen([command, path])

    def open_channel_directory(self, username: str) -> bool:
        directory = self._channel_directory(username)
        if not Path(directory).is_dir():
            self._emit(
                "error", message=f"Channel directory not found: {directory}"
            )
            return False
        try:
            self._path_opener(str(directory))
        except Exception as exc:
            self._emit("error", message=f"Cannot open directory: {exc}")
            return False
        self._emit("status", message=f"Opened {directory}")
        return True

    def open_video_file(self, filepath: str) -> bool:
        path = Path(filepath)
        if not path.is_file():
            self._emit("error", message=f"Video file not found: {path}")
            return False
        try:
            self._path_opener(str(path))
        except Exception as exc:
            self._emit("error", message=f"Cannot open video: {exc}")
            return False
        self._emit("status", message=f"Opened {path.name}")
        return True

    def open_video_folder(self, filepath: str) -> bool:
        path = Path(filepath)
        folder = path.parent
        if not folder.is_dir():
            self._emit("error", message=f"Folder not found: {folder}")
            return False
        try:
            self._path_opener(str(folder))
        except Exception as exc:
            self._emit("error", message=f"Cannot open folder: {exc}")
            return False
        self._emit("status", message=f"Opened {folder}")
        return True

    # ------------------------------------------------------------------
    # Channel removal
    # ------------------------------------------------------------------
    def remove_channel(self, username: str, delete_media: bool = False) -> bool:
        record = self.manager.db.get_channel_by_username(username)
        directory = self._channel_directory(username)
        if record is None and not directory.is_dir():
            self._emit("status", message=f"@{username} was not found.")
            return False
        if record is not None:
            self.manager.db.delete_channel(record.id)
        if delete_media:
            media_root = self.manager.media_dir.resolve()
            try:
                target = directory.resolve()
            except OSError:
                target = media_root
            if (
                target != media_root
                and target.parent == media_root
                and target.is_dir()
            ):
                shutil.rmtree(target)
        self._clear_failure("refresh", username)
        self._clear_failure("download", username)
        self._emit("channels")
        if delete_media:
            self._emit(
                "status",
                message=f"Removed @{username} and deleted its media files.",
            )
        else:
            self._emit(
                "status",
                message=(
                    f"Removed @{username} from the archive. "
                    "Media files were kept."
                ),
            )
        return True

    # ------------------------------------------------------------------
    # Shutdown
    # ------------------------------------------------------------------
    def shutdown(self) -> None:
        self._shutting_down = True
        with self._download_lock:
            if self._cancel_event is not None:
                self._cancel_event.set()
            download_thread = self._download_thread
        if (
            download_thread is not None
            and download_thread is not threading.current_thread()
        ):
            download_thread.join(timeout=10.0)
        with self._threads_lock:
            threads = list(self._threads)
        for thread in threads:
            if (
                thread is not threading.current_thread()
                and thread.is_alive()
            ):
                thread.join(timeout=5.0)
        try:
            self.manager.close()
        except Exception:
            pass
