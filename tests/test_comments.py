"""Tests for TikTok comment fetching and sidecar formatting."""

from __future__ import annotations

import unittest

from src.core import (
    CommentsError,
    TikTokComment,
    TikTokCommentsClient,
    format_comments_text,
)


class FakeResponse:
    def __init__(self, payload, status_code=200):
        self._payload = payload
        self.status_code = status_code

    def json(self):
        return self._payload


class FakeSession:
    def __init__(self, pages, status_code=200):
        self.pages = pages
        self.status_code = status_code
        self.calls = []

    def get(self, url, params=None, headers=None, timeout=None):
        self.calls.append({"url": url, "params": dict(params or {}), "headers": headers})
        cursor = str((params or {}).get("cursor", "0"))
        return FakeResponse(self.pages.get(cursor, {}), self.status_code)


class TikTokCommentsClientTests(unittest.TestCase):
    def test_fetches_paginated_comments_and_formats_text(self):
        pages = {
            "0": {
                "status_code": 0,
                "comments": [
                    {
                        "cid": "c1",
                        "text": "First comment",
                        "digg_count": 3,
                        "user": {"nickname": "Alice A.", "unique_id": "alice"},
                        "reply_comment": [
                            {
                                "cid": "r1",
                                "text": "A reply",
                                "digg_count": 0,
                                "user": {"nickname": "Bob"},
                            }
                        ],
                    }
                ],
                "cursor": 20,
                "has_more": 1,
            },
            "20": {
                "status_code": 0,
                "comments": [
                    {
                        "cid": "c2",
                        "text": "Second comment",
                        "digg_count": 0,
                        "user": {"nickname": "Carol C.", "unique_id": "carol"},
                    }
                ],
                "cursor": 40,
                "has_more": 0,
            },
        }
        session = FakeSession(pages)
        client = TikTokCommentsClient(session=session)
        comments = client.fetch_comments("123456")
        self.assertEqual(len(comments), 2)
        self.assertEqual(comments[0].author, "Alice A. (@alice)")
        self.assertEqual(comments[0].likes, 3)
        self.assertEqual(len(comments[0].replies), 1)
        self.assertEqual(comments[0].replies[0].author, "Bob")
        self.assertEqual(len(session.calls), 2)
        self.assertEqual(session.calls[0]["params"]["aweme_id"], "123456")
        self.assertEqual(session.calls[1]["params"]["cursor"], "20")
        text = format_comments_text(comments)
        self.assertEqual(
            text,
            "Alice A. (@alice) [3 likes]: First comment\n"
            "  Bob: A reply\n"
            "Carol C. (@carol): Second comment",
        )

    def test_rejects_invalid_video_id_and_api_errors(self):
        client = TikTokCommentsClient(session=FakeSession({}))
        with self.assertRaises(CommentsError):
            client.fetch_comments("not-an-id")
        page_client = TikTokCommentsClient(
            session=FakeSession(
                {"0": {"status_code": 10201, "status_msg": "Video not found"}}
            )
        )
        with self.assertRaises(CommentsError) as ctx:
            page_client.fetch_comments("123")
        self.assertIn("Video not found", str(ctx.exception))
        http_client = TikTokCommentsClient(
            session=FakeSession({}, status_code=500)
        )
        with self.assertRaises(CommentsError) as ctx:
            http_client.fetch_comments("123")
        self.assertIn("HTTP 500", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
