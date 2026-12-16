"""Embedded VLC video playback for the desktop UI."""

from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path
from typing import Optional

_vlc_module = None
_dll_directory_handles: list = []


class VideoPlayerError(RuntimeError):
    """Raised when VLC is unavailable or a video cannot be played."""


def _candidate_vlc_directories() -> list[Path]:
    project_root = Path(__file__).resolve().parents[2]
    candidates: list[Path] = []
    env_home = os.environ.get("VLC_HOME")
    if env_home:
        candidates.append(Path(env_home))
    candidates.append(project_root / "vlc")
    for env_name in ("ProgramFiles", "ProgramFiles(x86)"):
        base = os.environ.get(env_name)
        if base:
            candidates.append(Path(base) / "VideoLAN" / "VLC")
            candidates.append(Path(base) / "VideoLan" / "VLC")
    local_app_data = os.environ.get("LOCALAPPDATA")
    if local_app_data:
        candidates.append(
            Path(local_app_data) / "Programs" / "VideoLAN" / "VLC"
        )
        candidates.append(Path(local_app_data) / "VideoLAN" / "VLC")
    drive = os.environ.get("HOMEDRIVE")
    if drive:
        candidates.append(Path(f"{drive}\\VLC"))
    executable = shutil.which("vlc") or shutil.which("vlc.exe")
    if executable:
        candidates.append(Path(executable).parent)
    return candidates


def _configure_vlc_path() -> None:
    """Point python-vlc at a local VLC installation when needed."""
    if os.environ.get("PYTHON_VLC_LIB_PATH"):
        return
    for directory in _candidate_vlc_directories():
        library = directory / "libvlc.dll"
        if not library.is_file():
            continue
        plugins = directory / "plugins"
        os.environ["PYTHON_VLC_LIB_PATH"] = str(library)
        if plugins.is_dir():
            os.environ["PYTHON_VLC_MODULE_PATH"] = str(plugins)
        if sys.platform.startswith("win") and hasattr(os, "add_dll_directory"):
            try:
                _dll_directory_handles.append(
                    os.add_dll_directory(str(directory))
                )
            except OSError:
                pass
        return


def _load_vlc():
    global _vlc_module
    if _vlc_module is not None:
        return _vlc_module
    _configure_vlc_path()
    try:
        import vlc  # type: ignore[import-not-found]
    except Exception as exc:  # pragma: no cover - depends on local VLC install
        raise VideoPlayerError(
            "Video playback requires VLC and the python-vlc package. "
            "Install VLC media player and run: pip install python-vlc"
        ) from exc
    _vlc_module = vlc
    return vlc


def format_playback_time(milliseconds: Optional[int]) -> str:
    """Format a VLC millisecond position/duration as MM:SS or HH:MM:SS."""
    if milliseconds is None or milliseconds < 0:
        milliseconds = 0
    total_seconds = int(milliseconds // 1000)
    hours, remainder = divmod(total_seconds, 3600)
    minutes, seconds = divmod(remainder, 60)
    if hours:
        return f"{hours:d}:{minutes:02d}:{seconds:02d}"
    return f"{minutes:02d}:{seconds:02d}"


class EmbeddedVideoPlayer:
    """Small wrapper around libvlc embedded in a native Tk frame."""

    def __init__(self, surface) -> None:
        self.surface = surface
        self._vlc = None
        self._instance = None
        self._player = None
        self._media = None
        self.current_path: Optional[str] = None

    def _ensure_player(self) -> None:
        if self._player is not None:
            return
        vlc = _load_vlc()
        try:
            instance = vlc.Instance("--no-video-title-show", "--quiet")
            if instance is None:
                raise VideoPlayerError("Could not initialize VLC.")
            player = instance.media_player_new()
            if player is None:
                instance.release()
                raise VideoPlayerError("Could not create the VLC player.")
            self._attach_surface(player)
            player.audio_set_volume(80)
        except VideoPlayerError:
            raise
        except Exception as exc:
            raise VideoPlayerError(
                f"Could not initialize video playback: {exc}"
            ) from exc
        self._vlc = vlc
        self._instance = instance
        self._player = player

    def _attach_surface(self, player) -> None:
        try:
            self.surface.update_idletasks()
            if sys.platform.startswith("win"):
                player.set_hwnd(int(self.surface.winfo_id()))
            elif sys.platform.startswith("linux"):
                player.set_xwindow(int(self.surface.winfo_id()))
            else:
                raise VideoPlayerError(
                    "Embedded video playback is not supported on this platform."
                )
        except VideoPlayerError:
            raise
        except Exception as exc:
            raise VideoPlayerError(
                f"Could not embed the video player: {exc}"
            ) from exc

    @property
    def has_media(self) -> bool:
        return self._player is not None and self.current_path is not None

    def play(self, filepath: str) -> None:
        path = Path(filepath).expanduser().resolve()
        if not path.is_file():
            raise VideoPlayerError(f"Video file not found: {path}")
        self._ensure_player()
        try:
            self._player.stop()
            media = self._instance.media_new_path(str(path))
            if media is None:
                raise VideoPlayerError(f"VLC cannot open: {path.name}")
            self._player.set_media(media)
            old_media = self._media
            self._media = media
            if old_media is not None:
                try:
                    old_media.release()
                except Exception:
                    pass
            self.current_path = str(path)
            if self._player.play() == -1:
                raise VideoPlayerError(f"VLC cannot play: {path.name}")
        except VideoPlayerError:
            raise
        except Exception as exc:
            raise VideoPlayerError(f"Could not play video: {exc}") from exc

    def toggle_pause(self) -> None:
        if self._player is None or self.current_path is None:
            return
        try:
            if self._player.is_playing():
                self._player.set_pause(True)
            elif self._vlc is not None and self._player.get_state() == self._vlc.State.Paused:
                self._player.set_pause(False)
            else:
                self.play(self.current_path)
        except VideoPlayerError:
            raise
        except Exception as exc:
            raise VideoPlayerError(f"Could not control playback: {exc}") from exc

    def stop(self) -> None:
        if self._player is None:
            return
        try:
            self._player.stop()
        except Exception:
            pass

    def seek(self, milliseconds: int) -> None:
        """Seek to a playback position in milliseconds."""
        if self._player is None or self.current_path is None:
            return
        try:
            self._player.set_time(max(0, int(milliseconds)))
        except Exception as exc:
            raise VideoPlayerError(f"Could not seek video: {exc}") from exc

    def is_playing(self) -> bool:
        try:
            return bool(self._player is not None and self._player.is_playing())
        except Exception:
            return False

    def is_paused(self) -> bool:
        try:
            return bool(
                self._player is not None
                and self._vlc is not None
                and self._player.get_state() == self._vlc.State.Paused
            )
        except Exception:
            return False

    def has_error(self) -> bool:
        try:
            return bool(
                self._player is not None
                and self._vlc is not None
                and self._player.get_state() == self._vlc.State.Error
            )
        except Exception:
            return False

    def get_time(self) -> int:
        try:
            return int(self._player.get_time()) if self._player else 0
        except Exception:
            return 0

    def get_length(self) -> int:
        try:
            return int(self._player.get_length()) if self._player else 0
        except Exception:
            return 0

    def shutdown(self) -> None:
        player, media, instance = self._player, self._media, self._instance
        self._player = None
        self._media = None
        self._instance = None
        self.current_path = None
        if player is not None:
            try:
                player.stop()
            except Exception:
                pass
            try:
                player.release()
            except Exception:
                pass
        if media is not None:
            try:
                media.release()
            except Exception:
                pass
        if instance is not None:
            try:
                instance.release()
            except Exception:
                pass
