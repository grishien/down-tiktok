"""TikTok profile URL normalization helpers."""

from __future__ import annotations

import re
from urllib.parse import urlparse

TIKTOK_PROFILE_BASE = "https://www.tiktok.com"

_USERNAME_RE = re.compile(r"^[A-Za-z0-9._]+$")
_VIDEO_USERNAME_RE = re.compile(r"/@([A-Za-z0-9._]+)")


def _validate_username(username: str) -> str:
    username = username.strip()
    if username.startswith("@"):
        username = username[1:]
    if not username or not _USERNAME_RE.match(username):
        raise ValueError(f"Invalid TikTok username: {username!r}")
    return username


def extract_username(value: str) -> str:
    """Extract a TikTok username from ``@username`` or a TikTok URL."""
    if not isinstance(value, str):
        raise ValueError("TikTok username or URL must be a string")
    text = value.strip()
    if not text:
        raise ValueError("TikTok username or URL cannot be empty")

    if "/" not in text and "tiktok.com" not in text.lower():
        return _validate_username(text)

    candidate = text if "://" in text else f"https://{text}"
    parsed = urlparse(candidate)
    host = (parsed.hostname or "").lower()
    if host != "tiktok.com" and not host.endswith(".tiktok.com"):
        raise ValueError(f"Not a TikTok URL: {value!r}")

    segments = [segment for segment in parsed.path.split("/") if segment]
    if not segments or not segments[0].startswith("@"):
        raise ValueError(f"TikTok URL does not contain a profile username: {value!r}")
    return _validate_username(segments[0])


def normalize_profile_url(value: str) -> str:
    """Return the canonical TikTok profile URL for ``@username`` or a URL."""
    username = extract_username(value)
    return f"{TIKTOK_PROFILE_BASE}/@{username}"


def extract_username_from_url(url: str) -> str | None:
    """Best-effort username extraction from a URL, returning ``None`` if absent."""
    if not isinstance(url, str):
        return None
    match = _VIDEO_USERNAME_RE.search(url)
    if not match:
        return None
    try:
        return _validate_username(match.group(1))
    except ValueError:
        return None
