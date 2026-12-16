"""Persisted desktop window settings."""

from __future__ import annotations

import json
import os
from pathlib import Path

DEFAULT_GEOMETRY = "1100x720"
DEFAULT_SETTINGS_PATH = Path("data") / "ui_settings.json"


class WindowSettings:
    """Small JSON-backed store for window geometry and view preferences."""

    def __init__(self, path: str | os.PathLike[str] = DEFAULT_SETTINGS_PATH) -> None:
        self.path = Path(path)
        self.geometry = DEFAULT_GEOMETRY
        self.sort_desc = True
        self.load()

    def load(self) -> None:
        if not self.path.exists():
            return
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError):
            return
        if not isinstance(data, dict):
            return
        geometry = data.get("geometry")
        if isinstance(geometry, str) and geometry.strip():
            self.geometry = geometry.strip()
        sort_desc = data.get("sort_desc")
        if isinstance(sort_desc, bool):
            self.sort_desc = sort_desc

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = {"geometry": self.geometry, "sort_desc": self.sort_desc}
        temp_path = self.path.with_name(f"{self.path.name}.tmp")
        temp_path.write_text(
            json.dumps(payload, indent=2, ensure_ascii=False),
            encoding="utf-8",
        )
        os.replace(temp_path, self.path)
