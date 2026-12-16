"""Tests for Phase 2: local archive and SQLite database."""

from __future__ import annotations

import shutil
import sqlite3
import tempfile
import unittest
from pathlib import Path

from src.database import (
    ArchiveDatabase,
    ArchiveManager,
    DownloadStatus,
    parse_video_filename,
    scan_media,
)


def write_file(path: Path, content: bytes = b"video-data") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    return path


class DatabaseInitializationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="tt_phase2_"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)

    def test_initializes_database_file_and_schema(self):
        db_path = self.tmp / "nested" / "data" / "archive.db"
        db = ArchiveDatabase(db_path)
        self.addCleanup(db.close)
        self.assertTrue(db_path.exists())

        tables = {
            row[0]
            for row in db.connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            ).fetchall()
        }
        self.assertIn("channels", tables)
        self.assertIn("videos", tables)

        channel_columns = {
            row["name"] for row in db.connection.execute("PRAGMA table_info(channels)")
        }
        self.assertTrue({"id", "username", "profile_url", "notes"} <= channel_columns)
        video_columns = {
            row["name"] for row in db.connection.execute("PRAGMA table_info(videos)")
        }
        self.assertTrue(
            {
                "video_id",
                "channel_id",
                "title",
                "caption",
                "upload_timestamp",
                "upload_date",
                "duration",
                "url",
                "filename",
                "filepath",
                "filesize",
                "download_status",
            }
            <= video_columns
        )

    def test_initialization_is_idempotent_and_persists_data(self):
        db_path = self.tmp / "archive.db"
        db = ArchiveDatabase(db_path)
        db.create_channel("alice")
        db.close()

        reopened = ArchiveDatabase(db_path)
        self.addCleanup(reopened.close)
        self.assertIsNotNone(reopened.get_channel_by_username("alice"))

    def test_recovers_from_corrupt_database_file(self):
        db_path = self.tmp / "archive.db"
        db_path.write_bytes(b"this is not a sqlite database")
        db = ArchiveDatabase(db_path)
        self.addCleanup(db.close)
        self.assertEqual(db.list_channels(), [])
        self.assertTrue((self.tmp / "archive.db.corrupt").exists())
        db.create_channel("recovered")
        self.assertEqual(db.get_channel_by_username("recovered").username, "recovered")


class ChannelCrudTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="tt_phase2_"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.db = ArchiveDatabase(self.tmp / "archive.db")
        self.addCleanup(self.db.close)

    def test_create_read_update_delete_channel(self):
        channel = self.db.create_channel(
            "fabio_cristi",
            display_name="Fabio",
            profile_url="https://www.tiktok.com/@fabio_cristi",
            description="Bio",
            follower_count=42,
        )
        self.assertIsNotNone(channel.id)
        self.assertEqual(channel.username, "fabio_cristi")
        self.assertEqual(channel.follower_count, 42)

        fetched = self.db.get_channel(channel.id)
        self.assertEqual(fetched, channel)
        self.assertEqual(self.db.get_channel_by_username("FABIO_CRISTI").id, channel.id)
        self.assertIsNone(self.db.get_channel(9999))
        self.assertIsNone(self.db.get_channel_by_username("nobody"))

        updated = self.db.update_channel(
            channel.id, display_name="Fabio C.", follower_count=43
        )
        self.assertEqual(updated.display_name, "Fabio C.")
        self.assertEqual(updated.follower_count, 43)

        # Unknown fields are ignored.
        unchanged = self.db.update_channel(channel.id, nonexistent="x")
        self.assertEqual(unchanged.display_name, "Fabio C.")

        self.assertTrue(self.db.delete_channel(channel.id))
        self.assertFalse(self.db.delete_channel(channel.id))
        self.assertIsNone(self.db.get_channel(channel.id))

    def test_channel_notes_create_update_and_manager_helper(self):
        channel = self.db.create_channel("alice", notes="Cooking tips")
        self.assertEqual(channel.notes, "Cooking tips")
        self.assertEqual(self.db.get_channel(channel.id).notes, "Cooking tips")

        updated = self.db.update_channel(channel.id, notes="Travel and food")
        self.assertEqual(updated.notes, "Travel and food")

        tmp = Path(tempfile.mkdtemp(prefix="tt_notes_"))
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        media = tmp / "media"
        (media / "alice").mkdir(parents=True)
        manager = ArchiveManager(tmp / "data" / "archive.db", media)
        self.addCleanup(manager.close)
        manager.reconcile()
        saved = manager.set_channel_notes("alice", "  Daily vlogs  ")
        self.assertEqual(saved.notes, "Daily vlogs")
        self.assertEqual(manager.get_channel("alice").notes, "Daily vlogs")
        self.assertIsNone(manager.set_channel_notes("missing", "x"))

    def test_channel_username_unique_case_insensitive(self):
        self.db.create_channel("Alice")
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.create_channel("alice")
        with self.assertRaises(ValueError):
            self.db.create_channel("   ")

    def test_list_channels_sorted(self):
        self.db.create_channel("zeta")
        self.db.create_channel("Alpha")
        names = [c.username for c in self.db.list_channels()]
        self.assertEqual(names, ["Alpha", "zeta"])

    def test_delete_channel_cascades_videos_but_keeps_files(self):
        channel = self.db.create_channel("alice")
        file_path = write_file(self.tmp / "media" / "alice" / "v.mp4")
        self.db.create_video("111", channel.id, filename="v.mp4", filepath="alice/v.mp4")
        self.assertTrue(self.db.delete_channel(channel.id))
        self.assertIsNone(self.db.get_video("111"))
        self.assertTrue(file_path.exists())


class VideoCrudTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="tt_phase2_"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.db = ArchiveDatabase(self.tmp / "archive.db")
        self.addCleanup(self.db.close)
        self.channel = self.db.create_channel("alice")
        self.other = self.db.create_channel("bob")

    def test_create_read_update_delete_video(self):
        video = self.db.create_video(
            "123456",
            self.channel.id,
            title="My title",
            caption="My caption",
            upload_timestamp=1765823561.0,
            upload_date="20261215",
            duration=12.5,
            url="https://www.tiktok.com/@alice/video/123456",
            filename="2026-12-15-18-32-41-my-title-123456.mp4",
            filepath="alice/2026-12-15-18-32-41-my-title-123456.mp4",
            extension="mp4",
            filesize=1024,
            download_status=DownloadStatus.FAILED,
        )
        self.assertEqual(video.download_status, "failed")
        self.assertEqual(video.filesize, 1024)

        fetched = self.db.get_video("123456")
        self.assertEqual(fetched.title, "My title")
        self.assertEqual(fetched.caption, "My caption")
        self.assertEqual(fetched.upload_timestamp, 1765823561.0)
        self.assertEqual(fetched.duration, 12.5)

        updated = self.db.update_video(
            "123456",
            title="New title",
            download_status=DownloadStatus.DOWNLOADED,
            filesize=2048,
        )
        self.assertEqual(updated.title, "New title")
        self.assertEqual(updated.download_status, "downloaded")
        self.assertEqual(updated.filesize, 2048)
        self.assertEqual(updated.caption, "My caption")

        self.assertTrue(self.db.delete_video("123456"))
        self.assertFalse(self.db.delete_video("123456"))
        self.assertIsNone(self.db.get_video("123456"))

    def test_video_requires_existing_channel_and_unique_id(self):
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.create_video("999", 12345)
        self.db.create_video("999", self.channel.id)
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.create_video("999", self.other.id)
        with self.assertRaises(ValueError):
            self.db.create_video("  ", self.channel.id)

    def test_list_videos_filters_by_channel(self):
        self.db.create_video("1", self.channel.id, filename="a.mp4", upload_timestamp=10)
        self.db.create_video("2", self.channel.id, filename="b.mp4", upload_timestamp=20)
        self.db.create_video("3", self.other.id, filename="c.mp4")
        alice_ids = [v.video_id for v in self.db.list_videos(self.channel.id)]
        self.assertEqual(alice_ids, ["2", "1"])
        self.assertEqual(len(self.db.list_videos()), 3)

    def test_channel_stats(self):
        self.db.create_video("1", self.channel.id, filesize=100)
        self.db.create_video("2", self.channel.id, filesize=250)
        stats = self.db.get_channel_stats(self.channel.id)
        self.assertEqual(stats.username, "alice")
        self.assertEqual(stats.video_count, 2)
        self.assertEqual(stats.total_size, 350)
        other_stats = self.db.get_channel_stats(self.other.id)
        self.assertEqual(other_stats.video_count, 0)
        self.assertEqual(other_stats.total_size, 0)
        self.assertIsNone(self.db.get_channel_stats(9999))
        all_stats = {s.username: s for s in self.db.get_all_channel_stats()}
        self.assertEqual(all_stats["alice"].total_size, 350)
        self.assertEqual(all_stats["bob"].video_count, 0)


class FilenameParsingTests(unittest.TestCase):
    def test_parses_full_timestamp_name(self):
        parsed = parse_video_filename(
            "2026-12-15-18-32-41-topic-123456.mp4"
        )
        self.assertEqual(parsed.video_id, "123456")
        self.assertEqual(parsed.date, "2026-12-15")
        self.assertEqual(parsed.topic, "topic")
        self.assertIsNotNone(parsed.timestamp)

    def test_parses_date_only_name(self):
        parsed = parse_video_filename("2026-12-15-my-topic-video_1.mp4")
        self.assertEqual(parsed.video_id, "video_1")
        self.assertEqual(parsed.date, "2026-12-15")
        self.assertIsNone(parsed.timestamp)
        self.assertEqual(parsed.topic, "my-topic")

    def test_falls_back_for_non_convention_name(self):
        parsed = parse_video_filename("random clip.mp4")
        self.assertEqual(parsed.video_id, "random clip")
        self.assertIsNone(parsed.date)
        self.assertIsNone(parsed.timestamp)

    def test_invalid_date_falls_back(self):
        parsed = parse_video_filename("2026-13-45-topic-123.mp4")
        self.assertEqual(parsed.video_id, "2026-13-45-topic-123")
        self.assertIsNone(parsed.date)


class ScannerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="tt_phase2_"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.media = self.tmp / "media"

    def test_missing_media_directory_returns_empty_scan(self):
        result = scan_media(self.media)
        self.assertEqual(result.channels, [])
        self.assertEqual(result.videos, [])

    def test_scans_channels_and_video_files_independently(self):
        write_file(self.media / ".gitkeep", b"")
        write_file(self.media / "loose_video.mp4", b"loose")
        write_file(
            self.media / "fabio_cristi" / "2026-12-15-18-32-41-topic-123456.mp4",
            b"12345",
        )
        write_file(
            self.media / "manual_user" / "clip.MOV",
            b"123",
        )
        write_file(self.media / "manual_user" / "nested" / "other.webm", b"12")
        write_file(self.media / "manual_user" / "notes.txt", b"text")
        write_file(self.media / "manual_user" / "video.mp4.part", b"partial")
        write_file(self.media / "manual_user" / ".hidden.mp4", b"hidden")
        write_file(self.media / "empty_channel" / "readme.txt", b"text")

        result = scan_media(self.media)
        by_name = {channel.username: channel for channel in result.channels}
        self.assertEqual(
            set(by_name), {"fabio_cristi", "manual_user", "empty_channel"}
        )

        fabio_videos = by_name["fabio_cristi"].videos
        self.assertEqual(len(fabio_videos), 1)
        video = fabio_videos[0]
        self.assertEqual(video.video_id, "123456")
        self.assertEqual(video.filesize, 5)
        self.assertEqual(video.extension, "mp4")
        self.assertEqual(video.filepath, "fabio_cristi/2026-12-15-18-32-41-topic-123456.mp4")
        self.assertEqual(video.upload_date, "20261215")
        self.assertIsNotNone(video.upload_timestamp)

        manual = by_name["manual_user"].videos
        self.assertEqual(
            [v.filename for v in manual], ["clip.MOV", "other.webm"]
        )
        self.assertEqual(
            {v.filepath for v in manual},
            {"manual_user/clip.MOV", "manual_user/nested/other.webm"},
        )
        self.assertEqual(manual[0].extension, "mov")
        self.assertEqual(manual[0].video_id, "clip")
        self.assertEqual(by_name["empty_channel"].videos, [])


class ReconciliationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="tt_phase2_"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.media = self.tmp / "media"
        self.db_path = self.tmp / "data" / "archive.db"
        self.manager = ArchiveManager(self.db_path, self.media)
        self.addCleanup(self.manager.close)

    def test_reconcile_indexes_files_and_calculates_stats(self):
        write_file(
            self.media / "fabio_cristi" / "2026-12-15-18-32-41-topic-123456.mp4",
            b"a" * 10,
        )
        write_file(
            self.media / "fabio_cristi" / "2026-12-16-topic-999.mp4",
            b"b" * 20,
        )
        write_file(self.media / "another_author" / "clip.mp4", b"c" * 7)
        write_file(self.media / "my channel" / ".gitkeep", b"")

        result = self.manager.reconcile()
        self.assertEqual(
            set(result.added_channels), {"fabio_cristi", "another_author", "my channel"}
        )
        self.assertEqual(set(result.added_videos), {"123456", "999", "clip"})

        channels = {c.username: c for c in self.manager.db.list_channels()}
        self.assertIn("fabio_cristi", channels)
        self.assertEqual(
            channels["fabio_cristi"].profile_url,
            "https://www.tiktok.com/@fabio_cristi",
        )
        self.assertEqual(channels["my channel"].profile_url, "")

        video = self.manager.db.get_video("123456")
        self.assertEqual(video.channel_id, channels["fabio_cristi"].id)
        self.assertEqual(video.filename, "2026-12-15-18-32-41-topic-123456.mp4")
        self.assertEqual(
            video.filepath, "fabio_cristi/2026-12-15-18-32-41-topic-123456.mp4"
        )
        self.assertEqual(video.filesize, 10)
        self.assertEqual(video.extension, "mp4")
        self.assertEqual(video.download_status, "downloaded")
        self.assertEqual(video.upload_date, "20261215")

        date_only = self.manager.db.get_video("999")
        self.assertIsNone(date_only.upload_timestamp)
        self.assertEqual(date_only.upload_date, "20261216")

        stats = {s.username: s for s in result.stats}
        self.assertEqual(stats["fabio_cristi"].video_count, 2)
        self.assertEqual(stats["fabio_cristi"].total_size, 30)
        self.assertEqual(stats["another_author"].video_count, 1)
        self.assertEqual(stats["another_author"].total_size, 7)
        self.assertEqual(stats["my channel"].video_count, 0)
        self.assertEqual(stats["my channel"].total_size, 0)

        self.assertEqual(self.manager.get_channel_stats("fabio_cristi").video_count, 2)
        self.assertEqual(len(self.manager.list_videos("fabio_cristi")), 2)
        self.assertIsNone(self.manager.get_channel_stats("missing"))

    def test_reconcile_is_idempotent(self):
        write_file(
            self.media / "fabio_cristi" / "2026-12-15-topic-123456.mp4", b"x"
        )
        self.manager.reconcile()
        second = self.manager.reconcile()
        self.assertEqual(second.added_channels, [])
        self.assertEqual(second.updated_channels, [])
        self.assertEqual(second.removed_channels, [])
        self.assertEqual(second.added_videos, [])
        self.assertEqual(second.updated_videos, [])
        self.assertEqual(second.removed_videos, [])
        self.assertEqual(len(self.manager.db.list_channels()), 1)
        self.assertEqual(len(self.manager.db.list_videos()), 1)

    def test_reconcile_handles_added_changed_and_removed_files(self):
        old_file = write_file(
            self.media / "fabio_cristi" / "2026-12-15-topic-111.mp4", b"111"
        )
        self.manager.reconcile()
        self.manager.db.update_video(
            "111", title="Known title", caption="Known caption", duration=5.0
        )

        # File content changes size, metadata must be preserved.
        old_file.write_bytes(b"111111")
        # New manually placed channel and file.
        write_file(self.media / "manual_user" / "my-clip.mp4", b"new")

        result = self.manager.reconcile()
        self.assertEqual(result.updated_videos, ["111"])
        self.assertEqual(result.added_channels, ["manual_user"])
        self.assertEqual(set(result.added_videos), {"my-clip"})

        video = self.manager.db.get_video("111")
        self.assertEqual(video.filesize, 6)
        self.assertEqual(video.title, "Known title")
        self.assertEqual(video.caption, "Known caption")
        self.assertEqual(video.duration, 5.0)

        manual_channel = self.manager.get_channel("manual_user")
        self.assertEqual(manual_channel.profile_url, "https://www.tiktok.com/@manual_user")
        manual_video = self.manager.db.get_video("my-clip")
        self.assertEqual(manual_video.channel_id, manual_channel.id)
        self.assertEqual(manual_video.filesize, 3)

        # Removing the folders removes DB rows but never touches other media.
        old_file.unlink()
        shutil.rmtree(self.media / "fabio_cristi")
        shutil.rmtree(self.media / "manual_user")
        result = self.manager.reconcile()
        self.assertEqual(result.removed_channels, ["fabio_cristi", "manual_user"])
        self.assertEqual(set(result.removed_videos), {"111", "my-clip"})
        self.assertEqual(self.manager.db.list_channels(), [])
        self.assertEqual(self.manager.db.list_videos(), [])

    def test_reconcile_detects_renamed_file(self):
        channel_dir = self.media / "alice"
        write_file(channel_dir / "2026-12-15-topic-111.mp4", b"x")
        self.manager.reconcile()
        (channel_dir / "2026-12-15-topic-111.mp4").rename(
            channel_dir / "2026-12-16-topic-111.mp4"
        )
        result = self.manager.reconcile()
        self.assertEqual(result.updated_videos, ["111"])
        video = self.manager.db.get_video("111")
        self.assertEqual(video.filename, "2026-12-16-topic-111.mp4")
        self.assertEqual(video.filepath, "alice/2026-12-16-topic-111.mp4")
        self.assertEqual(video.upload_date, "20261216")

    def test_reconcile_marks_records_downloaded_and_removes_stale_db_rows(self):
        write_file(self.media / "alice" / "clip.mp4", b"x")
        self.manager.reconcile()
        channel = self.manager.get_channel("alice")
        self.manager.db.update_video("clip", download_status=DownloadStatus.MISSING)
        self.manager.db.create_channel("ghost")
        self.manager.db.create_video("ghostvid", channel.id, filepath="alice/ghost.mp4")

        result = self.manager.reconcile()
        self.assertEqual(result.updated_videos, ["clip"])
        self.assertEqual(result.removed_channels, ["ghost"])
        self.assertEqual(result.removed_videos, ["ghostvid"])
        self.assertEqual(
            self.manager.db.get_video("clip").download_status, "downloaded"
        )

    def test_recovers_archive_after_database_loss(self):
        file_path = write_file(
            self.media / "fabio_cristi" / "2026-12-15-18-32-41-topic-123456.mp4",
            b"data",
        )
        self.manager.reconcile()
        self.assertEqual(len(self.manager.db.list_videos()), 1)
        self.manager.close()

        # Simulate total database loss.
        self.db_path.unlink()
        self.manager = ArchiveManager(self.db_path, self.media)
        self.addCleanup(self.manager.close)
        self.assertEqual(self.manager.db.list_channels(), [])

        result = self.manager.reconcile()
        self.assertEqual(result.added_channels, ["fabio_cristi"])
        self.assertEqual(result.added_videos, ["123456"])
        self.assertEqual(self.manager.db.get_video("123456").filesize, 4)
        self.assertEqual(self.manager.get_channel_stats("fabio_cristi").video_count, 1)
        self.assertTrue(file_path.exists())

    def test_recovers_from_corrupt_database_during_manager_startup(self):
        write_file(self.media / "alice" / "clip.mp4", b"zz")
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.db_path.write_bytes(b"corrupted")
        self.manager.close()
        self.manager = ArchiveManager(self.db_path, self.media)
        self.addCleanup(self.manager.close)
        result = self.manager.reconcile()
        self.assertEqual(result.added_channels, ["alice"])
        self.assertEqual(result.added_videos, ["clip"])
        self.assertEqual(self.manager.get_channel_stats("alice").total_size, 2)
        self.assertTrue((self.db_path.parent / "archive.db.corrupt").exists())


if __name__ == "__main__":
    unittest.main()
