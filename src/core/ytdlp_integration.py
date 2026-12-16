"""yt-dlp integration for metadata extraction and video downloading."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Callable, Optional

import yt_dlp

from .errors import DownloadFailedError, VideoAccessError
from .models import ChannelMetadata, ChannelScan, VideoMetadata
from .urls import TIKTOK_PROFILE_BASE, extract_username

Logger = Any

_VIDEO_ID_IN_URL_RE = re.compile(r"/video/([^/?#]+)")


def classify_error_message(message: str) -> str:
    """Classify a yt-dlp error message into an access failure reason."""
    text = (message or "").lower()
    if "private" in text:
        return "private"
    if (
        "deleted" in text
        or "has been removed" in text
        or "video not found" in text
        or "status code 404" in text
        or "404" in text
    ):
        return "deleted"
    if any(
        keyword in text
        for keyword in (
            "login",
            "log in",
            "sign in",
            "registered users",
            "cookies",
            "captcha",
            "age-restricted",
            "age restricted",
            "restricted",
            "geo",
            "not available in your country",
            "region",
            "blocked",
            "403",
            "429",
            "rate limit",
            "access denied",
            "inaccessible",
            "unexpected response from webpage request",
            "impersonate",
        )
    ):
        return "inaccessible"
    if (
        "unavailable" in text
        or "not available" in text
        or "does not exist" in text
        or "removed" in text
        or "gone" in text
    ):
        return "unavailable"
    return "unavailable"


def friendly_access_error_message(reason: str, detail: str = "") -> str:
    """Return a clear, user-facing message for common TikTok restrictions."""
    text = (detail or "").lower()
    if reason == "private":
        return "This TikTok video is private and cannot be downloaded."
    if reason == "deleted":
        return "This TikTok video was deleted or no longer exists on TikTok."
    if reason == "unavailable":
        return "This TikTok video is unavailable. It may have been removed or restricted."
    if reason == "inaccessible":
        if any(
            keyword in text
            for keyword in ("429", "rate limit", "rate-limit", "too many requests")
        ):
            return (
                "TikTok is rate-limiting requests (HTTP 429). "
                "Wait a few minutes and try again."
            )
        if any(
            keyword in text
            for keyword in ("geo", "country", "region")
        ):
            return "This TikTok content is not available in your region."
        if any(
            keyword in text
            for keyword in (
                "login",
                "log in",
                "sign in",
                "registered users",
                "cookies",
                "captcha",
                "age-restricted",
                "age restricted",
                "not a bot",
            )
        ):
            return (
                "TikTok requires sign-in or verification for this content. "
                "Add cookies to yt-dlp or try again later."
            )
        if any(
            keyword in text
            for keyword in (
                "unexpected response from webpage request",
                "impersonate",
            )
        ):
            return (
                "TikTok blocked the request with a browser verification challenge. "
                "Make sure the curl-cffi package is installed for yt-dlp and try again."
            )
        return (
            "TikTok denied access to this content. It may be restricted, "
            "blocked, or temporarily unavailable."
        )
    if detail:
        return f"TikTok access failed: {detail}"
    return "TikTok access failed."


def _wrap_ytdlp_error(exc: Exception) -> Exception:
    if isinstance(exc, (VideoAccessError, DownloadFailedError)):
        return exc
    message = str(exc)
    reason = classify_error_message(message)
    access_keywords = (
        "private",
        "deleted",
        "has been removed",
        "video not found",
        "not available",
        "unavailable",
        "404",
        "login",
        "log in",
        "sign in",
        "registered users",
        "cookies",
        "captcha",
        "age",
        "restricted",
        "geo",
        "country",
        "region",
        "blocked",
        "403",
        "429",
        "rate limit",
        "access denied",
        "inaccessible",
        "unexpected response from webpage request",
        "impersonate",
    )
    if any(keyword in message.lower() for keyword in access_keywords):
        return VideoAccessError(reason, friendly_access_error_message(reason, message))
    return DownloadFailedError(message)


def _first_present(info: dict[str, Any], *keys: str) -> Any:
    for key in keys:
        value = info.get(key)
        if value is not None and value != "":
            return value
    return None


def _normalize_optional_int(value: Any) -> Optional[int]:
    if value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


class YTDLPClient:
    """Thin wrapper around ``yt_dlp.YoutubeDL`` used by the download engine."""

    def __init__(self, ydl_factory: Optional[Callable[[dict[str, Any]], Any]] = None) -> None:
        self._ydl_factory = ydl_factory or yt_dlp.YoutubeDL

    def _base_options(self) -> dict[str, Any]:
        return {
            "quiet": True,
            "no_warnings": True,
            "skip_download": True,
        }

    def extract_video_info(self, url: str) -> VideoMetadata:
        opts = self._base_options()
        opts["noplaylist"] = True
        try:
            with self._ydl_factory(opts) as ydl:
                info = ydl.extract_info(url, download=False)
        except Exception as exc:
            raise _wrap_ytdlp_error(exc) from exc
        if not isinstance(info, dict):
            raise DownloadFailedError(f"No metadata returned for {url}")
        return self._map_video_info(info, url)

    def extract_channel_metadata(self, profile_url: str) -> ChannelMetadata:
        opts = self._base_options()
        opts["extract_flat"] = True
        try:
            with self._ydl_factory(opts) as ydl:
                info = ydl.extract_info(profile_url, download=False)
        except Exception as exc:
            raise _wrap_ytdlp_error(exc) from exc
        if not isinstance(info, dict):
            raise DownloadFailedError(f"No channel metadata returned for {profile_url}")
        return self._map_channel_info(info, profile_url)

    def extract_channel_video_urls(self, profile_url: str) -> list[str]:
        opts = self._base_options()
        opts["extract_flat"] = True
        try:
            with self._ydl_factory(opts) as ydl:
                info = ydl.extract_info(profile_url, download=False)
        except Exception as exc:
            raise _wrap_ytdlp_error(exc) from exc
        if not isinstance(info, dict):
            return []

        fallback_username = None
        try:
            fallback_username = extract_username(profile_url)
        except ValueError:
            fallback_username = _first_present(info, "uploader_id", "unique_id", "id")

        entries = info.get("entries") or []
        if not isinstance(entries, list):
            entries = list(entries)

        urls: list[str] = []
        seen: set[str] = set()
        for entry in entries:
            if isinstance(entry, str):
                candidate = entry
            elif isinstance(entry, dict):
                candidate = _first_present(entry, "webpage_url", "url")
                if not candidate or not str(candidate).startswith("http"):
                    video_id = _first_present(entry, "id")
                    username = (
                        _first_present(entry, "uploader_id", "channel", "uploader")
                        or fallback_username
                    )
                    if video_id and username:
                        username = str(username).lstrip("@")
                        candidate = (
                            f"{TIKTOK_PROFILE_BASE}/@{username}/video/{video_id}"
                        )
            else:
                candidate = None
            if candidate and candidate not in seen:
                seen.add(candidate)
                urls.append(str(candidate))
        return urls

    def scan_channel_videos(self, profile_url: str) -> ChannelScan:
        """Scan a channel's available videos without downloading any video data."""
        opts = self._base_options()
        opts["extract_flat"] = True
        try:
            with self._ydl_factory(opts) as ydl:
                info = ydl.extract_info(profile_url, download=False)
        except Exception as exc:
            raise _wrap_ytdlp_error(exc) from exc
        if not isinstance(info, dict):
            raise DownloadFailedError(f"No channel metadata returned for {profile_url}")
        return self._map_channel_scan(info, profile_url)

    def _map_channel_scan(self, info: dict[str, Any], profile_url: str) -> ChannelScan:
        try:
            fallback_username = extract_username(profile_url)
        except ValueError:
            fallback_username = _first_present(info, "uploader_id", "unique_id", "id")
        username = (
            _first_present(info, "uploader_id", "unique_id", "channel_id", "id")
            or fallback_username
            or "unknown"
        )
        username = str(username).lstrip("@")
        declared_count = _normalize_optional_int(
            _first_present(info, "playlist_count", "video_count")
        )

        raw_entries = info.get("entries")
        if raw_entries is None:
            entries: list[Any] = []
        elif isinstance(raw_entries, list):
            entries = raw_entries
        else:
            try:
                entries = list(raw_entries)
            except Exception as exc:
                return ChannelScan(
                    username=username,
                    profile_url=profile_url,
                    declared_video_count=declared_count,
                    complete=False,
                    error=f"Incomplete channel scan: {exc}",
                )

        video_ids: list[str] = []
        video_urls: dict[str, str] = {}
        unparseable = 0
        for entry in entries:
            video_id: Optional[str] = None
            candidate_url: Optional[str] = None
            entry_username: Optional[str] = None
            if isinstance(entry, str):
                text = entry.strip()
                if text.startswith("http"):
                    candidate_url = text
                    match = _VIDEO_ID_IN_URL_RE.search(text)
                    if match:
                        video_id = match.group(1)
                elif text:
                    video_id = text
            elif isinstance(entry, dict):
                raw_id = _first_present(entry, "id")
                if raw_id is not None:
                    video_id = str(raw_id)
                candidate = _first_present(entry, "webpage_url", "url")
                if isinstance(candidate, str) and candidate.startswith("http"):
                    candidate_url = candidate
                    if not video_id:
                        match = _VIDEO_ID_IN_URL_RE.search(candidate)
                        if match:
                            video_id = match.group(1)
                elif candidate is not None and not video_id:
                    text = str(candidate)
                    match = _VIDEO_ID_IN_URL_RE.search(text)
                    video_id = match.group(1) if match else text
                raw_username = _first_present(
                    entry, "uploader_id", "channel", "uploader"
                )
                if raw_username:
                    entry_username = str(raw_username).lstrip("@")

            if not video_id:
                unparseable += 1
                continue
            if not candidate_url:
                url_username = entry_username or username
                candidate_url = (
                    f"{TIKTOK_PROFILE_BASE}/@{url_username}/video/{video_id}"
                )
            if video_id not in video_urls:
                video_ids.append(video_id)
                video_urls[video_id] = candidate_url

        complete = True
        error: Optional[str] = None
        if unparseable:
            complete = False
            error = f"Incomplete channel scan: {unparseable} entries could not be read"
        elif declared_count is not None and len(video_ids) < declared_count:
            complete = False
            error = (
                "Incomplete channel scan: retrieved "
                f"{len(video_ids)} of {declared_count} videos"
            )
        return ChannelScan(
            username=username,
            profile_url=profile_url,
            video_ids=video_ids,
            video_urls=video_urls,
            declared_video_count=declared_count,
            complete=complete,
            error=error,
        )

    def download_video(
        self,
        url: str,
        output_path: str | Path,
        progress_hooks: Optional[list[Callable[[dict[str, Any]], None]]] = None,
        retries: int = 3,
        socket_timeout: int = 30,
    ) -> Path:
        target = Path(output_path)
        target.parent.mkdir(parents=True, exist_ok=True)
        retries = max(0, int(retries))
        opts: dict[str, Any] = {
            "quiet": True,
            "no_warnings": True,
            "noplaylist": True,
            "outtmpl": str(target).replace("%", "%%"),
            "continuedl": True,
            "nopart": False,
            "overwrites": False,
            "retries": retries,
            "fragment_retries": retries,
            "file_access_retries": max(1, retries),
            "socket_timeout": socket_timeout,
            "progress_hooks": list(progress_hooks or []),
        }
        try:
            with self._ydl_factory(opts) as ydl:
                info = ydl.extract_info(url, download=True)
        except Exception as exc:
            raise _wrap_ytdlp_error(exc) from exc
        return self._resolve_downloaded_path(info, target)

    @staticmethod
    def _resolve_downloaded_path(info: Any, target: Path) -> Path:
        candidates: list[Path] = []
        if isinstance(info, dict):
            requested = info.get("requested_downloads")
            if isinstance(requested, list) and requested:
                first = requested[0]
                if isinstance(first, dict) and first.get("filepath"):
                    candidates.append(Path(first["filepath"]))
            for key in ("filepath", "_filename"):
                value = info.get(key)
                if value:
                    candidates.append(Path(value))
        candidates.append(target)
        for candidate in candidates:
            if candidate.exists():
                return candidate
        matches = sorted(target.parent.glob(f"{target.stem}.*"))
        for match in matches:
            if match.exists() and match.suffix.lower() != ".part":
                return match
        raise DownloadFailedError(f"Downloaded file not found for {target}")

    def _map_video_info(self, info: dict[str, Any], fallback_url: str) -> VideoMetadata:
        video_id = _first_present(info, "id")
        if not video_id:
            raise DownloadFailedError(f"Video metadata is missing an ID for {fallback_url}")
        caption = _first_present(info, "description", "caption") or ""
        title = _first_present(info, "title") or caption
        caption = caption or title
        timestamp = info.get("timestamp")
        if timestamp is None:
            timestamp = info.get("release_timestamp")
        upload_date = info.get("upload_date")
        duration = info.get("duration")
        webpage_url = _first_present(info, "webpage_url", "original_url") or fallback_url
        ext = _first_present(info, "ext") or "mp4"
        return VideoMetadata(
            id=str(video_id),
            title=str(title or ""),
            caption=str(caption or ""),
            timestamp=float(timestamp) if timestamp is not None else None,
            upload_date=str(upload_date) if upload_date else None,
            duration=float(duration) if duration is not None else None,
            url=str(webpage_url),
            ext=str(ext),
        )

    def _map_channel_info(self, info: dict[str, Any], profile_url: str) -> ChannelMetadata:
        entries = info.get("entries")
        if entries is not None and not isinstance(entries, list):
            entries = list(entries)

        username = _first_present(
            info, "uploader_id", "unique_id", "channel_id", "id"
        )
        if not username:
            try:
                username = extract_username(profile_url)
            except ValueError:
                username = "unknown"
        username = str(username).lstrip("@")

        display_name = _first_present(info, "uploader", "channel", "title") or username
        description = _first_present(info, "description") or ""
        follower_count = _normalize_optional_int(
            _first_present(info, "channel_follower_count", "followers")
        )
        video_count = _normalize_optional_int(
            _first_present(info, "playlist_count", "video_count")
        )
        if video_count is None and entries is not None:
            video_count = len(entries)
        url = _first_present(info, "webpage_url", "uploader_url") or profile_url
        return ChannelMetadata(
            username=username,
            url=str(url),
            display_name=str(display_name),
            description=str(description),
            follower_count=follower_count,
            video_count=video_count,
        )
