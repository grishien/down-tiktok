"""Tests for Phase 5: final integration, verification, and usability."""

from __future__ import annotations

import gc
import re
import shutil
import tempfile
import threading
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path

from yt_dlp.utils import DownloadError

from app import create_application
from src.core import (
    DownloadCancelledError,
    YTDLPClient,
    friendly_access_error_message,
)
from src.core.errors import VideoAccessError

SAME_TS = datetime(2026, 12, 15, 18, 32, 41, tzinfo=timezone.utc).timestamp()


class FakeYDL:
    def __init__(self, opts, handler):
        self.opts = opts
        self.handler = handler

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False

    def extract_info(self, url, download=False):
        return self.handler(self.opts, url, download)


def make_factory(handler):
    def factory(opts):
        return FakeYDL(opts, handler)

    return factory


def channel_info(username: str, video_ids, declared_count=None):
    entries = [
        {
            "id": video_id,
            "url": f"https://www.tiktok.com/@{username}/video/{video_id}",
        }
        for video_id in video_ids
    ]
    info = {
        "_type": "playlist",
        "id": username,
        "uploader_id": username,
        "uploader": username.title(),
        "webpage_url": f"https://www.tiktok.com/@{username}",
        "entries": entries,
    }
    if declared_count is not None:
        info["playlist_count"] = declared_count
    return info


def video_info(
    username: str,
    video_id: str,
    title: str,
    timestamp: float = SAME_TS,
    ext: str = "mp4",
):
    upload_date = datetime.fromtimestamp(timestamp, tz=timezone.utc).strftime(
        "%Y%m%d"
    )
    return {
        "id": video_id,
        "title": title,
        "description": title,
        "timestamp": timestamp,
        "upload_date": upload_date,
        "duration": 10.0,
        "webpage_url": f"https://www.tiktok.com/@{username}/video/{video_id}",
        "ext": ext,
    }


class FakeBackend:
    """In-memory yt-dlp backend driven through the real application modules."""

    def __init__(self):
        self.channels: dict[str, object] = {}
        self.video_infos: dict[str, object] = {}
        self.scan_calls: list[tuple[str, dict]] = []
        self.download_calls: list[str] = []
        self.metadata_calls: list[str] = []
        self.scan_threads: list[str] = []
        self.download_threads: list[str] = []
        self.on_download = None

    def add_channel(self, username: str, video_ids, declared_count=None):
        url = f"https://www.tiktok.com/@{username}"
        self.channels[url] = channel_info(username, video_ids, declared_count)
        for video_id in video_ids:
            video_url = f"{url}/video/{video_id}"
            if video_url not in self.video_infos:
                self.video_infos[video_url] = video_info(
                    username, video_id, f"Video {video_id}"
                )
        return url

    def _video_for(self, url: str):
        if url in self.video_infos:
            value = self.video_infos[url]
            if isinstance(value, BaseException):
                raise value
            return value
        raise AssertionError(f"Unexpected video URL: {url}")

    def __call__(self, opts, url, download):
        if download:
            self.download_calls.append(url)
            self.download_threads.append(threading.current_thread().name)
            info = self._video_for(url)
            path = Path(opts["outtmpl"].replace("%%", "%"))
            hooks = list(opts.get("progress_hooks") or [])
            if self.on_download is not None:
                self.on_download(opts, url, path, hooks)
            else:
                for hook in hooks:
                    hook(
                        {
                            "status": "downloading",
                            "downloaded_bytes": 50,
                            "total_bytes": 100,
                            "speed": 1048576.0,
                            "eta": 1,
                        }
                    )
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"video-content-" + str(info["id"]).encode())
            for hook in hooks:
                hook(
                    {
                        "status": "finished",
                        "downloaded_bytes": 100,
                        "total_bytes": 100,
                        "speed": None,
                    }
                )
            return {
                "id": info["id"],
                "requested_downloads": [{"filepath": str(path)}],
            }

        if url in self.channels:
            self.scan_calls.append((url, dict(opts)))
            self.scan_threads.append(threading.current_thread().name)
            value = self.channels[url]
            if callable(value):
                value = value()
            if isinstance(value, BaseException):
                raise value
            return value
        self.metadata_calls.append(url)
        return self._video_for(url)


def wait_until(window, predicate, timeout=7.0, message="condition"):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        window.pump_events()
        window.update_idletasks()
        if predicate():
            return
        time.sleep(0.01)
    window.pump_events()
    window.update_idletasks()
    if not predicate():
        status = ""
        try:
            status = window.status_label.cget("text")
        except Exception:
            pass
        raise AssertionError(
            f"Timed out waiting for {message} (status: {status!r})"
        )


class FriendlyErrorTests(unittest.TestCase):
    def test_friendly_messages_cover_common_tiktok_restrictions(self):
        self.assertIn(
            "private",
            friendly_access_error_message("private", "This video is private").lower(),
        )
        self.assertIn(
            "deleted",
            friendly_access_error_message("deleted", "Video has been deleted").lower(),
        )
        self.assertIn(
            "unavailable",
            friendly_access_error_message("unavailable", "Video unavailable").lower(),
        )
        rate = friendly_access_error_message(
            "inaccessible", "HTTP Error 429: Too Many Requests"
        ).lower()
        self.assertIn("rate-limit", rate)
        self.assertIn("wait", rate)
        login = friendly_access_error_message(
            "inaccessible", "Sign in to confirm you're not a bot"
        ).lower()
        self.assertIn("sign-in", login)
        self.assertIn("cookies", login)
        region = friendly_access_error_message(
            "inaccessible", "This content is not available in your country"
        ).lower()
        self.assertIn("region", region)
        generic = friendly_access_error_message(
            "inaccessible", "This profile is inaccessible"
        )
        self.assertIn("denied access", generic)

    def test_ytdlp_client_raises_friendly_access_errors(self):
        cases = [
            ("This video is private", "private", "cannot be downloaded"),
            ("Video has been deleted", "deleted", "no longer exists"),
            ("This video is unavailable", "unavailable", "unavailable"),
            ("HTTP Error 429: Too Many Requests", "inaccessible", "rate-limiting"),
            ("Sign in to confirm you're not a bot", "inaccessible", "sign-in"),
            (
                "This content is not available in your country",
                "inaccessible",
                "region",
            ),
        ]
        for raw, expected_reason, expected_phrase in cases:
            with self.subTest(raw=raw):

                def handler(opts, url, download, raw=raw):
                    raise DownloadError(raw)

                client = YTDLPClient(ydl_factory=make_factory(handler))
                with self.assertRaises(VideoAccessError) as ctx:
                    client.extract_video_info(
                        "https://www.tiktok.com/@alice/video/111"
                    )
                self.assertEqual(ctx.exception.reason, expected_reason)
                self.assertIn(expected_phrase, str(ctx.exception).lower())
                self.assertNotIn("error:", str(ctx.exception).lower())


class Phase5IntegrationBase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="tt_phase5_"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.backend = FakeBackend()
        self.windows = []

    def start_app(self, backend=None, start_backend=True):
        backend = backend or self.backend
        client = YTDLPClient(ydl_factory=make_factory(backend))
        window = create_application(base_dir=self.tmp, client=client)
        self.windows.append(window)
        window.withdraw()
        if start_backend:
            window.start(poll=False)
            wait_until(
                window,
                lambda: "Archive ready"
                in window.status_label.cget("text"),
                message="startup reconciliation",
            )
        return window

    def add_channel(self, window, channel_text: str, expected_new: int):
        window.channel_input.insert(0, channel_text)
        window.add_channel_button.invoke()
        username = channel_text.strip().lstrip("@").split("/")[-1]
        wait_until(
            window,
            lambda: username in window.channel_rows
            and window.channel_rows[username]["new_label"].cget("text")
            == f"● {expected_new} new",
            message=f"channel {username} added with {expected_new} new",
        )
        return username

    def select(self, window, username: str):
        wait_until(
            window,
            lambda: username in window.channel_rows,
            message=f"channel row {username}",
        )
        window.channel_rows[username]["name_button"].invoke()
        window.update_idletasks()

    def media(self):
        return self.tmp / "media"

    def tearDown(self):
        for window in reversed(self.windows):
            try:
                window._cancel_pending_callbacks()
            except Exception:
                pass
            try:
                window.destroy()
            except Exception:
                pass
            try:
                window.controller.shutdown()
            except Exception:
                pass
        self.windows.clear()
        # Collect Tk objects on the main thread, never on a worker thread.
        gc.collect()


class EndToEndFlowTests(Phase5IntegrationBase):
    def test_add_channel_download_entire_channel_and_filenames(self):
        self.backend.add_channel("alice", ["111", "222", "333"])
        self.backend.video_infos[
            "https://www.tiktok.com/@alice/video/111"
        ] = video_info("alice", "111", "First Video")
        self.backend.video_infos[
            "https://www.tiktok.com/@alice/video/222"
        ] = video_info("alice", "222", "First Video")
        self.backend.video_infos[
            "https://www.tiktok.com/@alice/video/333"
        ] = video_info(
            "alice", "333", "Best: TikTok / Test? Video", ext="webm"
        )

        window = self.start_app()
        username = self.add_channel(window, "@alice", 3)
        self.assertEqual(username, "alice")
        self.assertTrue((self.media() / "alice").is_dir())
        record = window.controller.manager.get_channel("alice")
        self.assertEqual(record.profile_url, "https://www.tiktok.com/@alice")
        self.assertEqual(self.backend.download_calls, [])
        self.assertTrue(self.backend.scan_threads)
        self.assertTrue(
            all(name != "MainThread" for name in self.backend.scan_threads)
        )

        self.select(window, "alice")
        window.download_button.invoke()
        wait_until(
            window,
            lambda: "@alice updated: 3 downloaded"
            in window.status_label.cget("text")
            and window.channel_rows["alice"]["count_label"].cget("text")
            == "3 videos"
            and len(window.video_rows) == 3,
            timeout=10.0,
            message="full channel download",
        )

        expected_files = {
            "2026-12-15-18-32-41-first-video-111.mp4",
            "2026-12-15-18-32-41-first-video-222.mp4",
            "2026-12-15-18-32-41-best-tiktok-test-video-333.webm",
        }
        actual_files = set(
            path.name
            for path in (self.media() / "alice").iterdir()
            if path.is_file()
        )
        self.assertEqual(actual_files, expected_files)
        self.assertEqual(len(actual_files), 3)
        convention = re.compile(r"^\d{4}-\d{2}-\d{2}(-\d{2}-\d{2}-\d{2})?-[a-z0-9-]+-[A-Za-z0-9_-]+\.[A-Za-z0-9]+$")
        for name in actual_files:
            self.assertRegex(name, convention)
            self.assertFalse(any(char in name for char in '<>:"/\\|?*'))

        # Same timestamp and title still produce unique names via the video ID.
        self.assertIn("111", "2026-12-15-18-32-41-first-video-111.mp4")
        self.assertIn("222", "2026-12-15-18-32-41-first-video-222.mp4")
        self.assertEqual(
            len({name.rsplit("-", 1)[-1] for name in actual_files}), 3
        )

        channel_record = window.controller.manager.get_channel("alice")
        for video_id in ("111", "222", "333"):
            video = window.controller.manager.db.get_video(video_id)
            self.assertIsNotNone(video)
            self.assertEqual(video.channel_id, channel_record.id)
            self.assertEqual(video.download_status, "downloaded")
            self.assertIn(video.filename, actual_files)
            self.assertEqual(
                video.filepath, f"alice/{video.filename}"
            )
            self.assertEqual(
                video.filesize,
                (self.media() / "alice" / video.filename).stat().st_size,
            )
            self.assertTrue(
                window.controller.synchronizer.downloader.archive.contains(
                    video_id
                )
            )
        self.assertEqual(
            window.channel_rows["alice"]["new_label"].cget("text"), ""
        )
        total_size = sum(
            (self.media() / "alice" / name).stat().st_size
            for name in expected_files
        )
        self.assertEqual(
            window.channel_rows["alice"]["size_label"].cget("text"),
            f"{total_size} B",
        )
        ui_filenames = {
            row["filename_label"].cget("text") for row in window.video_rows
        }
        self.assertEqual(ui_filenames, expected_files)
        self.assertTrue(
            all(
                name.startswith("download-")
                and name != "MainThread"
                for name in self.backend.download_threads
            )
        )

    def test_incremental_download_and_new_video_indicators(self):
        self.backend.add_channel("alice", ["111", "222"])
        window = self.start_app()
        self.add_channel(window, "@alice", 2)
        self.select(window, "alice")
        window.download_button.invoke()
        wait_until(
            window,
            lambda: "@alice updated: 2 downloaded"
            in window.status_label.cget("text")
            and len(window.video_rows) == 2
            and window.channel_rows["alice"]["new_label"].cget("text") == "",
            timeout=10.0,
            message="initial full download",
        )
        file_111 = self.media() / "alice" / "2026-12-15-18-32-41-video-111-111.mp4"
        original_bytes = file_111.read_bytes()
        self.assertEqual(len(self.backend.download_calls), 2)

        self.backend.add_channel("alice", ["111", "222", "333"])
        window.refresh_button.invoke()
        wait_until(
            window,
            lambda: window.channel_rows["alice"]["new_label"].cget("text")
            == "● 1 new"
            and "refreshed: 1 new video(s)"
            in window.status_label.cget("text"),
            message="new indicator after refresh",
        )
        self.assertEqual(len(self.backend.download_calls), 2)
        self.assertEqual(file_111.read_bytes(), original_bytes)

        window.download_button.invoke()
        wait_until(
            window,
            lambda: "@alice updated: 1 downloaded"
            in window.status_label.cget("text")
            and len(window.video_rows) == 3
            and window.channel_rows["alice"]["new_label"].cget("text") == "",
            timeout=10.0,
            message="incremental download",
        )
        self.assertEqual(len(self.backend.download_calls), 3)
        self.assertEqual(
            [url.rsplit("/", 1)[-1] for url in self.backend.download_calls],
            ["111", "222", "333"],
        )
        self.assertEqual(file_111.read_bytes(), original_bytes)
        self.assertEqual(
            len(list((self.media() / "alice").glob("*.mp4"))), 3
        )
        self.assertIsNotNone(window.controller.manager.db.get_video("333"))

        window.refresh_button.invoke()
        wait_until(
            window,
            lambda: "refreshed: 0 new video(s)"
            in window.status_label.cget("text"),
            message="up to date refresh",
        )
        self.assertEqual(
            window.channel_rows["alice"]["new_label"].cget("text"), ""
        )
        self.assertEqual(len(self.backend.download_calls), 3)


class RecoveryAndReconciliationTests(Phase5IntegrationBase):
    def test_restart_reconciles_filesystem_and_redownloads_missing_file(self):
        self.backend.add_channel("bob", ["111", "222"])
        window = self.start_app()
        self.add_channel(window, "@bob", 2)
        self.select(window, "bob")
        window.download_button.invoke()
        wait_until(
            window,
            lambda: "@bob updated: 2 downloaded"
            in window.status_label.cget("text")
            and len(window.video_rows) == 2,
            timeout=10.0,
            message="bob initial download",
        )
        deleted_file = (
            self.media() / "bob" / "2026-12-15-18-32-41-video-222-222.mp4"
        )
        self.assertTrue(deleted_file.exists())
        window.on_close()
        self.windows.remove(window)
        gc.collect()

        # External filesystem changes while the app is closed.
        deleted_file.unlink()
        manual = self.media() / "manual_author" / "2026-12-10-10-00-00-trip-777.mp4"
        manual.parent.mkdir(parents=True, exist_ok=True)
        manual.write_bytes(b"m" * 321)
        odd = self.media() / "odd_files" / "clip-999.mp4"
        odd.parent.mkdir(parents=True, exist_ok=True)
        odd.write_bytes(b"o" * 55)

        restarted = self.start_app()
        wait_until(
            restarted,
            lambda: {"bob", "manual_author", "odd_files"}
            <= set(restarted.channel_rows),
            message="restarted startup reconciliation",
        )
        self.assertEqual(
            restarted.channel_rows["bob"]["count_label"].cget("text"),
            "1 video",
        )
        self.assertEqual(
            restarted.channel_rows["manual_author"]["count_label"].cget("text"),
            "1 video",
        )
        self.assertEqual(
            restarted.channel_rows["manual_author"]["size_label"].cget("text"),
            "321 B",
        )
        self.assertEqual(
            restarted.channel_rows["odd_files"]["count_label"].cget("text"),
            "1 video",
        )
        manager = restarted.controller.manager
        self.assertIsNone(manager.db.get_video("222"))
        self.assertIsNotNone(manager.db.get_video("111"))
        self.assertIsNotNone(manager.db.get_video("777"))
        self.assertEqual(manager.db.get_video("777").filesize, 321)
        self.assertIsNotNone(manager.db.get_video("clip-999"))

        # A missing archived file is detected and downloaded again on update.
        self.select(restarted, "bob")
        restarted.refresh_button.invoke()
        wait_until(
            restarted,
            lambda: restarted.channel_rows["bob"]["new_label"].cget("text")
            == "● 1 new",
            message="missing file detected as new",
        )
        restarted.download_button.invoke()
        wait_until(
            restarted,
            lambda: "@bob updated: 1 downloaded"
            in restarted.status_label.cget("text")
            and restarted.channel_rows["bob"]["count_label"].cget("text")
            == "2 videos",
            timeout=10.0,
            message="missing file redownloaded",
        )
        self.assertEqual(
            self.backend.download_calls.count(
                "https://www.tiktok.com/@bob/video/111"
            ),
            1,
        )
        self.assertEqual(
            self.backend.download_calls.count(
                "https://www.tiktok.com/@bob/video/222"
            ),
            2,
        )
        self.assertTrue(deleted_file.exists())
        self.assertIsNotNone(manager.db.get_video("222"))
        self.assertEqual(
            restarted.channel_rows["bob"]["new_label"].cget("text"), ""
        )

    def test_restart_after_interrupted_download_resumes_remaining_videos(self):
        self.backend.add_channel("carol", ["111", "222"])
        started = threading.Event()

        def on_download(opts, url, path, hooks):
            if url.endswith("/111"):
                for hook in hooks:
                    hook(
                        {
                            "status": "downloading",
                            "downloaded_bytes": 50,
                            "total_bytes": 100,
                            "speed": 2048.0,
                        }
                    )
                return
            part = path.with_name(path.name + ".part")
            part.parent.mkdir(parents=True, exist_ok=True)
            part.write_bytes(b"partial-data")
            started.set()
            try:
                deadline = time.monotonic() + 5
                while time.monotonic() < deadline:
                    for hook in hooks:
                        hook(
                            {
                                "status": "downloading",
                                "downloaded_bytes": 10,
                                "total_bytes": 100,
                                "speed": 1024.0,
                            }
                        )
                    time.sleep(0.01)
            except DownloadCancelledError:
                raise

        self.backend.on_download = on_download
        window = self.start_app()
        self.add_channel(window, "@carol", 2)
        self.select(window, "carol")
        window.download_button.invoke()
        self.assertTrue(started.wait(3))
        wait_until(
            window,
            lambda: "222" in window.current_filename_label.cget("text")
            and window.stop_button.cget("state") == "normal",
            message="second video downloading",
        )
        window.stop_button.invoke()
        wait_until(
            window,
            lambda: "cancelled for @carol"
            in window.status_label.cget("text")
            and window.stop_button.cget("state") == "disabled",
            timeout=10.0,
            message="safe cancellation",
        )
        self.assertTrue(
            (self.media() / "carol" / "2026-12-15-18-32-41-video-111-111.mp4").exists()
        )
        self.assertFalse(
            (self.media() / "carol" / "2026-12-15-18-32-41-video-222-222.mp4").exists()
        )
        self.assertEqual(
            list((self.media() / "carol").glob("*-222.mp4.part")),
            [self.media() / "carol" / "2026-12-15-18-32-41-video-222-222.mp4.part"],
        )
        manager = window.controller.manager
        self.assertIsNotNone(manager.db.get_video("111"))
        self.assertIsNone(manager.db.get_video("222"))
        archive = window.controller.synchronizer.downloader.archive
        self.assertTrue(archive.contains("111"))
        self.assertFalse(archive.contains("222"))
        self.assertEqual(
            window.channel_rows["carol"]["new_label"].cget("text"),
            "● 1 new",
        )
        window.on_close()
        self.windows.remove(window)
        gc.collect()

        # Restart after interruption: completed video remains, partial ignored.
        self.backend.on_download = None
        restarted = self.start_app()
        wait_until(
            restarted,
            lambda: "carol" in restarted.channel_rows,
            message="carol reloaded after restart",
        )
        self.assertEqual(
            restarted.channel_rows["carol"]["count_label"].cget("text"),
            "1 video",
        )
        self.assertEqual(
            restarted.channel_rows["carol"]["new_label"].cget("text"),
            "● 1 new",
        )
        scan = restarted.controller.manager.scan_media()
        self.assertEqual(
            sorted(video.video_id for video in scan.videos), ["111"]
        )

        self.select(restarted, "carol")
        restarted.download_button.invoke()
        wait_until(
            restarted,
            lambda: "@carol updated: 1 downloaded"
            in restarted.status_label.cget("text")
            and restarted.channel_rows["carol"]["count_label"].cget("text")
            == "2 videos"
            and restarted.channel_rows["carol"]["new_label"].cget("text") == "",
            timeout=10.0,
            message="resumed remaining download",
        )
        self.assertEqual(
            self.backend.download_calls.count(
                "https://www.tiktok.com/@carol/video/111"
            ),
            1,
        )
        self.assertEqual(
            self.backend.download_calls.count(
                "https://www.tiktok.com/@carol/video/222"
            ),
            2,
        )
        self.assertTrue(
            (self.media() / "carol" / "2026-12-15-18-32-41-video-222-222.mp4").exists()
        )
        self.assertIsNotNone(
            restarted.controller.manager.db.get_video("222")
        )
        self.assertEqual(
            sorted(
                video.video_id
                for video in restarted.controller.manager.scan_media().videos
            ),
            ["111", "222"],
        )


class ResponsivenessAndErrorDisplayTests(Phase5IntegrationBase):
    def test_ui_stays_responsive_while_scan_and_download_block(self):
        existing = (
            self.media() / "alice" / "2026-12-15-18-32-41-first-111.mp4"
        )
        existing.parent.mkdir(parents=True, exist_ok=True)
        existing.write_bytes(b"x" * 100)
        self.backend.add_channel("alice", ["111", "222"])

        scan_started = threading.Event()
        scan_release = threading.Event()

        def blocked_scan():
            scan_started.set()
            scan_release.wait(5)
            return channel_info("alice", ["111", "222"])

        self.backend.channels[
            "https://www.tiktok.com/@alice"
        ] = blocked_scan
        window = self.start_app()
        self.select(window, "alice")
        window.refresh_button.invoke()
        self.assertTrue(scan_started.wait(3))
        self.assertFalse(scan_release.is_set())
        self.assertNotEqual(self.backend.scan_threads[-1], "MainThread")
        marker = threading.Event()
        started_at = time.monotonic()
        window.after(10, marker.set)
        while not marker.is_set() and time.monotonic() - started_at < 2.0:
            window.update()
            time.sleep(0.01)
        self.assertTrue(marker.is_set())
        self.assertLess(time.monotonic() - started_at, 1.0)
        window.pump_events()
        self.assertIn(
            "Refreshing @alice", window.status_label.cget("text")
        )
        scan_release.set()
        wait_until(
            window,
            lambda: window.channel_rows["alice"]["new_label"].cget("text")
            == "● 1 new"
            and "refreshed: 1 new video(s)"
            in window.status_label.cget("text"),
            message="blocked scan finished",
        )

        download_started = threading.Event()
        download_release = threading.Event()

        def blocked_download(opts, url, path, hooks):
            for hook in hooks:
                hook(
                    {
                        "status": "downloading",
                        "downloaded_bytes": 40,
                        "total_bytes": 100,
                        "speed": 1048576.0,
                    }
                )
            download_started.set()
            download_release.wait(5)

        self.backend.on_download = blocked_download
        window.download_button.invoke()
        self.assertTrue(download_started.wait(3))
        wait_until(
            window,
            lambda: "222" in window.current_filename_label.cget("text")
            and window.stop_button.cget("state") == "normal",
            message="download progress displayed while blocked",
        )
        self.assertFalse(download_release.is_set())
        self.assertNotEqual(
            self.backend.download_threads[-1], "MainThread"
        )
        self.assertTrue(
            self.backend.download_threads[-1].startswith("download-")
        )
        marker = threading.Event()
        started_at = time.monotonic()
        window.after(10, marker.set)
        while not marker.is_set() and time.monotonic() - started_at < 2.0:
            window.update()
            window.pump_events()
            time.sleep(0.01)
        self.assertTrue(marker.is_set())
        self.assertLess(time.monotonic() - started_at, 1.0)
        self.assertFalse(download_release.is_set())
        download_release.set()
        wait_until(
            window,
            lambda: "@alice updated: 1 downloaded"
            in window.status_label.cget("text")
            and len(window.video_rows) == 2,
            timeout=10.0,
            message="blocked download finished",
        )

    def test_access_restriction_errors_are_user_friendly_in_ui(self):
        existing = (
            self.media() / "alice" / "2026-12-15-18-32-41-first-111.mp4"
        )
        existing.parent.mkdir(parents=True, exist_ok=True)
        existing.write_bytes(b"x" * 100)
        self.backend.add_channel("alice", ["111"])
        self.backend.channels["https://www.tiktok.com/@alice"] = DownloadError(
            "This profile is inaccessible"
        )
        window = self.start_app()
        self.select(window, "alice")
        window.refresh_button.invoke()
        wait_until(
            window,
            lambda: "Scan failed for @alice"
            in window.error_textbox.get("1.0", "end-1c")
            and "TikTok denied access"
            in window.error_textbox.get("1.0", "end-1c"),
            message="friendly profile scan error",
        )
        error_text = window.error_textbox.get("1.0", "end-1c")
        self.assertNotIn("This profile is inaccessible", error_text)

        self.backend.add_channel("alice", ["111", "222"])
        self.backend.video_infos[
            "https://www.tiktok.com/@alice/video/222"
        ] = DownloadError("This video is private")
        window.download_button.invoke()
        wait_until(
            window,
            lambda: "This TikTok video is private and cannot be downloaded."
            in window.error_textbox.get("1.0", "end-1c")
            and "Download failed for"
            in window.error_textbox.get("1.0", "end-1c"),
            timeout=10.0,
            message="friendly download error",
        )
        self.assertEqual(window.retry_button.cget("state"), "normal")
        self.assertEqual(
            window.channel_rows["alice"]["new_label"].cget("text"),
            "● 1 new",
        )


class PackagingTests(unittest.TestCase):
    def test_run_bat_and_readme_document_installation_and_usage(self):
        root = Path(__file__).resolve().parent.parent
        launcher = (root / "run.bat").read_text(encoding="utf-8")
        self.assertIn("app.py", launcher)
        self.assertIn(".venv\\Scripts\\python.exe", launcher)
        self.assertIn("requirements.txt", launcher)
        self.assertIn("where python", launcher)

        readme = (root / "README.md").read_text(encoding="utf-8").lower()
        for phrase in (
            "## installation",
            "## usage",
            "## running the application",
            "run.bat",
            "python -m venv .venv",
            "pip install -r requirements.txt",
            "python -m unittest discover -s tests -v",
        ):
            self.assertIn(phrase, readme)


if __name__ == "__main__":
    unittest.main()
