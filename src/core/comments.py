"""TikTok comment fetching and sidecar text formatting."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Optional


class CommentsError(RuntimeError):
    """Raised when comments cannot be fetched from TikTok."""


@dataclass
class TikTokComment:
    comment_id: str
    author: str
    text: str
    likes: int = 0
    replies: list["TikTokComment"] = field(default_factory=list)


def format_comments_text(comments: list[TikTokComment]) -> str:
    """Format comments and replies into a readable UTF-8 text block."""
    lines: list[str] = []

    def add(comment: TikTokComment, depth: int = 0) -> None:
        indent = "  " * depth
        likes = f" [{comment.likes} likes]" if comment.likes else ""
        text = " ".join(comment.text.split())
        lines.append(f"{indent}{comment.author}{likes}: {text}")
        for reply in comment.replies:
            add(reply, depth + 1)

    for comment in comments:
        add(comment)
    return "\n".join(lines)


class TikTokCommentsClient:
    """Fetches paginated top-level comments from TikTok's web comment API."""

    API_URL = "https://www.tiktok.com/api/comment/list/"

    def __init__(
        self,
        session: Optional[Any] = None,
        max_pages: int = 50,
        page_size: int = 20,
        timeout: float = 20.0,
    ) -> None:
        self._session = session
        self.max_pages = max(1, int(max_pages))
        self.page_size = max(1, int(page_size))
        self.timeout = timeout

    def _request_json(
        self, params: dict[str, str], headers: dict[str, str]
    ) -> dict[str, Any]:
        if self._session is not None:
            response = self._session.get(
                self.API_URL,
                params=params,
                headers=headers,
                timeout=self.timeout,
            )
        else:
            try:
                from curl_cffi import requests as cffi_requests
            except ImportError as exc:
                raise CommentsError(
                    "The curl-cffi package is required to fetch TikTok comments."
                ) from exc
            response = cffi_requests.get(
                self.API_URL,
                params=params,
                headers=headers,
                impersonate="chrome",
                timeout=self.timeout,
            )
        status = getattr(response, "status_code", 0)
        if status != 200:
            raise CommentsError(
                f"TikTok comment request failed (HTTP {status})."
            )
        try:
            data = response.json()
        except Exception as exc:
            raise CommentsError(f"Invalid comments response: {exc}") from exc
        if not isinstance(data, dict):
            raise CommentsError("TikTok returned an unexpected comments payload.")
        return data

    @staticmethod
    def _parse_comment(item: dict[str, Any]) -> Optional[TikTokComment]:
        text = item.get("text")
        if not isinstance(text, str) or not text.strip():
            return None
        user = item.get("user")
        if not isinstance(user, dict):
            user = {}
        nickname = str(user.get("nickname") or "").strip()
        unique_id = str(user.get("unique_id") or "").strip().lstrip("@")
        if (
            nickname
            and unique_id
            and unique_id.lower() != nickname.lower()
            and f"@{unique_id.lower()}" not in nickname.lower()
        ):
            author = f"{nickname} (@{unique_id})"
        elif nickname:
            author = nickname
        elif unique_id:
            author = f"@{unique_id}"
        else:
            author = "Unknown"
        try:
            likes = int(item.get("digg_count") or 0)
        except (TypeError, ValueError):
            likes = 0
        replies: list[TikTokComment] = []
        raw_replies = item.get("reply_comment")
        if isinstance(raw_replies, list):
            for raw_reply in raw_replies:
                if isinstance(raw_reply, dict):
                    parsed = TikTokCommentsClient._parse_comment(raw_reply)
                    if parsed is not None:
                        replies.append(parsed)
        return TikTokComment(
            comment_id=str(item.get("cid") or ""),
            author=author,
            text=text.strip(),
            likes=likes,
            replies=replies,
        )

    def fetch_comments(self, video_id: str) -> list[TikTokComment]:
        video_id = str(video_id or "").strip()
        if not video_id.isdigit():
            raise CommentsError(
                f"Cannot determine a valid TikTok video ID: {video_id or '—'}"
            )
        headers = {
            "Accept": "application/json, text/plain, */*",
            "Referer": f"https://www.tiktok.com/video/{video_id}",
        }
        cursor = 0
        comments: list[TikTokComment] = []
        seen: set[str] = set()
        for _page in range(self.max_pages):
            data = self._request_json(
                {
                    "aweme_id": video_id,
                    "cursor": str(cursor),
                    "count": str(self.page_size),
                    "aid": "1988",
                },
                headers,
            )
            status_code = data.get("status_code")
            if status_code not in (0, None):
                message = data.get("status_msg") or f"status {status_code}"
                raise CommentsError(f"TikTok comments request failed: {message}")
            raw_comments = data.get("comments") or []
            if isinstance(raw_comments, list):
                for item in raw_comments:
                    if not isinstance(item, dict):
                        continue
                    comment = self._parse_comment(item)
                    if comment is None:
                        continue
                    if comment.comment_id:
                        if comment.comment_id in seen:
                            continue
                        seen.add(comment.comment_id)
                    comments.append(comment)
            has_more = bool(data.get("has_more"))
            try:
                next_cursor = int(data.get("cursor"))
            except (TypeError, ValueError):
                next_cursor = cursor
            if not has_more or next_cursor == cursor or not raw_comments:
                break
            cursor = next_cursor
        return comments
