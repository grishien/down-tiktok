"""TikTok Archive desktop application entry point."""

from __future__ import annotations

from pathlib import Path
from typing import Optional

import customtkinter as ctk

from src.core import ArchiveSynchronizer, YTDLPClient
from src.database import ArchiveManager
from src.ui import MainWindow, UIController, WindowSettings

PROJECT_ROOT = Path(__file__).resolve().parent


def create_application(
    base_dir: Optional[Path] = None,
    client: Optional[YTDLPClient] = None,
) -> MainWindow:
    """Create the archive manager controller and main window."""
    root = Path(base_dir) if base_dir is not None else PROJECT_ROOT
    manager = ArchiveManager(
        db_path=root / "data" / "archive.db",
        media_dir=root / "media",
    )
    controller = UIController(
        manager=manager,
        synchronizer=ArchiveSynchronizer(manager, client=client),
    )
    settings = WindowSettings(root / "data" / "ui_settings.json")
    return MainWindow(controller=controller, settings=settings)


def main() -> None:
    ctk.set_appearance_mode("System")
    window = create_application()
    window.start()
    window.mainloop()


if __name__ == "__main__":
    main()
