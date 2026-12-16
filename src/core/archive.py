"""Simple download archive used to prevent duplicate downloads by video ID."""

from __future__ import annotations

import json
import os
import threading
from pathlib import Path
from typing import Iterable


class DownloadArchive:
    """Persist downloaded video IDs in a small JSON file."""

    def __init__(self, path: str | os.PathLike[str]) -> None:
        self.path = Path(path)
        self._lock = threading.RLock()
        self._ids: set[str] = set()
        self.load()

    def load(self) -> None:
        with self._lock:
            if not self.path.exists():
                self._ids = set()
                return
            try:
                data = json.loads(self.path.read_text(encoding="utf-8"))
            except (OSError, ValueError, TypeError):
                self._ids = set()
                return
            if isinstance(data, dict):
                raw_ids = data.get("video_ids", [])
            elif isinstance(data, list):
                raw_ids = data
            else:
                raw_ids = []
            self._ids = {str(item) for item in raw_ids if item is not None}

    def save(self) -> None:
        with self._lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            temp_path = self.path.with_name(f"{self.path.name}.tmp")
            payload = {"video_ids": sorted(self._ids)}
            temp_path.write_text(
                json.dumps(payload, indent=2, ensure_ascii=False),
                encoding="utf-8",
            )
            os.replace(temp_path, self.path)

    def contains(self, video_id: str) -> bool:
        with self._lock:
            return str(video_id) in self._ids

    def add(self, video_id: str) -> bool:
        """Add a video ID; return True if it was not already present."""
        with self._lock:
            key = str(video_id)
            if not key or key in self._ids:
                return False
            self._ids.add(key)
            self.save()
            return True

    def remove(self, video_id: str) -> bool:
        """Remove a video ID; return True if it was present."""
        with self._lock:
            key = str(video_id)
            if key not in self._ids:
                return False
            self._ids.discard(key)
            self.save()
            return True

    def update(self, video_ids: Iterable[str]) -> int:
        with self._lock:
            added = 0
            for video_id in video_ids:
                key = str(video_id)
                if key and key not in self._ids:
                    self._ids.add(key)
                    added += 1
            if added:
                self.save()
            return added

    @property
    def video_ids(self) -> set[str]:
        with self._lock:
            return set(self._ids)
