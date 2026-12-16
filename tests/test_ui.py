"""Tests for Phase 4: the CustomTkinter desktop UI."""

from __future__ import annotations

import json
import shutil
import tempfile
import threading
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path

from yt_dlp.utils import DownloadError

from src.core import (
    ArchiveSynchronizer,
    DownloadCancelledError,
    YTDLPClient,
)
from src.database import ArchiveManager
from src.ui import MainWindow, UIController, WindowSettings

T1 = "2026-12-16T10:00:00+00:00"
T2 = "2026-12-16T11:00:00+00:00"
UPLOAD_TS = datetime(2026, 12, 15, 18, 32, 41, tzinfo=timezone.utc).timestamp()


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


def video_info(username: str, video_id: str, title: str):
    return {
        "id": video_id,
        "title": title,
        "description": title,
        "timestamp": UPLOAD_TS,
        "upload_date": "20261215",
        "duration": 10.0,
        "webpage_url": f"https://www.tiktok.com/@{username}/video/{video_id}",
        "ext": "mp4",
    }


class UIFakeHandler:
    """In-memory backend hookable for gating and cancellation tests."""

    def __init__(self):
        self.channels: dict[str, object] = {}
        self.video_infos: dict[str, object] = {}
        self.download_calls: list[str] = []
        self.scan_calls: list[tuple[str, dict]] = []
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

    def set_channel_error(self, username: str, error: BaseException):
        self.channels[f"https://www.tiktok.com/@{username}"] = error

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
            path.write_bytes(b"video-content")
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
            self.scan_threads.append(threading.current_thread().name)
            self.scan_calls.append((url, dict(opts)))
            value = self.channels[url]
            if callable(value):
                value = value()
            if isinstance(value, BaseException):
                raise value
            return value
        return self._video_for(url)


def wait_until(window: MainWindow, predicate, timeout=5.0, message="condition"):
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
        raise AssertionError(f"Timed out waiting for {message}")


class UITestBase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="tt_phase4_"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.media = self.tmp / "media"
        self.media.mkdir()
        self.db_path = self.tmp / "data" / "archive.db"
        self.manager = ArchiveManager(self.db_path, self.media)
        self.handler = UIFakeHandler()
        self.factory = make_factory(self.handler)
        self.client = YTDLPClient(ydl_factory=self.factory)
        self.now = [T1]
        self.synchronizer = ArchiveSynchronizer(
            self.manager,
            client=self.client,
            now_func=lambda: self.now[0],
        )
        self.opened_paths: list[str] = []
        self.controller = UIController(
            self.manager,
            self.synchronizer,
            path_opener=lambda path: self.opened_paths.append(path),
        )
        self.settings_path = self.tmp / "data" / "ui_settings.json"
        self.settings = WindowSettings(self.settings_path)
        self.window = MainWindow(
            self.controller, self.settings, poll_interval_ms=10
        )
        self.apply_geometry(self.window, self.settings.geometry)
        self.addCleanup(self._cleanup)

    def _cleanup(self):
        try:
            self.window._cancel_pending_callbacks()
            self.window.destroy()
        except Exception:
            pass
        try:
            self.controller.shutdown()
        except Exception:
            pass
        try:
            self.manager.close()
        except Exception:
            pass

    def apply_geometry(self, window: MainWindow, geometry: str):
        """Flush a geometry change on a visible window, then hide it again."""
        window.deiconify()
        window.geometry(geometry)
        window.update()
        window.withdraw()

    def write_video(self, channel: str, filename: str, size: int = 100) -> Path:
        path = self.media / channel / filename
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"x" * size)
        return path

    def start_ready(self):
        self.window.start(poll=False)
        wait_until(
            self.window,
            lambda: "Archive ready" in self.window.status_label.cget("text"),
            message="startup scan",
        )

    def select(self, username: str):
        wait_until(
            self.window,
            lambda: username in self.window.channel_rows,
            message=f"channel row {username}",
        )
        self.window.channel_rows[username]["name_button"].invoke()
        self.window.update_idletasks()


class WindowSettingsTests(unittest.TestCase):
    def test_settings_save_and_load_roundtrip(self):
        tmp = Path(tempfile.mkdtemp(prefix="tt_phase4_settings_"))
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        path = tmp / "ui_settings.json"
        settings = WindowSettings(path)
        self.assertEqual(settings.geometry, "1100x720")
        self.assertTrue(settings.sort_desc)
        settings.geometry = "1234x789"
        settings.sort_desc = False
        settings.save()
        self.assertTrue(path.exists())
        loaded = WindowSettings(path)
        self.assertEqual(loaded.geometry, "1234x789")
        self.assertFalse(loaded.sort_desc)

    def test_corrupt_settings_fall_back_to_defaults(self):
        tmp = Path(tempfile.mkdtemp(prefix="tt_phase4_settings_"))
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        path = tmp / "ui_settings.json"
        path.write_text("{not valid json", encoding="utf-8")
        settings = WindowSettings(path)
        self.assertEqual(settings.geometry, "1100x720")
        self.assertTrue(settings.sort_desc)


class StartupAndChannelDisplayTests(UITestBase):
    def test_main_window_loads_archive_and_scans_media_on_startup(self):
        self.write_video(
            "manual_author", "2026-12-15-18-32-41-topic-111.mp4", size=100
        )
        self.write_video(
            "second_author", "2026-12-15-18-32-41-first-222.mp4", size=512
        )
        self.write_video(
            "second_author", "2026-12-14-10-00-00-second-333.mp4", size=512
        )
        self.assertEqual(self.window.title(), "TikTok Archive")
        self.start_ready()
        wait_until(
            self.window,
            lambda: "second_author" in self.window.channel_rows,
            message="channels displayed",
        )
        self.assertIn("manual_author", self.window.channel_rows)
        manual = self.window.channel_rows["manual_author"]
        self.assertEqual(manual["name_button"].cget("text"), "@manual_author")
        self.assertEqual(manual["count_label"].cget("text"), "1 video")
        self.assertEqual(manual["size_label"].cget("text"), "100 B")
        self.assertEqual(manual["new_label"].cget("text"), "")
        second = self.window.channel_rows["second_author"]
        self.assertEqual(second["count_label"].cget("text"), "2 videos")
        self.assertEqual(second["size_label"].cget("text"), "1.0 KB")
        self.assertEqual(second["new_label"].cget("text"), "")
        self.assertEqual(self.handler.download_calls, [])

    def test_window_settings_persist_geometry_and_sort_on_close(self):
        self.start_ready()
        self.apply_geometry(self.window, "1000x700")
        self.window.toggle_sort()
        self.window.on_close()
        data = json.loads(self.settings_path.read_text(encoding="utf-8"))
        self.assertTrue(data["geometry"].startswith("1000x700"))
        self.assertFalse(data["sort_desc"])

    def test_startup_applies_saved_window_settings(self):
        custom_path = self.tmp / "data" / "custom_settings.json"
        settings = WindowSettings(custom_path)
        settings.geometry = "980x660"
        settings.sort_desc = False
        settings.save()
        manager = ArchiveManager(self.tmp / "data2" / "archive.db", self.media)
        client = YTDLPClient(ydl_factory=make_factory(UIFakeHandler()))
        sync = ArchiveSynchronizer(manager, client=client)
        controller = UIController(manager, sync)
        window = MainWindow(controller, settings, poll_interval_ms=10)
        self.addCleanup(window._cancel_pending_callbacks)
        self.addCleanup(window.destroy)
        self.addCleanup(controller.shutdown)
        window.deiconify()
        window.update()
        window.withdraw()
        self.assertTrue(window.geometry().startswith("980x660"))
        self.assertEqual(
            window.sort_button.cget("text"), "Sort: Oldest first"
        )
        self.assertIsNone(window._poll_job)


class AddChannelTests(UITestBase):
    def test_add_channel_creates_directory_and_refreshes_in_background(self):
        self.handler.add_channel("newauthor", ["111", "222"])
        self.start_ready()
        self.window.channel_input.insert(0, "@newauthor")
        self.window.add_channel_button.invoke()
        wait_until(
            self.window,
            lambda: "newauthor" in self.window.channel_rows
            and self.window.channel_rows["newauthor"]["new_label"].cget("text")
            == "● 2 new",
            message="channel added and scanned",
        )
        self.assertEqual(self.window.channel_input.get(), "")
        self.assertTrue((self.media / "newauthor").is_dir())
        record = self.manager.db.get_channel_by_username("newauthor")
        self.assertIsNotNone(record)
        self.assertEqual(
            record.profile_url, "https://www.tiktok.com/@newauthor"
        )
        row = self.window.channel_rows["newauthor"]
        self.assertEqual(row["count_label"].cget("text"), "0 videos")
        self.assertEqual(row["size_label"].cget("text"), "0 B")
        self.assertEqual(self.handler.download_calls, [])
        self.assertTrue(self.handler.scan_threads)
        self.assertNotIn("MainThread", self.handler.scan_threads)
        self.assertTrue(
            any(name.startswith("add-") for name in self.handler.scan_threads)
        )

    def test_blocking_scan_does_not_block_ui_thread(self):
        gate_release = threading.Event()
        gate_started = threading.Event()

        def blocked_channel():
            gate_started.set()
            gate_release.wait(5)
            return channel_info("gated", ["777"])

        self.handler.channels["https://www.tiktok.com/@gated"] = blocked_channel
        self.start_ready()
        self.window.channel_input.insert(0, "@gated")
        self.window.add_channel_button.invoke()
        self.assertTrue(gate_started.wait(2))
        wait_until(
            self.window,
            lambda: "gated" in self.window.channel_rows
            and "Scanning profile"
            in self.window.status_label.cget("text"),
            message="UI updated while scan is blocked",
        )
        self.assertEqual(self.window.channel_input.get(), "")
        gate_release.set()
        wait_until(
            self.window,
            lambda: self.window.channel_rows["gated"]["new_label"].cget("text")
            == "● 1 new",
            message="scan finished after release",
        )

    def test_invalid_channel_input_shows_error(self):
        self.start_ready()
        self.window.channel_input.insert(0, "invalid name!")
        self.window.add_channel_button.invoke()
        wait_until(
            self.window,
            lambda: "Cannot add channel"
            in self.window.error_textbox.get("1.0", "end-1c"),
            message="invalid input error",
        )
        self.assertEqual(self.window.channel_rows, {})


class RefreshTests(UITestBase):
    def test_refresh_channel_and_refresh_all_display_new_indicators(self):
        self.write_video(
            "alice", "2026-12-15-18-32-41-first-111.mp4", size=10
        )
        self.write_video(
            "bob", "2026-12-15-18-32-41-first-222.mp4", size=10
        )
        self.handler.add_channel("alice", ["111", "333"])
        self.handler.add_channel("bob", ["222", "444", "555"])
        self.start_ready()
        self.select("alice")
        self.window.refresh_button.invoke()
        wait_until(
            self.window,
            lambda: self.window.channel_rows["alice"]["new_label"].cget("text")
            == "● 1 new",
            message="alice new indicator",
        )
        self.assertEqual(
            self.window.channel_rows["bob"]["new_label"].cget("text"), ""
        )
        self.assertEqual(self.handler.download_calls, [])
        self.assertTrue(self.handler.scan_calls)
        for _url, opts in self.handler.scan_calls:
            self.assertTrue(opts.get("skip_download"))
            self.assertTrue(opts.get("extract_flat"))

        self.window.refresh_all_button.invoke()
        wait_until(
            self.window,
            lambda: self.window.channel_rows["bob"]["new_label"].cget("text")
            == "● 2 new"
            and "Refreshed 2 channel(s)"
            in self.window.status_label.cget("text"),
            message="refresh all indicators",
        )
        self.assertEqual(
            self.window.channel_rows["alice"]["new_label"].cget("text"),
            "● 1 new",
        )
        self.assertEqual(self.handler.download_calls, [])

    def test_failed_refresh_shows_error_and_retry_action_recovers(self):
        self.write_video(
            "alice", "2026-12-15-18-32-41-first-111.mp4", size=10
        )
        self.handler.add_channel("alice", ["111", "333"])
        self.start_ready()
        self.select("alice")
        self.window.refresh_button.invoke()
        wait_until(
            self.window,
            lambda: self.window.channel_rows["alice"]["new_label"].cget("text")
            == "● 1 new",
            message="initial indicator",
        )
        self.handler.set_channel_error(
            "alice", DownloadError("TikTok temporarily unavailable")
        )
        self.now[0] = T2
        self.window.refresh_button.invoke()
        wait_until(
            self.window,
            lambda: "Scan failed for @alice"
            in self.window.error_textbox.get("1.0", "end-1c"),
            message="refresh error displayed",
        )
        self.assertEqual(
            self.window.retry_button.cget("state"), "normal"
        )
        # Failed scan must not clear the previous new-video indicator.
        self.assertEqual(
            self.window.channel_rows["alice"]["new_label"].cget("text"),
            "● 1 new",
        )
        self.assertTrue(self.controller.has_failed_operations())

        self.handler.add_channel("alice", ["111", "333", "666"])
        self.window.retry_button.invoke()
        wait_until(
            self.window,
            lambda: self.window.channel_rows["alice"]["new_label"].cget("text")
            == "● 2 new",
            message="retry succeeded",
        )
        self.assertEqual(
            self.window.retry_button.cget("state"), "disabled"
        )
        self.assertFalse(self.controller.has_failed_operations())


class ChannelNotesTests(UITestBase):
    def test_notes_column_and_edit_dialog_persist_notes(self):
        self.write_video(
            "alice", "2026-12-15-topic-111.mp4", size=100
        )
        self.start_ready()
        self.select("alice")
        self.assertEqual(
            self.window.channel_rows["alice"]["notes_label"].cget("text"), ""
        )

        self.window.edit_notes_button.invoke()
        self.assertIsNotNone(self.window._notes_dialog)
        self.window._notes_textbox.insert("1.0", "Cooking and recipes")
        self.window._notes_save_button.invoke()
        self.assertIsNone(self.window._notes_dialog)
        wait_until(
            self.window,
            lambda: self.window.channel_rows["alice"]["notes_label"].cget("text")
            == "Cooking and recipes",
            message="notes displayed in channel column",
        )
        self.assertEqual(
            self.manager.db.get_channel_by_username("alice").notes,
            "Cooking and recipes",
        )
        self.assertEqual(
            self.controller.get_channels()[0].notes, "Cooking and recipes"
        )

        # Cancelling an edit keeps the saved note unchanged.
        self.window.edit_notes_button.invoke()
        self.assertEqual(
            self.window._notes_textbox.get("1.0", "end-1c"),
            "Cooking and recipes",
        )
        self.window._notes_textbox.delete("1.0", "end")
        self.window._notes_textbox.insert("1.0", "Should not be saved")
        self.window._notes_cancel_button.invoke()
        self.assertEqual(
            self.manager.db.get_channel_by_username("alice").notes,
            "Cooking and recipes",
        )


class ChannelContentsTests(UITestBase):
    def test_videos_columns_sorting_and_open_actions(self):
        first = self.write_video(
            "alice", "2026-12-15-18-32-41-first-topic-111.mp4", size=100
        )
        second = self.write_video(
            "alice", "2026-12-10-18-32-41-second-topic-222.mp4", size=200
        )
        self.write_video("alice", "no-date-333.mp4", size=50)
        self.write_video(
            "bob", "2026-12-15-18-32-41-other-444.mp4", size=10
        )
        self.start_ready()
        self.select("alice")
        self.assertEqual(
            self.window.video_count_label.cget("text"),
            "Downloaded videos: 3",
        )
        names = [
            row["filename_label"].cget("text") for row in self.window.video_rows
        ]
        self.assertEqual(
            names,
            [
                "2026-12-15-18-32-41-first-topic-111.mp4",
                "2026-12-10-18-32-41-second-topic-222.mp4",
                "no-date-333.mp4",
            ],
        )
        dates = [
            row["date_label"].cget("text") for row in self.window.video_rows
        ]
        self.assertEqual(dates, ["2026-12-15", "2026-12-10", "Unknown"])
        sizes = [
            row["size_label"].cget("text") for row in self.window.video_rows
        ]
        self.assertEqual(sizes, ["100 B", "200 B", "50 B"])

        self.window.sort_button.invoke()
        self.assertEqual(
            self.window.sort_button.cget("text"), "Sort: Oldest first"
        )
        names = [
            row["filename_label"].cget("text") for row in self.window.video_rows
        ]
        self.assertEqual(
            names,
            [
                "2026-12-10-18-32-41-second-topic-222.mp4",
                "2026-12-15-18-32-41-first-topic-111.mp4",
                "no-date-333.mp4",
            ],
        )
        self.assertEqual(
            self.controller.get_videos("alice", sort_desc=False)[0].sort_key,
            self.controller.get_videos("alice", sort_desc=False)[0].sort_key,
        )
        second_row = self.window.video_rows[0]
        second_row["open_button"].invoke()
        self.assertEqual(self.opened_paths[-1], str(second.resolve()))
        second_row["folder_button"].invoke()
        self.assertEqual(self.opened_paths[-1], str((self.media / "alice").resolve()))

        self.select("bob")
        self.assertEqual(
            self.window.video_count_label.cget("text"),
            "Downloaded videos: 1",
        )
        self.assertEqual(len(self.window.video_rows), 1)

        self.select("alice")
        self.window.open_folder_button.invoke()
        self.assertEqual(self.opened_paths[-1], str((self.media / "alice").resolve()))
        self.assertTrue(first.exists())


class DownloadProgressTests(UITestBase):
    def test_download_progress_indicators_and_completion(self):
        self.write_video(
            "alice", "2026-12-15-18-32-41-first-111.mp4", size=100
        )
        self.handler.add_channel("alice", ["111", "222", "333"])
        gate_started = threading.Event()
        gate_release = threading.Event()
        gate_state = {"used": False}

        def on_download(opts, url, path, hooks):
            if url.endswith("/222") and not gate_state["used"]:
                gate_state["used"] = True
                for hook in hooks:
                    hook(
                        {
                            "status": "downloading",
                            "downloaded_bytes": 524288,
                            "total_bytes": 1048576,
                            "speed": 1572864.0,
                            "eta": 2,
                        }
                    )
                gate_started.set()
                gate_release.wait(5)
            else:
                for hook in hooks:
                    hook(
                        {
                            "status": "downloading",
                            "downloaded_bytes": 50,
                            "total_bytes": 100,
                            "speed": 1048576.0,
                        }
                    )

        self.handler.on_download = on_download
        self.start_ready()
        self.select("alice")
        self.window.download_button.invoke()
        self.assertTrue(gate_started.wait(3))
        wait_until(
            self.window,
            lambda: "1.5 MB/s" in self.window.speed_label.cget("text")
            and "@alice"
            in self.window.current_channel_label.cget("text")
            and "222" in self.window.current_video_label.cget("text")
            and "222" in self.window.current_filename_label.cget("text")
            and "Videos: 0 / 2" in self.window.counts_label.cget("text"),
            message="in-progress progress display",
        )
        self.assertAlmostEqual(self.window.video_progress.get(), 0.5, places=2)
        self.assertEqual(self.window.stop_button.cget("state"), "normal")
        self.assertEqual(self.window.overall_progress.get(), 0.0)
        self.assertTrue(
            all(
                name.startswith("download-")
                for name in self.handler.download_threads
            )
        )
        gate_release.set()
        wait_until(
            self.window,
            lambda: "@alice updated: 2 downloaded"
            in self.window.status_label.cget("text")
            and len(self.window.video_rows) == 3
            and self.window.channel_rows["alice"]["count_label"].cget("text")
            == "3 videos",
            message="download completion",
        )
        self.assertEqual(self.window.stop_button.cget("state"), "disabled")
        self.assertEqual(self.window.counts_label.cget("text"), "Videos: 2 / 2")
        self.assertAlmostEqual(self.window.overall_progress.get(), 1.0, places=2)
        self.assertEqual(
            self.window.current_filename_label.cget("text"), "File: —"
        )
        self.assertEqual(
            self.window.channel_rows["alice"]["new_label"].cget("text"), ""
        )
        called = [url.rsplit("/", 1)[-1] for url in self.handler.download_calls]
        self.assertEqual(called, ["222", "333"])
        files = sorted(
            path.name for path in (self.media / "alice").glob("*.mp4")
        )
        self.assertEqual(len(files), 3)

    def test_video_list_refreshes_after_each_downloaded_video(self):
        self.write_video(
            "alice", "2026-12-15-18-32-41-first-111.mp4", size=100
        )
        self.handler.add_channel("alice", ["111", "222", "333"])
        gate_started = threading.Event()
        gate_release = threading.Event()

        def on_download(opts, url, path, hooks):
            if url.endswith("/333"):
                gate_started.set()
                gate_release.wait(5)

        self.handler.on_download = on_download
        self.start_ready()
        self.select("alice")
        self.assertEqual(len(self.window.video_rows), 1)
        self.window.download_button.invoke()
        self.assertTrue(gate_started.wait(3))
        # The second downloaded video must appear while the third is still
        # downloading.
        wait_until(
            self.window,
            lambda: len(self.window.video_rows) == 2
            and any(
                "222" in row["filename_label"].cget("text")
                for row in self.window.video_rows
            )
            and self.window.video_count_label.cget("text")
            == "Downloaded videos: 2",
            message="video list refreshed after each download",
        )
        self.assertIn(
            "333", self.window.current_video_label.cget("text")
        )
        gate_release.set()
        wait_until(
            self.window,
            lambda: "@alice updated: 2 downloaded"
            in self.window.status_label.cget("text")
            and len(self.window.video_rows) == 3,
            message="all downloads finished",
        )

    def test_stop_cancels_current_download_safely(self):
        self.write_video(
            "alice", "2026-12-15-18-32-41-first-111.mp4", size=100
        )
        self.handler.add_channel("alice", ["111", "222"])
        slow_started = threading.Event()
        cancel_seen = threading.Event()

        def on_download(opts, url, path, hooks):
            slow_started.set()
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
                cancel_seen.set()
                raise

        self.handler.on_download = on_download
        self.start_ready()
        self.select("alice")
        self.window.download_button.invoke()
        self.assertTrue(slow_started.wait(3))
        wait_until(
            self.window,
            lambda: "222" in self.window.current_filename_label.cget("text")
            and self.window.stop_button.cget("state") == "normal",
            message="download started",
        )
        self.window.stop_button.invoke()
        self.assertTrue(cancel_seen.wait(3))
        wait_until(
            self.window,
            lambda: "cancelled for @alice"
            in self.window.status_label.cget("text"),
            message="cancellation status",
        )
        self.assertEqual(
            self.window.stop_button.cget("state"), "disabled"
        )
        self.assertEqual(
            [url.rsplit("/", 1)[-1] for url in self.handler.download_calls],
            ["222"],
        )
        self.assertEqual(list((self.media / "alice").glob("*-222.*")), [])
        self.assertEqual(
            self.manager.db.get_video("222"), None
        )
        self.assertFalse(self.synchronizer.downloader.archive.contains("222"))
        self.assertEqual(
            self.window.channel_rows["alice"]["new_label"].cget("text"),
            "● 1 new",
        )

    def test_failed_download_error_and_retry_action(self):
        self.write_video(
            "alice", "2026-12-15-18-32-41-first-111.mp4", size=100
        )
        self.handler.add_channel("alice", ["222"])
        video_url = "https://www.tiktok.com/@alice/video/222"
        self.handler.video_infos[video_url] = DownloadError(
            "temporary network failure"
        )
        self.start_ready()
        self.select("alice")
        self.window.download_button.invoke()
        wait_until(
            self.window,
            lambda: "Download failed for"
            in self.window.error_textbox.get("1.0", "end-1c")
            and self.window.retry_button.cget("state") == "normal",
            message="download failure shown",
        )
        self.handler.video_infos[video_url] = video_info(
            "alice", "222", "Video 222"
        )
        self.window.retry_button.invoke()
        wait_until(
            self.window,
            lambda: "@alice updated: 1 downloaded"
            in self.window.status_label.cget("text")
            and len(self.window.video_rows) == 2,
            message="retry download succeeded",
        )
        self.assertEqual(
            self.window.retry_button.cget("state"), "disabled"
        )
        self.assertIsNotNone(self.manager.db.get_video("222"))

    def test_download_while_active_is_rejected(self):
        self.write_video(
            "alice", "2026-12-15-18-32-41-first-111.mp4", size=100
        )
        self.handler.add_channel("alice", ["222"])
        started = threading.Event()
        release = threading.Event()

        def on_download(opts, url, path, hooks):
            for hook in hooks:
                hook(
                    {
                        "status": "downloading",
                        "downloaded_bytes": 1,
                        "total_bytes": 10,
                        "speed": 10.0,
                    }
                )
            started.set()
            release.wait(5)

        self.handler.on_download = on_download
        self.start_ready()
        self.select("alice")
        self.window.download_button.invoke()
        self.assertTrue(started.wait(3))
        self.assertFalse(self.controller.download_channel("alice"))
        release.set()
        wait_until(
            self.window,
            lambda: "@alice updated: 1 downloaded"
            in self.window.status_label.cget("text"),
            message="first download finished",
        )


class ChannelRemovalTests(UITestBase):
    def test_removal_requires_explicit_confirmation_and_never_deletes_implicitly(
        self,
    ):
        alice_file = self.write_video(
            "alice", "2026-12-15-18-32-41-first-111.mp4", size=100
        )
        self.write_video(
            "bob", "2026-12-15-18-32-41-first-222.mp4", size=100
        )
        self.start_ready()
        self.select("alice")
        self.window.remove_button.invoke()
        self.assertIsNotNone(self.window._remove_dialog)
        # Opening the dialog must not remove anything yet.
        self.assertTrue(alice_file.exists())
        self.assertIsNotNone(self.manager.db.get_channel_by_username("alice"))
        self.window._remove_cancel_button.invoke()
        self.assertIsNone(self.window._remove_dialog)
        self.assertTrue(alice_file.exists())
        self.assertIn("alice", self.window.channel_rows)

        self.window.remove_button.invoke()
        self.window._remove_keep_button.invoke()
        wait_until(
            self.window,
            lambda: "alice" not in self.window.channel_rows,
            message="channel removed keeping media",
        )
        self.assertTrue(alice_file.exists())
        self.assertIsNone(self.manager.db.get_channel_by_username("alice"))
        self.assertIn("Media files were kept", self.window.status_label.cget("text"))
        self.assertIsNone(self.window.selected_channel)

        self.select("bob")
        self.window.remove_button.invoke()
        self.window._remove_delete_button.invoke()
        wait_until(
            self.window,
            lambda: "bob" not in self.window.channel_rows,
            message="channel removed with media",
        )
        self.assertFalse((self.media / "bob").exists())
        self.assertTrue(self.media.exists())
        self.assertIn(
            "deleted its media files", self.window.status_label.cget("text")
        )


class ShutdownTests(UITestBase):
    def test_close_during_active_download_cancels_and_persists_settings(self):
        self.write_video(
            "alice", "2026-12-15-18-32-41-first-111.mp4", size=100
        )
        self.handler.add_channel("alice", ["222"])
        started = threading.Event()
        cancel_seen = threading.Event()

        def on_download(opts, url, path, hooks):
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
                cancel_seen.set()
                raise

        self.handler.on_download = on_download
        self.start_ready()
        self.select("alice")
        self.apply_geometry(self.window, "1000x700")
        self.window.download_button.invoke()
        self.assertTrue(started.wait(3))
        wait_until(
            self.window,
            lambda: self.window.stop_button.cget("state") == "normal",
            message="download active before close",
        )
        start_time = time.monotonic()
        self.window.on_close()
        elapsed = time.monotonic() - start_time
        self.assertLess(elapsed, 5.0)
        self.assertTrue(cancel_seen.is_set())
        self.assertTrue(self.settings_path.exists())
        data = json.loads(self.settings_path.read_text(encoding="utf-8"))
        self.assertTrue(data["geometry"].startswith("1000x700"))
        self.assertIsNone(self.manager.db._conn)
        self.assertEqual(
            list((self.media / "alice").glob("*-222.*")), []
        )


if __name__ == "__main__":
    unittest.main()
