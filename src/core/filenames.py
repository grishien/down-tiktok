"""Filename generation and filesystem-safe sanitization."""

from __future__ import annotations

import re
import unicodedata
from datetime import datetime, timezone
from typing import Optional

from .models import VideoMetadata

_INVALID_CHARS = set('<>:"/\\|?*')
_WINDOWS_RESERVED_NAMES = {
    "CON",
    "PRN",
    "AUX",
    "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}

_STOPWORDS = {
    "a", "an", "the", "and", "or", "but", "if", "then", "of", "to", "in", "on",
    "at", "for", "with", "by", "from", "is", "are", "was", "were", "be", "been",
    "being", "this", "that", "these", "those", "it", "its", "as", "i", "you",
    "he", "she", "we", "they", "my", "your", "our", "me", "him", "her", "them",
    "so", "just", "about", "into", "over", "after", "before", "up", "down",
    "out", "off", "not", "no", "do", "does", "did", "have", "has", "had",
    "will", "would", "can", "could", "should", "im", "ive", "dont", "this",
    "what", "when", "where", "who", "how", "why", "all", "any", "some", "more",
}

MAX_TOPIC_WORDS = 5
MAX_TOPIC_LENGTH = 60
MAX_FILENAME_STEM_LENGTH = 120


def sanitize_component(value: object, max_length: Optional[int] = None) -> str:
    """Make a single filename component safe on Windows and other filesystems."""
    text = unicodedata.normalize("NFKC", "" if value is None else str(value))
    cleaned_chars = []
    for char in text:
        if char in _INVALID_CHARS or ord(char) < 32:
            cleaned_chars.append(" ")
        else:
            cleaned_chars.append(char)
    text = re.sub(r"\s+", " ", "".join(cleaned_chars)).strip(" .")
    if max_length is not None and len(text) > max_length:
        text = text[:max_length].rstrip(" .")
    if not text:
        return ""
    if text.upper().split(".")[0] in _WINDOWS_RESERVED_NAMES:
        text = f"_{text}"
    return text


def sanitize_filename(filename: str, max_length: int = 150) -> str:
    """Sanitize a full filename while preserving its extension."""
    name = filename.strip()
    stem, dot, ext = name.rpartition(".")
    if not dot:
        stem, ext = name, ""

    safe_stem = sanitize_component(stem)
    safe_ext = re.sub(r"[^A-Za-z0-9]", "", ext)
    if safe_ext:
        max_stem = max(1, max_length - len(safe_ext) - 1)
        if len(safe_stem) > max_stem:
            safe_stem = safe_stem[:max_stem].rstrip(" .")
        return f"{safe_stem}.{safe_ext}"
    return safe_stem


def format_publication_date(
    timestamp: Optional[float] = None,
    upload_date: Optional[str] = None,
) -> str:
    """Format the publication date as YYYY-MM-DD or YYYY-MM-DD-HH-MM-SS."""
    if timestamp is not None:
        dt = datetime.fromtimestamp(float(timestamp), tz=timezone.utc)
        return dt.strftime("%Y-%m-%d-%H-%M-%S")
    if upload_date:
        raw = str(upload_date).strip()
        for fmt in ("%Y%m%d", "%Y-%m-%d"):
            try:
                dt = datetime.strptime(raw, fmt)
                return dt.strftime("%Y-%m-%d")
            except ValueError:
                continue
    return "undated"


def generate_topic(title: str, caption: str = "") -> str:
    """Generate a short hyphenated topic from the first meaningful words."""
    source = title if title and title.strip() else caption
    if not source or not source.strip():
        return "video"
    source = unicodedata.normalize("NFKC", str(source))
    source = re.sub(r"https?://\S+", " ", source)
    tokens = re.findall(r"[^\W_]+", source, flags=re.UNICODE)
    lower_tokens = [token.lower() for token in tokens]
    meaningful = [
        token
        for token in lower_tokens
        if token not in _STOPWORDS and len(token) > 1
    ]
    selected = meaningful if len(meaningful) >= 2 else lower_tokens
    if not selected:
        return "video"
    words = selected[:MAX_TOPIC_WORDS]
    topic = "-".join(words)
    if len(topic) > MAX_TOPIC_LENGTH:
        topic = topic[:MAX_TOPIC_LENGTH].rstrip("-")
    topic = re.sub(r"-+", "-", topic).strip("-")
    return topic or "video"


def _sanitize_video_id(video_id: str) -> str:
    safe = re.sub(r"[^A-Za-z0-9_-]", "-", str(video_id or ""))
    safe = re.sub(r"-+", "-", safe).strip("-")
    return sanitize_component(safe, max_length=80) or "video"


def _sanitize_extension(ext: Optional[str]) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9]", "", str(ext or ""))
    return cleaned or "mp4"


def build_video_filename(video: VideoMetadata) -> str:
    """Build ``<DATE>-<TOPIC>-<VIDEO_ID>.<ext>`` for a video."""
    date_part = format_publication_date(video.timestamp, video.upload_date)
    topic = generate_topic(video.title, video.caption)
    video_id = _sanitize_video_id(video.id)
    extension = _sanitize_extension(video.ext)

    fixed_length = len(date_part) + len(video_id) + 2
    max_topic_len = max(1, MAX_FILENAME_STEM_LENGTH - fixed_length)
    if len(topic) > max_topic_len:
        topic = topic[:max_topic_len].rstrip("-") or "video"

    stem = sanitize_component(f"{date_part}-{topic}-{video_id}")
    return sanitize_filename(f"{stem}.{extension}", max_length=MAX_FILENAME_STEM_LENGTH + len(extension) + 1)
