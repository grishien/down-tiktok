"""CustomTkinter desktop UI."""

from .controller import (
    ChannelSummary,
    UIController,
    UIEvent,
    VideoRow,
    format_file_size,
    format_speed,
)
from .main_window import MainWindow
from .settings import DEFAULT_GEOMETRY, WindowSettings
from .video_player import EmbeddedVideoPlayer, VideoPlayerError

__all__ = [
    "ChannelSummary",
    "DEFAULT_GEOMETRY",
    "EmbeddedVideoPlayer",
    "MainWindow",
    "UIController",
    "UIEvent",
    "VideoPlayerError",
    "VideoRow",
    "WindowSettings",
    "format_file_size",
    "format_speed",
]
