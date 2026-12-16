"""SQLite persistence for channels and video metadata."""

from __future__ import annotations

import os
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from .models import ChannelRecord, ChannelStats, DownloadStatus, ScanStatus, VideoRecord

DEFAULT_DB_PATH = Path("data") / "archive.db"

_SCHEMA = """
CREATE TABLE IF NOT EXISTS channels (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    username TEXT NOT NULL UNIQUE COLLATE NOCASE,
    display_name TEXT NOT NULL DEFAULT '',
    profile_url TEXT NOT NULL DEFAULT '',
    description TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT '',
    follower_count INTEGER,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    last_scan_at TEXT,
    last_scan_attempt_at TEXT,
    last_scan_status TEXT NOT NULL DEFAULT 'never',
    last_scan_error TEXT NOT NULL DEFAULT '',
    new_video_count INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS videos (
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

CREATE INDEX IF NOT EXISTS idx_videos_channel_id ON videos(channel_id);
CREATE INDEX IF NOT EXISTS idx_videos_filepath ON videos(filepath);
"""

_CHANNEL_UPDATABLE = {
    "username",
    "display_name",
    "profile_url",
    "description",
    "notes",
    "follower_count",
    "last_scan_at",
    "last_scan_attempt_at",
    "last_scan_status",
    "last_scan_error",
    "new_video_count",
}

_CHANNEL_MIGRATION_COLUMNS = {
    "notes": "TEXT NOT NULL DEFAULT ''",
    "last_scan_at": "TEXT",
    "last_scan_attempt_at": "TEXT",
    "last_scan_status": "TEXT NOT NULL DEFAULT 'never'",
    "last_scan_error": "TEXT NOT NULL DEFAULT ''",
    "new_video_count": "INTEGER NOT NULL DEFAULT 0",
}

_VIDEO_UPDATABLE = {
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
    "extension",
    "filesize",
    "download_status",
}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


class ArchiveDatabase:
    """SQLite index of channels and downloaded videos."""

    def __init__(self, path: str | os.PathLike[str] = DEFAULT_DB_PATH) -> None:
        self.path = Path(path)
        self._lock = threading.RLock()
        self._conn: Optional[sqlite3.Connection] = None
        self.initialize()

    @property
    def connection(self) -> sqlite3.Connection:
        if self._conn is None:
            raise RuntimeError("Database is closed")
        return self._conn

    def _open(self) -> sqlite3.Connection:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self.path), check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        return conn

    def initialize(self) -> None:
        """Create the database file and schema; recover from a corrupt file."""
        with self._lock:
            if self._conn is not None:
                return
            try:
                self._conn = self._open()
                self._conn.executescript(_SCHEMA)
                self._migrate_schema()
                self._conn.commit()
            except sqlite3.DatabaseError:
                if self._conn is not None:
                    self._conn.close()
                    self._conn = None
                if not self.path.exists():
                    raise
                backup = self.path.with_name(f"{self.path.name}.corrupt")
                os.replace(self.path, backup)
                self._conn = self._open()
                self._conn.executescript(_SCHEMA)
                self._migrate_schema()
                self._conn.commit()

    def _migrate_schema(self) -> None:
        """Add scan-state columns to databases created by earlier phases."""
        existing = {
            row["name"]
            for row in self.connection.execute("PRAGMA table_info(channels)").fetchall()
        }
        for column, definition in _CHANNEL_MIGRATION_COLUMNS.items():
            if column not in existing:
                self.connection.execute(
                    f"ALTER TABLE channels ADD COLUMN {column} {definition}"
                )

    def close(self) -> None:
        with self._lock:
            if self._conn is not None:
                self._conn.close()
                self._conn = None

    def __enter__(self) -> "ArchiveDatabase":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

    # ------------------------------------------------------------------
    # Channel CRUD
    # ------------------------------------------------------------------
    def create_channel(
        self,
        username: str,
        display_name: str = "",
        profile_url: str = "",
        description: str = "",
        notes: str = "",
        follower_count: Optional[int] = None,
    ) -> ChannelRecord:
        username = username.strip()
        if not username:
            raise ValueError("Channel username cannot be empty")
        now = _now()
        with self._lock, self.connection:
            cursor = self.connection.execute(
                """
                INSERT INTO channels
                    (username, display_name, profile_url, description, notes,
                     follower_count, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    username,
                    display_name,
                    profile_url,
                    description,
                    notes,
                    follower_count,
                    now,
                    now,
                ),
            )
            channel_id = cursor.lastrowid
        return ChannelRecord(
            id=channel_id,
            username=username,
            display_name=display_name,
            profile_url=profile_url,
            description=description,
            notes=notes,
            follower_count=follower_count,
            created_at=now,
            updated_at=now,
            last_scan_at=None,
            last_scan_attempt_at=None,
            last_scan_status=ScanStatus.NEVER.value,
            last_scan_error="",
            new_video_count=0,
        )

    def get_channel(self, channel_id: int) -> Optional[ChannelRecord]:
        with self._lock:
            row = self.connection.execute(
                "SELECT * FROM channels WHERE id = ?", (channel_id,)
            ).fetchone()
        return ChannelRecord.from_row(row) if row else None

    def get_channel_by_username(self, username: str) -> Optional[ChannelRecord]:
        with self._lock:
            row = self.connection.execute(
                "SELECT * FROM channels WHERE username = ? COLLATE NOCASE",
                (username.strip(),),
            ).fetchone()
        return ChannelRecord.from_row(row) if row else None

    def list_channels(self) -> list[ChannelRecord]:
        with self._lock:
            rows = self.connection.execute(
                "SELECT * FROM channels ORDER BY username COLLATE NOCASE"
            ).fetchall()
        return [ChannelRecord.from_row(row) for row in rows]

    def update_channel(self, channel_id: int, **fields: Any) -> Optional[ChannelRecord]:
        updates = {key: value for key, value in fields.items() if key in _CHANNEL_UPDATABLE}
        if not updates:
            return self.get_channel(channel_id)
        updates["updated_at"] = _now()
        assignments = ", ".join(f"{key} = ?" for key in updates)
        values = list(updates.values()) + [channel_id]
        with self._lock, self.connection:
            cursor = self.connection.execute(
                f"UPDATE channels SET {assignments} WHERE id = ?", values
            )
            if cursor.rowcount == 0:
                return None
        return self.get_channel(channel_id)

    def delete_channel(self, channel_id: int) -> bool:
        """Delete a channel row and its video rows. Media files are untouched."""
        with self._lock, self.connection:
            cursor = self.connection.execute(
                "DELETE FROM channels WHERE id = ?", (channel_id,)
            )
            return cursor.rowcount > 0

    # ------------------------------------------------------------------
    # Video CRUD
    # ------------------------------------------------------------------
    def create_video(
        self,
        video_id: str,
        channel_id: int,
        title: str = "",
        caption: str = "",
        upload_timestamp: Optional[float] = None,
        upload_date: Optional[str] = None,
        duration: Optional[float] = None,
        url: str = "",
        filename: str = "",
        filepath: str = "",
        extension: str = "",
        filesize: int = 0,
        download_status: str = DownloadStatus.DOWNLOADED.value,
    ) -> VideoRecord:
        video_id = str(video_id).strip()
        if not video_id:
            raise ValueError("Video ID cannot be empty")
        status = (
            download_status.value
            if isinstance(download_status, DownloadStatus)
            else str(download_status)
        )
        now = _now()
        with self._lock, self.connection:
            cursor = self.connection.execute(
                """
                INSERT INTO videos
                    (video_id, channel_id, title, caption, upload_timestamp,
                     upload_date, duration, url, filename, filepath, extension,
                     filesize, download_status, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    video_id,
                    channel_id,
                    title,
                    caption,
                    upload_timestamp,
                    upload_date,
                    duration,
                    url,
                    filename,
                    filepath,
                    extension,
                    int(filesize or 0),
                    status,
                    now,
                    now,
                ),
            )
            row_id = cursor.lastrowid
        return VideoRecord(
            id=row_id,
            video_id=video_id,
            channel_id=channel_id,
            title=title,
            caption=caption,
            upload_timestamp=upload_timestamp,
            upload_date=upload_date,
            duration=duration,
            url=url,
            filename=filename,
            filepath=filepath,
            extension=extension,
            filesize=int(filesize or 0),
            download_status=status,
            created_at=now,
            updated_at=now,
        )

    def get_video(self, video_id: str) -> Optional[VideoRecord]:
        with self._lock:
            row = self.connection.execute(
                "SELECT * FROM videos WHERE video_id = ?", (str(video_id),)
            ).fetchone()
        return VideoRecord.from_row(row) if row else None

    def list_videos(self, channel_id: Optional[int] = None) -> list[VideoRecord]:
        with self._lock:
            if channel_id is None:
                rows = self.connection.execute(
                    """
                    SELECT * FROM videos
                    ORDER BY COALESCE(upload_timestamp, 0) DESC, filename COLLATE NOCASE
                    """
                ).fetchall()
            else:
                rows = self.connection.execute(
                    """
                    SELECT * FROM videos
                    WHERE channel_id = ?
                    ORDER BY COALESCE(upload_timestamp, 0) DESC, filename COLLATE NOCASE
                    """,
                    (channel_id,),
                ).fetchall()
        return [VideoRecord.from_row(row) for row in rows]

    def update_video(self, video_id: str, **fields: Any) -> Optional[VideoRecord]:
        updates = {key: value for key, value in fields.items() if key in _VIDEO_UPDATABLE}
        if not updates:
            return self.get_video(video_id)
        if "download_status" in updates and isinstance(
            updates["download_status"], DownloadStatus
        ):
            updates["download_status"] = updates["download_status"].value
        updates["updated_at"] = _now()
        assignments = ", ".join(f"{key} = ?" for key in updates)
        values = list(updates.values()) + [str(video_id)]
        with self._lock, self.connection:
            cursor = self.connection.execute(
                f"UPDATE videos SET {assignments} WHERE video_id = ?", values
            )
            if cursor.rowcount == 0:
                return None
        return self.get_video(video_id)

    def delete_video(self, video_id: str) -> bool:
        """Delete a video row. The media file is untouched."""
        with self._lock, self.connection:
            cursor = self.connection.execute(
                "DELETE FROM videos WHERE video_id = ?", (str(video_id),)
            )
            return cursor.rowcount > 0

    # ------------------------------------------------------------------
    # Statistics
    # ------------------------------------------------------------------
    def get_channel_stats(self, channel_id: int) -> Optional[ChannelStats]:
        with self._lock:
            row = self.connection.execute(
                """
                SELECT c.id AS channel_id, c.username,
                       COUNT(v.id) AS video_count,
                       COALESCE(SUM(v.filesize), 0) AS total_size
                FROM channels c
                LEFT JOIN videos v ON v.channel_id = c.id
                WHERE c.id = ?
                GROUP BY c.id
                """,
                (channel_id,),
            ).fetchone()
        return self._row_to_stats(row) if row else None

    def get_all_channel_stats(self) -> list[ChannelStats]:
        with self._lock:
            rows = self.connection.execute(
                """
                SELECT c.id AS channel_id, c.username,
                       COUNT(v.id) AS video_count,
                       COALESCE(SUM(v.filesize), 0) AS total_size
                FROM channels c
                LEFT JOIN videos v ON v.channel_id = c.id
                GROUP BY c.id
                ORDER BY c.username COLLATE NOCASE
                """
            ).fetchall()
        return [self._row_to_stats(row) for row in rows]

    @staticmethod
    def _row_to_stats(row: sqlite3.Row) -> ChannelStats:
        return ChannelStats(
            channel_id=row["channel_id"],
            username=row["username"],
            video_count=int(row["video_count"]),
            total_size=int(row["total_size"]),
        )
