"""Tests for Phase 3: new video detection and incremental synchronization."""

from __future__ import annotations

import shutil
import sqlite3
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from yt_dlp.utils import DownloadError

from src.core import ArchiveSynchronizer, YTDLPClient
from src.core.errors import VideoAccessError
from src.database import ArchiveDatabase, ArchiveManager, ScanStatus

T1 = "2026-12-16T10:00:00+00:00"
T2 = "2026-12-16T11:00:00+00:00"
T3 = "2026-12-16T12:00:00+00:00"
UPLOAD_TS = datetime(2026, 12, 15, 18, 32, 41, tzinfo=timezone.utc).timestamp()


class FakeYDL:
    def __init__(self, opts, handler, created):
        self.opts = opts
        self.handler = handler
        created.append(self)

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False

    def extract_info(self, url, download=False):
        return self.handler(self.opts, url, download)


def make_factory(handler):
    created = []

    def factory(opts):
        return FakeYDL(opts, handler, created)

    factory.created = created
    return factory


def write_file(path: Path, content: bytes = b"video-data") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    return path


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


class FakeHandler:
    """In-memory TikTok backend for scan and download calls."""

    def __init__(self):
        self.channels: dict[str, object] = {}
        self.video_infos: dict[str, object] = {}
        self.scan_calls: list[tuple[str, dict]] = []
        self.metadata_calls: list[tuple[str, dict]] = []
        self.download_calls: list[str] = []
        self.download_flags: list[bool] = []

    def add_channel(self, username: str, video_ids, declared_count=None):
        url = f"https://www.tiktok.com/@{username}"
        self.channels[url] = channel_info(username, video_ids, declared_count)
        for video_id in video_ids:
            video_url = f"{url}/video/{video_id}"
            if video_url not in self.video_infos:
                self.video_infos[video_url] = video_info(
                    username, video_id, f"Video {video_id}"
                )

    def _video_for(self, url: str):
        if url in self.video_infos:
            value = self.video_infos[url]
            if isinstance(value, BaseException):
                raise value
            return value
        raise AssertionError(f"Unexpected video URL: {url}")

    def __call__(self, opts, url, download):
        self.download_flags.append(bool(download))
        if download:
            self.download_calls.append(url)
            info = self._video_for(url)
            path = Path(opts["outtmpl"].replace("%%", "%"))
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"video-content")
            return {
                "id": info["id"],
                "requested_downloads": [{"filepath": str(path)}],
            }
        if url in self.channels:
            self.scan_calls.append((url, dict(opts)))
            value = self.channels[url]
            if isinstance(value, BaseException):
                raise value
            return value
        self.metadata_calls.append((url, dict(opts)))
        return self._video_for(url)


class SyncTestBase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="tt_phase3_"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.media = self.tmp / "media"
        self.db_path = self.tmp / "data" / "archive.db"
        self.manager = ArchiveManager(self.db_path, self.media)
        self.addCleanup(self.manager.close)
        self.handler = FakeHandler()
        self.factory = make_factory(self.handler)
        self.client = YTDLPClient(ydl_factory=self.factory)
        self.now = [T1]

    def make_synchronizer(self):
        return ArchiveSynchronizer(
            self.manager,
            client=self.client,
            now_func=lambda: self.now[0],
        )


class ChannelScanParsingTests(unittest.TestCase):
    def test_scan_channel_videos_returns_ids_urls_and_uses_flat_metadata(self):
        info = {
            "uploader_id": "@fabio_cristi",
            "playlist_count": 4,
            "entries": [
                {
                    "id": "111",
                    "url": "https://www.tiktok.com/@fabio_cristi/video/111",
                },
                {"id": "222"},
                "https://www.tiktok.com/@fabio_cristi/video/333",
                {"id": "111", "url": "https://www.tiktok.com/@fabio_cristi/video/111"},
                {"url": "/@fabio_cristi/video/444"},
            ],
        }
        factory = make_factory(lambda opts, url, download: info)
        client = YTDLPClient(ydl_factory=factory)
        scan = client.scan_channel_videos("https://www.tiktok.com/@fabio_cristi")

        self.assertEqual(scan.username, "fabio_cristi")
        self.assertEqual(scan.video_ids, ["111", "222", "333", "444"])
        self.assertEqual(
            scan.video_urls,
            {
                "111": "https://www.tiktok.com/@fabio_cristi/video/111",
                "222": "https://www.tiktok.com/@fabio_cristi/video/222",
                "333": "https://www.tiktok.com/@fabio_cristi/video/333",
                "444": "https://www.tiktok.com/@fabio_cristi/video/444",
            },
        )
        self.assertEqual(scan.declared_video_count, 4)
        self.assertTrue(scan.complete)
        self.assertIsNone(scan.error)
        opts = factory.created[0].opts
        self.assertTrue(opts["skip_download"])
        self.assertTrue(opts["extract_flat"])

    def test_scan_channel_videos_flags_count_mismatch_as_incomplete(self):
        info = channel_info("alice", ["111", "222"], declared_count=5)
        factory = make_factory(lambda opts, url, download: info)
        scan = YTDLPClient(ydl_factory=factory).scan_channel_videos(
            "https://www.tiktok.com/@alice"
        )
        self.assertFalse(scan.complete)
        self.assertEqual(scan.video_ids, ["111", "222"])
        self.assertIn("2 of 5", scan.error)

    def test_scan_channel_videos_flags_entries_generator_failure_as_incomplete(self):
        def entries():
            yield {"id": "111"}
            raise RuntimeError("page request failed")

        info = {"uploader_id": "alice", "entries": entries()}
        factory = make_factory(lambda opts, url, download: info)
        scan = YTDLPClient(ydl_factory=factory).scan_channel_videos(
            "https://www.tiktok.com/@alice"
        )
        self.assertFalse(scan.complete)
        self.assertIn("page request failed", scan.error)

    def test_scan_channel_videos_wraps_access_errors(self):
        def handler(opts, url, download):
            raise DownloadError("This profile is inaccessible")

        factory = make_factory(handler)
        client = YTDLPClient(ydl_factory=factory)
        with self.assertRaises(VideoAccessError) as ctx:
            client.scan_channel_videos("https://www.tiktok.com/@alice")
        self.assertEqual(ctx.exception.reason, "inaccessible")


class RefreshTests(SyncTestBase):
    def test_refresh_is_metadata_only_compares_ids_and_stores_timestamp(self):
        local_file = write_file(
            self.media / "fabio_cristi" / "2026-12-15-18-32-41-first-111.mp4",
            b"local",
        )
        self.handler.add_channel("fabio_cristi", ["111", "222", "111"])

        synchronizer = self.make_synchronizer()
        result = synchronizer.refresh_channel("@fabio_cristi")

        self.assertTrue(result.complete)
        self.assertEqual(result.status, ScanStatus.OK.value)
        self.assertEqual(result.username, "fabio_cristi")
        self.assertEqual(result.remote_video_ids, ["111", "222"])
        self.assertEqual(result.local_video_ids, ["111"])
        self.assertEqual(result.new_video_ids, ["222"])
        self.assertEqual(result.new_video_count, 1)
        self.assertEqual(result.last_scan_at, T1)
        self.assertIsNone(result.error)
        self.assertEqual(
            result.video_urls["222"],
            "https://www.tiktok.com/@fabio_cristi/video/222",
        )

        # No video metadata extraction and no downloading happened during scan.
        self.assertEqual(self.handler.download_calls, [])
        self.assertEqual(self.handler.metadata_calls, [])
        self.assertEqual(len(self.handler.scan_calls), 1)
        _, opts = self.handler.scan_calls[0]
        self.assertTrue(opts["skip_download"])
        self.assertTrue(opts["extract_flat"])
        self.assertEqual(self.handler.download_flags, [False])

        record = self.manager.get_channel("fabio_cristi")
        self.assertEqual(record.last_scan_at, T1)
        self.assertEqual(record.last_scan_attempt_at, T1)
        self.assertEqual(record.last_scan_status, ScanStatus.OK.value)
        self.assertEqual(record.last_scan_error, "")
        self.assertEqual(record.new_video_count, 1)
        self.assertEqual(local_file.read_bytes(), b"local")
        self.assertEqual(list((self.media / "fabio_cristi").glob("*.mp4")), [local_file])

    def test_manual_refresh_with_no_new_videos_marks_channel_up_to_date(self):
        write_file(
            self.media / "alice" / "2026-12-15-18-32-41-first-111.mp4", b"x"
        )
        self.manager.reconcile()
        self.handler.add_channel("alice", ["111"])
        synchronizer = self.make_synchronizer()

        result = synchronizer.refresh_channel("alice")
        self.assertTrue(result.complete)
        self.assertEqual(result.new_video_count, 0)
        self.assertEqual(result.new_video_ids, [])

        state = synchronizer.get_channel_sync_state("alice")
        self.assertEqual(state.new_video_count, 0)
        self.assertEqual(state.last_scan_status, ScanStatus.OK.value)
        self.assertTrue(state.up_to_date)

    def test_refresh_all_channels_and_new_video_count_display(self):
        write_file(
            self.media / "alice" / "2026-12-15-18-32-41-first-a1.mp4", b"a"
        )
        write_file(
            self.media / "bob" / "2026-12-15-18-32-41-first-b1.mp4", b"b"
        )
        self.manager.reconcile()
        self.handler.add_channel("alice", ["a1", "a2"])
        self.handler.add_channel("bob", ["b1", "b2", "b3"])
        synchronizer = self.make_synchronizer()

        results = synchronizer.refresh_all_channels()
        by_name = {result.username: result for result in results}
        self.assertEqual(set(by_name), {"alice", "bob"})
        self.assertEqual(by_name["alice"].new_video_ids, ["a2"])
        self.assertEqual(by_name["bob"].new_video_ids, ["b2", "b3"])

        self.assertEqual(synchronizer.get_new_video_count("alice"), 1)
        self.assertEqual(synchronizer.get_new_video_count("bob"), 2)
        self.assertIsNone(synchronizer.get_new_video_count("missing"))
        self.assertEqual(
            synchronizer.get_new_video_counts(), {"alice": 1, "bob": 2}
        )
        states = {
            state.username: state
            for state in synchronizer.list_channel_sync_states()
        }
        self.assertEqual(states["alice"].new_video_count, 1)
        self.assertFalse(states["alice"].up_to_date)
        self.assertEqual(states["alice"].last_scan_at, T1)
        self.assertEqual(states["bob"].new_video_count, 2)

        # Channel records expose the stored counts directly as well.
        channels = {c.username: c for c in self.manager.db.list_channels()}
        self.assertEqual(channels["alice"].new_video_count, 1)
        self.assertEqual(channels["bob"].new_video_count, 2)

    def test_refresh_all_continues_after_one_channel_fails(self):
        self.manager.db.create_channel("alice")
        self.manager.db.create_channel("bob")
        self.handler.add_channel("alice", ["a1"])
        self.handler.channels["https://www.tiktok.com/@bob"] = DownloadError(
            "Temporary network timeout"
        )
        synchronizer = self.make_synchronizer()

        results = synchronizer.refresh_all_channels()
        by_name = {result.username: result for result in results}
        self.assertTrue(by_name["alice"].complete)
        self.assertEqual(by_name["alice"].new_video_count, 1)
        self.assertFalse(by_name["bob"].complete)
        self.assertEqual(by_name["bob"].status, ScanStatus.FAILED.value)
        self.assertIsNone(by_name["bob"].last_scan_at)

        alice = self.manager.get_channel("alice")
        bob = self.manager.get_channel("bob")
        self.assertEqual(alice.last_scan_at, T1)
        self.assertEqual(alice.last_scan_status, ScanStatus.OK.value)
        self.assertIsNone(bob.last_scan_at)
        self.assertEqual(bob.last_scan_status, ScanStatus.FAILED.value)
        self.assertIn("Temporary network timeout", bob.last_scan_error)

    def test_invalid_channel_input_returns_failed_result(self):
        synchronizer = self.make_synchronizer()
        result = synchronizer.refresh_channel("@bad/name")
        self.assertFalse(result.complete)
        self.assertEqual(result.status, ScanStatus.FAILED.value)
        self.assertIsNone(result.new_video_count)
        self.assertIsNotNone(result.error)
        self.assertEqual(self.manager.db.list_channels(), [])
        self.assertEqual(self.handler.scan_calls, [])


class IncrementalDownloadTests(SyncTestBase):
    def test_incremental_download_fetches_only_missing_videos(self):
        existing = write_file(
            self.media / "fabio_cristi" / "2026-12-15-18-32-41-first-111.mp4",
            b"existing-local-file",
        )
        self.handler.add_channel("fabio_cristi", ["111", "222", "333"])
        self.handler.video_infos[
            "https://www.tiktok.com/@fabio_cristi/video/222"
        ] = video_info("fabio_cristi", "222", "Second video")
        self.handler.video_infos[
            "https://www.tiktok.com/@fabio_cristi/video/333"
        ] = video_info("fabio_cristi", "333", "Third video")
        synchronizer = self.make_synchronizer()

        update = synchronizer.sync_channel("@fabio_cristi")

        self.assertTrue(update.scan.complete)
        self.assertEqual(update.scan.new_video_ids, ["222", "333"])
        self.assertEqual(update.new_video_count, 0)
        self.assertEqual(
            [result.status for result in update.download_results],
            ["completed", "completed"],
        )
        self.assertEqual(
            self.handler.download_calls,
            [
                "https://www.tiktok.com/@fabio_cristi/video/222",
                "https://www.tiktok.com/@fabio_cristi/video/333",
            ],
        )
        # Existing video metadata is not even extracted again.
        self.assertNotIn(
            "https://www.tiktok.com/@fabio_cristi/video/111",
            [url for url, _ in self.handler.metadata_calls],
        )
        self.assertEqual(existing.read_bytes(), b"existing-local-file")

        channel_dir = self.media / "fabio_cristi"
        files = sorted(path.name for path in channel_dir.glob("*.mp4"))
        self.assertEqual(len(files), 3)
        self.assertIn("2026-12-15-18-32-41-first-111.mp4", files)
        self.assertIn("2026-12-15-second-video-222.mp4", files)
        self.assertIn("2026-12-15-third-video-333.mp4", files)

        record = self.manager.get_channel("fabio_cristi")
        self.assertEqual(record.new_video_count, 0)
        self.assertEqual(record.last_scan_at, T1)
        self.assertEqual(record.last_scan_status, ScanStatus.OK.value)
        state = synchronizer.get_channel_sync_state("fabio_cristi")
        self.assertTrue(state.up_to_date)

        # Newly downloaded videos are indexed in SQLite.
        video_222 = self.manager.db.get_video("222")
        self.assertEqual(video_222.channel_id, record.id)
        self.assertEqual(
            video_222.filename, "2026-12-15-second-video-222.mp4"
        )
        self.assertEqual(
            video_222.filepath,
            "fabio_cristi/2026-12-15-second-video-222.mp4",
        )
        self.assertEqual(video_222.download_status, "downloaded")
        self.assertEqual(video_222.filesize, len(b"video-content"))
        self.assertEqual(video_222.upload_date, "20261215")
        # Date-only filenames no longer encode a publication time.
        self.assertIsNone(video_222.upload_timestamp)
        self.assertIsNotNone(self.manager.db.get_video("333"))
        self.assertIsNone(self.manager.db.get_video("111"))

        # A second sync does not download anything again.
        self.now[0] = T2
        second = synchronizer.sync_channel("@fabio_cristi")
        self.assertEqual(second.scan.new_video_ids, [])
        self.assertEqual(second.download_results, [])
        self.assertEqual(second.new_video_count, 0)
        self.assertEqual(len(self.handler.download_calls), 2)
        self.assertEqual(second.scan.last_scan_at, T2)

    def test_incremental_download_continues_after_failed_video_and_keeps_count(self):
        self.handler.add_channel("alice", ["111", "222", "333"])
        self.handler.video_infos[
            "https://www.tiktok.com/@alice/video/222"
        ] = DownloadError("This video is private")
        synchronizer = self.make_synchronizer()

        update = synchronizer.sync_channel("alice")

        self.assertEqual(
            [result.status for result in update.download_results],
            ["completed", "failed", "completed"],
        )
        self.assertEqual(update.download_results[1].reason, "private")
        self.assertEqual(update.new_video_count, 1)
        self.assertEqual(
            sorted(path.name for path in (self.media / "alice").glob("*.mp4")),
            [
                "2026-12-15-video-111-111.mp4",
                "2026-12-15-video-333-333.mp4",
            ],
        )
        record = self.manager.get_channel("alice")
        self.assertEqual(record.new_video_count, 1)
        self.assertEqual(record.last_scan_status, ScanStatus.OK.value)
        state = synchronizer.get_channel_sync_state("alice")
        self.assertFalse(state.up_to_date)
        self.assertIsNotNone(self.manager.db.get_video("111"))
        self.assertIsNone(self.manager.db.get_video("222"))
        self.assertIsNotNone(self.manager.db.get_video("333"))

        # Next sync only considers the still-missing video.
        self.now[0] = T2
        self.handler.video_infos[
            "https://www.tiktok.com/@alice/video/222"
        ] = video_info("alice", "222", "Recovered video")
        second = synchronizer.sync_channel("alice")
        self.assertEqual(second.scan.new_video_ids, ["222"])
        self.assertEqual(
            [result.status for result in second.download_results], ["completed"]
        )
        self.assertEqual(second.new_video_count, 0)
        self.assertEqual(
            self.handler.download_calls.count(
                "https://www.tiktok.com/@alice/video/111"
            ),
            1,
        )
        self.assertEqual(
            self.handler.download_calls.count(
                "https://www.tiktok.com/@alice/video/333"
            ),
            1,
        )
        self.assertEqual(
            self.handler.download_calls.count(
                "https://www.tiktok.com/@alice/video/222"
            ),
            1,
        )
        self.assertTrue(synchronizer.get_channel_sync_state("alice").up_to_date)


class FailureHandlingTests(SyncTestBase):
    def test_failed_scan_does_not_mark_channel_up_to_date(self):
        write_file(
            self.media / "alice" / "2026-12-15-18-32-41-first-111.mp4", b"x"
        )
        self.manager.reconcile()
        self.handler.add_channel("alice", ["111"])
        synchronizer = self.make_synchronizer()

        first = synchronizer.refresh_channel("alice")
        self.assertTrue(first.complete)
        self.assertEqual(first.last_scan_at, T1)

        self.now[0] = T2
        self.handler.channels["https://www.tiktok.com/@alice"] = DownloadError(
            "Temporary network timeout"
        )
        failed = synchronizer.refresh_channel("alice")
        self.assertFalse(failed.complete)
        self.assertEqual(failed.status, ScanStatus.FAILED.value)
        self.assertIsNone(failed.new_video_count)
        self.assertEqual(failed.last_scan_at, T1)
        self.assertIn("Temporary network timeout", failed.error)

        record = self.manager.get_channel("alice")
        self.assertEqual(record.last_scan_at, T1)
        self.assertEqual(record.last_scan_attempt_at, T2)
        self.assertEqual(record.last_scan_status, ScanStatus.FAILED.value)
        self.assertIn("Temporary network timeout", record.last_scan_error)
        self.assertEqual(record.new_video_count, 0)
        state = synchronizer.get_channel_sync_state("alice")
        self.assertFalse(state.up_to_date)

        # Failed refresh must not trigger downloads.
        metadata_before = len(self.handler.metadata_calls)
        update = synchronizer.sync_channel("alice")
        self.assertIsNone(update.new_video_count)
        self.assertEqual(update.download_results, [])
        self.assertEqual(len(self.handler.metadata_calls), metadata_before)
        self.assertIn("Temporary network timeout", update.error)
        self.assertEqual(self.handler.download_calls, [])

    def test_channel_never_successfully_scanned_is_not_up_to_date(self):
        self.manager.db.create_channel("bob")
        self.handler.channels["https://www.tiktok.com/@bob"] = DownloadError(
            "Service unavailable"
        )
        synchronizer = self.make_synchronizer()

        result = synchronizer.refresh_channel("bob")
        self.assertFalse(result.complete)
        record = self.manager.get_channel("bob")
        self.assertIsNone(record.last_scan_at)
        self.assertEqual(record.last_scan_attempt_at, T1)
        self.assertEqual(record.last_scan_status, ScanStatus.FAILED.value)
        self.assertFalse(synchronizer.get_channel_sync_state("bob").up_to_date)

    def test_incomplete_scan_preserves_previous_success_state(self):
        write_file(
            self.media / "alice" / "2026-12-15-18-32-41-first-111.mp4", b"x"
        )
        self.manager.reconcile()
        self.handler.add_channel("alice", ["111"])
        synchronizer = self.make_synchronizer()
        synchronizer.refresh_channel("alice")

        self.now[0] = T2
        # Only 2 of the declared 3 videos were returned.
        self.handler.channels["https://www.tiktok.com/@alice"] = channel_info(
            "alice", ["111", "222"], declared_count=3
        )
        self.handler.video_infos[
            "https://www.tiktok.com/@alice/video/222"
        ] = video_info("alice", "222", "Video 222")

        incomplete = synchronizer.refresh_channel("alice")
        self.assertFalse(incomplete.complete)
        self.assertEqual(incomplete.status, ScanStatus.INCOMPLETE.value)
        self.assertIsNone(incomplete.new_video_count)
        self.assertEqual(incomplete.last_scan_at, T1)
        self.assertIn("Incomplete channel scan", incomplete.error)

        record = self.manager.get_channel("alice")
        self.assertEqual(record.last_scan_at, T1)
        self.assertEqual(record.last_scan_attempt_at, T2)
        self.assertEqual(record.last_scan_status, ScanStatus.INCOMPLETE.value)
        self.assertIn("Incomplete channel scan", record.last_scan_error)
        self.assertEqual(record.new_video_count, 0)
        state = synchronizer.get_channel_sync_state("alice")
        self.assertFalse(state.up_to_date)

        # Incomplete scan is not used for incremental downloading.
        update = synchronizer.sync_channel("alice")
        self.assertEqual(update.download_results, [])
        self.assertIsNone(update.new_video_count)
        self.assertEqual(self.handler.download_calls, [])

        # A complete scan recovers and updates state normally.
        self.now[0] = T3
        self.handler.channels["https://www.tiktok.com/@alice"] = channel_info(
            "alice", ["111", "222"], declared_count=2
        )
        recovered = synchronizer.refresh_channel("alice")
        self.assertTrue(recovered.complete)
        self.assertEqual(recovered.new_video_count, 1)
        self.assertEqual(recovered.last_scan_at, T3)
        record = self.manager.get_channel("alice")
        self.assertEqual(record.last_scan_at, T3)
        self.assertEqual(record.last_scan_status, ScanStatus.OK.value)
        self.assertEqual(record.last_scan_error, "")
        self.assertEqual(record.new_video_count, 1)


class MigrationTests(unittest.TestCase):
    def test_existing_database_is_migrated_with_scan_state_columns(self):
        tmp = Path(tempfile.mkdtemp(prefix="tt_phase3_migrate_"))
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        db_path = tmp / "archive.db"
        conn = sqlite3.connect(str(db_path))
        conn.executescript(
            """
            CREATE TABLE channels (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT NOT NULL UNIQUE COLLATE NOCASE,
                display_name TEXT NOT NULL DEFAULT '',
                profile_url TEXT NOT NULL DEFAULT '',
                description TEXT NOT NULL DEFAULT '',
                follower_count INTEGER,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE videos (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                video_id TEXT NOT NULL UNIQUE,
                channel_id INTEGER NOT NULL REFERENCES channels(id) ON DELETE CASCADE,
                title TEXT NOT NULL DEFAULT '',
                caption TEXT NOT NULL DEFAULT '',
                upload_timestamp REAL,
                upload_date TEXT,
                duration REAL,
                url TEXT NOT NULL DEFAULT '',
                filename TEXT NOT NULL DEFAULT '',
                filepath TEXT NOT NULL DEFAULT '',
                extension TEXT NOT NULL DEFAULT '',
                filesize INTEGER NOT NULL DEFAULT 0,
                download_status TEXT NOT NULL DEFAULT 'downloaded',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            INSERT INTO channels
                (username, profile_url, created_at, updated_at)
            VALUES
                ('alice', 'https://www.tiktok.com/@alice', 't0', 't0');
            """
        )
        conn.commit()
        conn.close()

        db = ArchiveDatabase(db_path)
        self.addCleanup(db.close)
        columns = {
            row["name"] for row in db.connection.execute("PRAGMA table_info(channels)")
        }
        self.assertTrue(
            {
                "last_scan_at",
                "last_scan_attempt_at",
                "last_scan_status",
                "last_scan_error",
                "new_video_count",
                "notes",
            }
            <= columns
        )
        alice = db.get_channel_by_username("alice")
        self.assertEqual(alice.notes, "")
        self.assertIsNone(alice.last_scan_at)
        self.assertIsNone(alice.last_scan_attempt_at)
        self.assertEqual(alice.last_scan_status, ScanStatus.NEVER.value)
        self.assertEqual(alice.last_scan_error, "")
        self.assertEqual(alice.new_video_count, 0)

        updated = db.update_channel(
            alice.id,
            last_scan_at=T1,
            last_scan_attempt_at=T1,
            last_scan_status=ScanStatus.OK.value,
            new_video_count=2,
        )
        self.assertEqual(updated.last_scan_at, T1)
        self.assertEqual(updated.new_video_count, 2)


if __name__ == "__main__":
    unittest.main()
