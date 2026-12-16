"""Tests for the Phase 1 core download engine (all network calls mocked)."""

from __future__ import annotations

import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from yt_dlp.utils import DownloadError

from src.core import (
    ChannelMetadata,
    DownloadArchive,
    DownloadEvent,
    DownloadEventType,
    TikTokDownloader,
    VideoMetadata,
    YTDLPClient,
    build_video_filename,
    classify_error_message,
    extract_username,
    extract_username_from_url,
    format_publication_date,
    generate_topic,
    normalize_profile_url,
    sanitize_component,
    sanitize_filename,
)
from src.core.errors import VideoAccessError


class FakeYDL:
    """Minimal stand-in for yt_dlp.YoutubeDL."""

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


def sample_video_info(**overrides):
    info = {
        "id": "123456",
        "title": "Topic video",
        "description": "Caption text",
        "timestamp": datetime(2026, 12, 15, 18, 32, 41, tzinfo=timezone.utc).timestamp(),
        "upload_date": "20261215",
        "duration": 12.5,
        "webpage_url": "https://www.tiktok.com/@fabio_cristi/video/123456",
        "ext": "mp4",
    }
    info.update(overrides)
    return info


class UrlNormalizationTests(unittest.TestCase):
    def test_normalizes_at_username(self):
        self.assertEqual(
            normalize_profile_url("@fabio_cristi"),
            "https://www.tiktok.com/@fabio_cristi",
        )

    def test_normalizes_bare_username(self):
        self.assertEqual(
            normalize_profile_url("fabio_cristi"),
            "https://www.tiktok.com/@fabio_cristi",
        )

    def test_normalizes_full_url_variants(self):
        expected = "https://www.tiktok.com/@fabio_cristi"
        self.assertEqual(
            normalize_profile_url("https://www.tiktok.com/@fabio_cristi"), expected
        )
        self.assertEqual(
            normalize_profile_url("https://www.tiktok.com/@fabio_cristi/?lang=en"),
            expected,
        )
        self.assertEqual(
            normalize_profile_url("https://tiktok.com/@fabio_cristi"), expected
        )
        self.assertEqual(
            normalize_profile_url("www.tiktok.com/@fabio_cristi"), expected
        )
        self.assertEqual(
            normalize_profile_url("https://www.tiktok.com/@fabio_cristi/video/123456"),
            expected,
        )

    def test_extract_username_from_url(self):
        self.assertEqual(
            extract_username_from_url(
                "https://www.tiktok.com/@fabio_cristi/video/123456"
            ),
            "fabio_cristi",
        )
        self.assertIsNone(extract_username_from_url("https://example.com/video/1"))

    def test_rejects_invalid_input(self):
        for value in ("", "   ", "@bad name", "https://example.com/@user", "https://www.tiktok.com/"):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    normalize_profile_url(value)
        with self.assertRaises(ValueError):
            extract_username("@has/slash")


class FilenameTests(unittest.TestCase):
    def test_sanitize_component_removes_invalid_characters(self):
        self.assertEqual(
            sanitize_component('a<b>c:d"e/f\\g|h?i*j'),
            "a b c d e f g h i j",
        )
        self.assertEqual(sanitize_component("  lots   of\tspace. "), "lots of space")
        self.assertEqual(sanitize_component("CON"), "_CON")
        self.assertEqual(sanitize_component("nul.txt"), "_nul.txt")

    def test_sanitize_filename_preserves_extension(self):
        self.assertEqual(sanitize_filename('bad<>name.MP4'), "bad name.MP4")
        long_name = "a" * 200 + ".mp4"
        self.assertLessEqual(len(sanitize_filename(long_name, max_length=50)), 50)
        self.assertTrue(sanitize_filename(long_name, max_length=50).endswith(".mp4"))

    def test_topic_generation(self):
        self.assertEqual(
            generate_topic("This is the Best TikTok Video Ever"),
            "best-tiktok-video-ever",
        )
        self.assertEqual(
            generate_topic("One two three four five six seven"),
            "one-two-three-four-five",
        )
        self.assertEqual(generate_topic("Topic"), "topic")
        self.assertEqual(generate_topic("", ""), "video")
        self.assertEqual(generate_topic("Check https://example.com/x now"), "check-now")

    def test_publication_date_formatting(self):
        ts = datetime(2026, 12, 15, 18, 32, 41, tzinfo=timezone.utc).timestamp()
        self.assertEqual(format_publication_date(ts, "20261215"), "2026-12-15-18-32-41")
        self.assertEqual(format_publication_date(None, "20261215"), "2026-12-15")
        self.assertEqual(format_publication_date(None, "2026-12-15"), "2026-12-15")
        self.assertEqual(format_publication_date(None, None), "undated")

    def test_build_video_filename_convention(self):
        video = VideoMetadata(
            id="123456",
            title="Topic",
            caption="some caption",
            timestamp=datetime(2026, 12, 15, 18, 32, 41, tzinfo=timezone.utc).timestamp(),
            upload_date="20261215",
            duration=10.0,
            url="https://www.tiktok.com/@a/video/123456",
            ext="mp4",
        )
        self.assertEqual(
            build_video_filename(video), "2026-12-15-18-32-41-topic-123456.mp4"
        )

    def test_build_video_filename_date_only_and_extension_preserved(self):
        video = VideoMetadata(
            id="123456",
            title="Big: Cool/Video",
            caption="",
            timestamp=None,
            upload_date="20261215",
            duration=None,
            url="https://www.tiktok.com/@a/video/123456",
            ext="webm",
        )
        self.assertEqual(
            build_video_filename(video), "2026-12-15-big-cool-video-123456.webm"
        )

    def test_build_video_filename_without_date(self):
        video = VideoMetadata(
            id="abc/def",
            title="Hello World",
            caption="",
            timestamp=None,
            upload_date=None,
            duration=None,
            url="",
            ext="mp4",
        )
        filename = build_video_filename(video)
        self.assertEqual(filename, "undated-hello-world-abc-def.mp4")
        self.assertNotIn("/", filename)


class ArchiveTests(unittest.TestCase):
    def test_archive_persists_and_prevents_duplicates(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "data" / "download_archive.json"
            archive = DownloadArchive(path)
            self.assertFalse(archive.contains("111"))
            self.assertTrue(archive.add("111"))
            self.assertFalse(archive.add("111"))
            self.assertEqual(archive.update(["111", "222"]), 1)
            self.assertEqual(archive.video_ids, {"111", "222"})

            reloaded = DownloadArchive(path)
            self.assertTrue(reloaded.contains("111"))
            self.assertTrue(reloaded.contains("222"))
            payload = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(payload["video_ids"], ["111", "222"])

    def test_archive_tolerates_corrupt_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "archive.json"
            path.write_text("not json", encoding="utf-8")
            archive = DownloadArchive(path)
            self.assertEqual(archive.video_ids, set())
            self.assertTrue(archive.add("333"))


class IntegrationTests(unittest.TestCase):
    def test_extract_video_metadata_maps_fields(self):
        info = sample_video_info()
        factory = make_factory(lambda opts, url, download: info)
        client = YTDLPClient(ydl_factory=factory)
        video = client.extract_video_info(info["webpage_url"])
        self.assertEqual(video.id, "123456")
        self.assertEqual(video.title, "Topic video")
        self.assertEqual(video.caption, "Caption text")
        self.assertEqual(video.timestamp, info["timestamp"])
        self.assertEqual(video.upload_date, "20261215")
        self.assertEqual(video.duration, 12.5)
        self.assertEqual(video.url, info["webpage_url"])
        self.assertEqual(video.ext, "mp4")
        self.assertTrue(factory.created[0].opts["skip_download"])
        self.assertTrue(factory.created[0].opts["noplaylist"])

    def test_extract_video_metadata_caption_fallback(self):
        info = sample_video_info(description=None, title="Only title", timestamp=None, upload_date=None)
        factory = make_factory(lambda opts, url, download: info)
        video = YTDLPClient(ydl_factory=factory).extract_video_info("url")
        self.assertEqual(video.caption, "Only title")
        self.assertIsNone(video.timestamp)
        self.assertIsNone(video.upload_date)

    def test_extract_channel_metadata(self):
        info = {
            "_type": "playlist",
            "id": "fabio_cristi",
            "uploader_id": "@fabio_cristi",
            "uploader": "Fabio Cristi",
            "description": "Channel description",
            "channel_follower_count": 1000,
            "playlist_count": 25,
            "webpage_url": "https://www.tiktok.com/@fabio_cristi",
            "entries": [],
        }
        factory = make_factory(lambda opts, url, download: info)
        channel = YTDLPClient(ydl_factory=factory).extract_channel_metadata(
            "https://www.tiktok.com/@fabio_cristi"
        )
        self.assertEqual(channel.username, "fabio_cristi")
        self.assertEqual(channel.display_name, "Fabio Cristi")
        self.assertEqual(channel.description, "Channel description")
        self.assertEqual(channel.follower_count, 1000)
        self.assertEqual(channel.video_count, 25)
        self.assertTrue(factory.created[0].opts["extract_flat"])

    def test_extract_channel_video_urls(self):
        info = {
            "entries": [
                {"id": "111", "url": "https://www.tiktok.com/@fabio_cristi/video/111"},
                {"id": "222", "url": "222"},
                {"id": "333"},
                "https://www.tiktok.com/@fabio_cristi/video/444",
            ]
        }
        factory = make_factory(lambda opts, url, download: info)
        urls = YTDLPClient(ydl_factory=factory).extract_channel_video_urls(
            "https://www.tiktok.com/@fabio_cristi"
        )
        self.assertEqual(
            urls,
            [
                "https://www.tiktok.com/@fabio_cristi/video/111",
                "https://www.tiktok.com/@fabio_cristi/video/222",
                "https://www.tiktok.com/@fabio_cristi/video/333",
                "https://www.tiktok.com/@fabio_cristi/video/444",
            ],
        )

    def test_download_options_and_outtmpl_escaping(self):
        info = sample_video_info()

        def handler(opts, url, download):
            if download:
                path = Path(opts["outtmpl"].replace("%%", "%"))
                path.write_bytes(b"data")
                return {"id": info["id"], "requested_downloads": [{"filepath": str(path)}]}
            return info

        factory = make_factory(handler)
        client = YTDLPClient(ydl_factory=factory)
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "100%_video.mp4"
            result = client.download_video(
                info["webpage_url"], target, progress_hooks=[lambda d: None], retries=4
            )
            self.assertEqual(result, target)
            opts = factory.created[-1].opts
            self.assertTrue(opts["continuedl"])
            self.assertEqual(opts["retries"], 4)
            self.assertEqual(opts["fragment_retries"], 4)
            self.assertIn("%%", opts["outtmpl"])
            self.assertEqual(len(opts["progress_hooks"]), 1)

    def test_error_classification(self):
        self.assertEqual(classify_error_message("This video is private"), "private")
        self.assertEqual(classify_error_message("Video has been deleted"), "deleted")
        self.assertEqual(classify_error_message("This video is unavailable"), "unavailable")
        self.assertEqual(
            classify_error_message("Sign in to confirm you are not a bot"), "inaccessible"
        )

    def test_private_video_raises_access_error(self):
        def handler(opts, url, download):
            raise DownloadError("This video is private")

        factory = make_factory(handler)
        client = YTDLPClient(ydl_factory=factory)
        with self.assertRaises(VideoAccessError) as ctx:
            client.extract_video_info("https://www.tiktok.com/@a/video/1")
        self.assertEqual(ctx.exception.reason, "private")


class DownloaderTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.media_dir = self.tmp / "media"
        self.archive_path = self.tmp / "data" / "download_archive.json"

    def tearDown(self):
        self._tmp.cleanup()

    def _make_downloader(self, handler, events=None, **kwargs):
        factory = make_factory(handler)
        client = YTDLPClient(ydl_factory=factory)
        downloader = TikTokDownloader(
            media_dir=self.media_dir,
            archive_path=self.archive_path,
            client=client,
            sleep_func=lambda _: None,
            event_callback=events.append if events is not None else None,
            **kwargs,
        )
        return downloader, factory

    @staticmethod
    def _download_success(path, info):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"video-content")
        return {"id": info["id"], "requested_downloads": [{"filepath": str(path)}]}

    def test_download_video_success_progress_archive_and_filename(self):
        info = sample_video_info()
        events: list[DownloadEvent] = []

        def handler(opts, url, download):
            if not download:
                return info
            path = Path(opts["outtmpl"].replace("%%", "%"))
            for hook in opts["progress_hooks"]:
                hook(
                    {
                        "status": "downloading",
                        "downloaded_bytes": 50,
                        "total_bytes": 100,
                        "speed": 2048.0,
                        "eta": 3.0,
                    }
                )
                hook({"status": "finished", "downloaded_bytes": 100, "total_bytes": 100})
            return self._download_success(path, info)

        downloader, _ = self._make_downloader(handler, events, max_retries=2)
        result = downloader.download_video(info["webpage_url"], channel="fabio_cristi")

        expected_path = (
            self.media_dir
            / "fabio_cristi"
            / "2026-12-15-18-32-41-topic-video-123456.mp4"
        )
        self.assertEqual(result.status, "completed")
        self.assertEqual(Path(result.filepath), expected_path)
        self.assertEqual(result.filename, expected_path.name)
        self.assertEqual(result.attempts, 1)
        self.assertEqual(result.channel, "fabio_cristi")
        self.assertTrue(expected_path.exists())
        self.assertTrue(downloader.archive.contains("123456"))

        event_types = [event.event_type for event in events]
        self.assertEqual(event_types[0], DownloadEventType.STARTED)
        self.assertIn(DownloadEventType.PROGRESS, event_types)
        self.assertEqual(event_types[-1], DownloadEventType.COMPLETED)

        progress_events = [
            event.progress for event in events if event.event_type == DownloadEventType.PROGRESS
        ]
        self.assertEqual(progress_events[0].percent, 50.0)
        self.assertEqual(progress_events[0].downloaded_bytes, 50)
        self.assertEqual(progress_events[0].total_bytes, 100)
        self.assertEqual(progress_events[0].speed, 2048.0)
        self.assertEqual(progress_events[0].filename, expected_path.name)
        self.assertEqual(downloader.last_progress.status, "finished")

        # Events are also exposed through the thread-safe queue.
        queued_types = []
        while not downloader.events.empty():
            queued_types.append(downloader.events.get_nowait().event_type)
        self.assertEqual(queued_types, event_types)

    def test_duplicate_is_skipped_without_downloading_again(self):
        info = sample_video_info()
        download_calls = []
        events: list[DownloadEvent] = []

        def handler(opts, url, download):
            if not download:
                return info
            download_calls.append(url)
            path = Path(opts["outtmpl"].replace("%%", "%"))
            return self._download_success(path, info)

        downloader, _ = self._make_downloader(handler, events)
        first = downloader.download_video(info["webpage_url"], channel="fabio_cristi")
        second = downloader.download_video(info["webpage_url"], channel="fabio_cristi")

        self.assertEqual(first.status, "completed")
        self.assertEqual(second.status, "skipped")
        self.assertEqual(second.reason, "already_downloaded")
        self.assertEqual(len(download_calls), 1)
        self.assertEqual(events[-1].event_type, DownloadEventType.SKIPPED)
        self.assertEqual(len(list((self.media_dir / "fabio_cristi").glob("*.mp4"))), 1)

    def test_existing_file_without_archive_is_skipped_and_archived(self):
        info = sample_video_info()
        existing_dir = self.media_dir / "fabio_cristi"
        existing_dir.mkdir(parents=True)
        existing_file = existing_dir / "2026-12-15-18-32-41-topic-video-123456.mp4"
        existing_file.write_bytes(b"already there")
        events: list[DownloadEvent] = []
        download_calls = []

        def handler(opts, url, download):
            if download:
                download_calls.append(url)
                path = Path(opts["outtmpl"].replace("%%", "%"))
                return self._download_success(path, info)
            return info

        downloader, _ = self._make_downloader(handler, events)
        result = downloader.download_video(info["webpage_url"], channel="fabio_cristi")

        self.assertEqual(result.status, "skipped")
        self.assertEqual(result.reason, "file_exists")
        self.assertEqual(Path(result.filepath), existing_file)
        self.assertEqual(download_calls, [])
        self.assertTrue(downloader.archive.contains("123456"))
        self.assertEqual(existing_file.read_bytes(), b"already there")

    def test_retry_handling_recovers_after_failures(self):
        info = sample_video_info()
        events: list[DownloadEvent] = []
        attempts = {"download": 0, "slept": []}

        def handler(opts, url, download):
            if not download:
                return info
            attempts["download"] += 1
            if attempts["download"] < 3:
                raise DownloadError("Temporary network timeout")
            path = Path(opts["outtmpl"].replace("%%", "%"))
            return self._download_success(path, info)

        factory = make_factory(handler)
        client = YTDLPClient(ydl_factory=factory)
        downloader = TikTokDownloader(
            media_dir=self.media_dir,
            archive_path=self.archive_path,
            client=client,
            max_retries=3,
            retry_delay=0.25,
            sleep_func=attempts["slept"].append,
            event_callback=events.append,
        )
        result = downloader.download_video(info["webpage_url"], channel="fabio_cristi")

        self.assertEqual(result.status, "completed")
        self.assertEqual(result.attempts, 3)
        self.assertEqual(attempts["download"], 3)
        self.assertEqual(attempts["slept"], [0.25, 0.25])
        retry_events = [
            event for event in events if event.event_type == DownloadEventType.RETRY
        ]
        self.assertEqual(len(retry_events), 2)
        self.assertTrue(downloader.archive.contains("123456"))
        for ydl in factory.created:
            if ydl.opts.get("progress_hooks"):
                self.assertTrue(ydl.opts["continuedl"])
                self.assertEqual(ydl.opts["retries"], 3)

    def test_retry_exhaustion_reports_failure(self):
        info = sample_video_info()
        events: list[DownloadEvent] = []

        def handler(opts, url, download):
            if not download:
                return info
            raise DownloadError("Temporary network timeout")

        downloader, _ = self._make_downloader(handler, events, max_retries=2)
        result = downloader.download_video(info["webpage_url"], channel="fabio_cristi")

        self.assertEqual(result.status, "failed")
        self.assertEqual(result.attempts, 3)
        self.assertIn("network timeout", result.error)
        self.assertFalse(downloader.archive.contains("123456"))
        self.assertEqual(events[-1].event_type, DownloadEventType.ERROR)

    def test_private_video_handled_gracefully_without_retry(self):
        info = sample_video_info(id="999", webpage_url="https://www.tiktok.com/@fabio_cristi/video/999")
        events: list[DownloadEvent] = []
        download_attempts = []

        def handler(opts, url, download):
            if not download:
                return info
            download_attempts.append(url)
            raise DownloadError("This video is private")

        downloader, _ = self._make_downloader(handler, events, max_retries=3)
        result = downloader.download_video(
            "https://www.tiktok.com/@fabio_cristi/video/999", channel="fabio_cristi"
        )

        self.assertEqual(result.status, "failed")
        self.assertEqual(result.reason, "private")
        self.assertEqual(result.attempts, 1)
        self.assertEqual(
            download_attempts, ["https://www.tiktok.com/@fabio_cristi/video/999"]
        )
        self.assertEqual(events[-1].event_type, DownloadEventType.ERROR)
        self.assertEqual(events[-1].reason, "private")
        self.assertFalse(downloader.archive.contains("999"))

    def test_unavailable_metadata_handled_gracefully(self):
        events: list[DownloadEvent] = []

        def handler(opts, url, download):
            raise DownloadError("Video unavailable")

        downloader, _ = self._make_downloader(handler, events, max_retries=3)
        result = downloader.download_video(
            "https://www.tiktok.com/@fabio_cristi/video/998", channel="fabio_cristi"
        )

        self.assertEqual(result.status, "failed")
        self.assertEqual(result.reason, "unavailable")
        self.assertEqual(events[-1].event_type, DownloadEventType.ERROR)
        self.assertFalse(downloader.archive.contains("998"))

    def test_download_channel_handles_unavailable_video_and_continues(self):
        good_info = sample_video_info(id="111", title="Good video", webpage_url="https://www.tiktok.com/@fabio_cristi/video/111")
        bad_info = sample_video_info(id="222", title="Bad video", webpage_url="https://www.tiktok.com/@fabio_cristi/video/222")
        channel_info = {
            "_type": "playlist",
            "uploader_id": "fabio_cristi",
            "uploader": "Fabio Cristi",
            "webpage_url": "https://www.tiktok.com/@fabio_cristi",
            "playlist_count": 2,
            "entries": [
                {"id": "111", "url": "https://www.tiktok.com/@fabio_cristi/video/111"},
                {"id": "222", "url": "https://www.tiktok.com/@fabio_cristi/video/222"},
            ],
        }
        events: list[DownloadEvent] = []

        def handler(opts, url, download):
            if url == "https://www.tiktok.com/@fabio_cristi":
                return channel_info
            if url.endswith("/111"):
                if not download:
                    return good_info
                path = Path(opts["outtmpl"].replace("%%", "%"))
                return self._download_success(path, good_info)
            if url.endswith("/222"):
                raise DownloadError("Video has been deleted")
            raise AssertionError(f"Unexpected url: {url}")

        downloader, _ = self._make_downloader(handler, events)
        result = downloader.download_channel("@fabio_cristi")

        self.assertIsInstance(result.channel, ChannelMetadata)
        self.assertEqual(result.channel.username, "fabio_cristi")
        self.assertIsNone(result.error)
        self.assertEqual(len(result.results), 2)
        self.assertEqual(result.results[0].status, "completed")
        self.assertEqual(result.results[1].status, "failed")
        self.assertEqual(result.results[1].reason, "deleted")
        self.assertTrue((self.media_dir / "fabio_cristi").is_dir())
        self.assertTrue(downloader.archive.contains("111"))
        self.assertFalse(downloader.archive.contains("222"))

        event_types = [event.event_type for event in events]
        self.assertEqual(event_types[0], DownloadEventType.CHANNEL_STARTED)
        self.assertEqual(event_types[-1], DownloadEventType.CHANNEL_COMPLETED)
        self.assertIn(DownloadEventType.ERROR, event_types)

    def test_channel_directory_is_channel_specific_and_sanitized(self):
        downloader, _ = self._make_downloader(
            lambda opts, url, download: sample_video_info()
        )
        self.assertEqual(
            downloader.channel_directory("@fabio_cristi"),
            self.media_dir / "fabio_cristi",
        )
        self.assertEqual(
            downloader.channel_directory("https://www.tiktok.com/@another.author"),
            self.media_dir / "another.author",
        )
        with self.assertRaises(ValueError):
            downloader.channel_directory("@bad/name")

    def test_invalid_channel_input_returns_error_result(self):
        events: list[DownloadEvent] = []
        downloader, _ = self._make_downloader(
            lambda opts, url, download: sample_video_info(), events
        )
        result = downloader.download_channel("@bad/name")
        self.assertIsNone(result.channel)
        self.assertEqual(result.results, [])
        self.assertIsNotNone(result.error)
        self.assertEqual(events[-1].event_type, DownloadEventType.ERROR)


if __name__ == "__main__":
    unittest.main()
