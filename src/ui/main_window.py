"""CustomTkinter main window for the TikTok Archive desktop application."""

from __future__ import annotations

import gc
import tkinter as tk
from pathlib import Path
from typing import Any, Optional

import customtkinter as ctk

from .controller import (
    ChannelSummary,
    UIController,
    UIEvent,
    VideoRow,
    format_file_size,
    format_speed,
)
from .settings import WindowSettings
from .video_player import (
    EmbeddedVideoPlayer,
    VideoPlayerError,
    format_playback_time,
)

_SELECTED_COLOR = ("#bfdbfe", "#1e3a5f")
_PLAYING_COLOR = ("#dbeafe", "#1e3a5f")
_NORMAL_COLOR = "transparent"
_NEW_COLOR = ("#b45309", "#fbbf24")
_PLAY_ICON = "▶"
_PAUSE_ICON = "||"
_STOP_ICON = "■"
_MIN_VIDEOS_LIST_WIDTH = 180
_MIN_PLAYER_WIDTH = 220
_DEFAULT_PLAYER_WIDTH = 260
_DIVIDER_COLUMN_WIDTH = 10
_PANEL_PADDING_ALLOWANCE = 30


class MainWindow(ctk.CTk):
    """Main application window."""

    def __init__(
        self,
        controller: UIController,
        settings: Optional[WindowSettings] = None,
        poll_interval_ms: int = 100,
    ) -> None:
        super().__init__()
        self.controller = controller
        self.settings = settings or WindowSettings()
        self.poll_interval_ms = max(10, int(poll_interval_ms))
        self._polling = False
        self._poll_job: Optional[str] = None
        self._remove_dialog: Optional[ctk.CTkToplevel] = None
        self._remove_dialog_username: Optional[str] = None
        self._notes_dialog: Optional[ctk.CTkToplevel] = None
        self._notes_dialog_username: Optional[str] = None
        self._notes_textbox: Optional[ctk.CTkTextbox] = None
        self._transcript_dialog: Optional[ctk.CTkToplevel] = None
        self._transcript_textbox: Optional[ctk.CTkTextbox] = None
        self._transcript_dialog_text = ""
        self._comments_dialog: Optional[ctk.CTkToplevel] = None
        self._comments_textbox: Optional[ctk.CTkTextbox] = None
        self._comments_dialog_text = ""
        self._video_actions_menu: Optional[tk.Menu] = None
        self._player_poll_job: Optional[str] = None
        self._player_filename = ""
        self._playing_filepath: Optional[Path] = None
        self._player_width = max(
            _MIN_PLAYER_WIDTH,
            min(
                1200,
                int(
                    getattr(
                        self.settings,
                        "player_width",
                        _DEFAULT_PLAYER_WIDTH,
                    )
                ),
            ),
        )
        self._divider_drag_start_x: Optional[int] = None
        self._divider_drag_start_width = self._player_width
        self._player_slider_dragging = False
        self.video_player: Optional[EmbeddedVideoPlayer] = None
        self.selected_channel: Optional[str] = None
        self.sort_desc = bool(self.settings.sort_desc)
        self.channel_rows: dict[str, dict[str, Any]] = {}
        self.video_rows: list[dict[str, Any]] = []
        self._batch_total = 0
        self._batch_done = 0

        self.title("TikTok Archive")
        self.geometry(self.settings.geometry)
        self.minsize(960, 640)
        self.protocol("WM_DELETE_WINDOW", self.on_close)

        self._build_layout()
        self.refresh_channels()
        self.refresh_videos()

    # ------------------------------------------------------------------
    # Layout
    # ------------------------------------------------------------------
    def _build_layout(self) -> None:
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(2, weight=1)

        # Top bar: channel input + Add Channel button.
        top_bar = ctk.CTkFrame(self, fg_color="transparent")
        top_bar.grid(row=0, column=0, sticky="ew", padx=12, pady=(12, 6))
        top_bar.grid_columnconfigure(0, weight=1)
        self.channel_input = ctk.CTkEntry(
            top_bar,
            placeholder_text="@username or https://www.tiktok.com/@username",
        )
        self.channel_input.grid(row=0, column=0, sticky="ew", padx=(0, 8))
        self.channel_input.bind("<Return>", lambda _event: self._on_add_clicked())
        self.add_channel_button = ctk.CTkButton(
            top_bar, text="Add Channel", command=self._on_add_clicked
        )
        self.add_channel_button.grid(row=0, column=1)

        # Toolbar.
        toolbar = ctk.CTkFrame(self, fg_color="transparent")
        toolbar.grid(row=1, column=0, sticky="ew", padx=12, pady=6)
        self.refresh_button = ctk.CTkButton(
            toolbar, text="Refresh Channel", command=self._on_refresh_selected
        )
        self.refresh_button.pack(side="left", padx=(0, 6))
        self.refresh_all_button = ctk.CTkButton(
            toolbar, text="Refresh All", command=self._on_refresh_all
        )
        self.refresh_all_button.pack(side="left", padx=6)
        self.download_button = ctk.CTkButton(
            toolbar,
            text="Download / Update",
            command=self._on_download_selected,
        )
        self.download_button.pack(side="left", padx=6)
        self.open_folder_button = ctk.CTkButton(
            toolbar,
            text="Open Folder",
            command=self._on_open_selected_folder,
        )
        self.open_folder_button.pack(side="left", padx=6)
        self.edit_notes_button = ctk.CTkButton(
            toolbar,
            text="Edit Notes",
            command=self._on_edit_notes_clicked,
        )
        self.edit_notes_button.pack(side="left", padx=6)
        self.remove_button = ctk.CTkButton(
            toolbar,
            text="Remove Channel",
            fg_color=("#b91c1c", "#7f1d1d"),
            hover_color=("#991b1b", "#6b1717"),
            command=self._on_remove_selected,
        )
        self.remove_button.pack(side="left", padx=6)

        # Content area: channels on the left, videos on the right.
        content = ctk.CTkFrame(self, fg_color="transparent")
        content.grid(row=2, column=0, sticky="nsew", padx=12, pady=6)
        content.grid_rowconfigure(0, weight=1)
        content.grid_columnconfigure(0, weight=0)
        content.grid_columnconfigure(1, weight=1)

        channels_panel = ctk.CTkFrame(content)
        channels_panel.grid(row=0, column=0, sticky="nsew", padx=(0, 8))
        channels_panel.grid_rowconfigure(2, weight=1)
        channels_panel.grid_columnconfigure(0, weight=1)
        ctk.CTkLabel(
            channels_panel,
            text="Channels",
            font=ctk.CTkFont(size=14, weight="bold"),
        ).grid(row=0, column=0, sticky="w", padx=10, pady=(8, 4))
        channels_header = ctk.CTkFrame(channels_panel, fg_color="transparent")
        channels_header.grid(row=1, column=0, sticky="ew", padx=12, pady=(0, 2))
        channels_header.grid_columnconfigure(0, weight=1)
        header_specs = (
            ("Channel", 0, "w", 0),
            ("Notes", 1, "w", 0),
            ("New", 2, "center", 0),
            ("Videos", 3, "center", 0),
            ("Size", 4, "e", 0),
        )
        for text, column, anchor, padx in header_specs:
            ctk.CTkLabel(
                channels_header,
                text=text,
                text_color=("gray35", "gray65"),
                anchor=anchor,
                width=self._channel_column_width(column),
            ).grid(row=0, column=column, sticky="ew", padx=padx)
        self.channels_frame = ctk.CTkScrollableFrame(
            channels_panel, width=410, height=360
        )
        self.channels_frame.grid(
            row=2, column=0, sticky="nsew", padx=6, pady=(0, 6)
        )

        videos_panel = ctk.CTkFrame(content)
        videos_panel.grid(row=0, column=1, sticky="nsew")
        self.videos_panel = videos_panel
        videos_panel.grid_rowconfigure(0, weight=0)
        videos_panel.grid_rowconfigure(1, weight=1)
        videos_panel.grid_columnconfigure(
            0, weight=1, minsize=_MIN_VIDEOS_LIST_WIDTH
        )
        videos_panel.grid_columnconfigure(
            1, weight=0, minsize=_DIVIDER_COLUMN_WIDTH
        )
        videos_panel.grid_columnconfigure(
            2, weight=0, minsize=self._player_width
        )
        videos_header = ctk.CTkFrame(videos_panel, fg_color="transparent")
        videos_header.grid(row=0, column=0, sticky="ew", padx=8, pady=(8, 4))
        videos_header.grid_columnconfigure(0, weight=1)
        self.video_count_label = ctk.CTkLabel(
            videos_header,
            text="Downloaded videos: 0",
            font=ctk.CTkFont(size=14, weight="bold"),
            anchor="w",
        )
        self.video_count_label.grid(row=0, column=0, sticky="w")
        self.sort_button = ctk.CTkButton(
            videos_header,
            text=self._sort_button_text(),
            width=130,
            command=self.toggle_sort,
        )
        self.sort_button.grid(row=1, column=0, sticky="w", pady=(4, 0))
        self.videos_frame = ctk.CTkScrollableFrame(videos_panel, height=200)
        self.videos_frame.grid(
            row=1, column=0, sticky="nsew", padx=6, pady=(0, 6)
        )

        # Draggable divider that resizes the player panel.
        self.player_divider = tk.Frame(
            videos_panel,
            bg="#6b6b6b",
            width=6,
            cursor="sb_h_double_arrow",
        )
        self.player_divider.grid(
            row=0, column=1, rowspan=2, sticky="ns", padx=2, pady=(8, 6)
        )
        self.player_divider.bind("<Button-1>", self._on_divider_press)
        self.player_divider.bind("<B1-Motion>", self._on_divider_motion)
        self.player_divider.bind("<ButtonRelease-1>", self._on_divider_release)

        # Embedded video player panel, to the right of the videos list.
        player_panel = ctk.CTkFrame(videos_panel)
        self.player_panel = player_panel
        player_panel.grid_propagate(False)
        player_panel.configure(width=self._player_width)
        player_panel.grid(
            row=0, column=2, rowspan=2, sticky="nsew", padx=(0, 6), pady=(8, 6)
        )
        player_panel.grid_rowconfigure(1, weight=1)
        player_panel.grid_columnconfigure(0, weight=1)
        self.player_title_label = ctk.CTkLabel(
            player_panel,
            text="Player — press Play on a video",
            anchor="w",
            justify="left",
            wraplength=max(120, self._player_width - 24),
        )
        self.player_title_label.grid(
            row=0, column=0, sticky="ew", padx=8, pady=(6, 2)
        )
        self.video_surface = tk.Frame(
            player_panel, bg="black", height=220, width=1
        )
        self.video_surface.grid(
            row=1, column=0, sticky="nsew", padx=8, pady=2
        )
        self.video_surface.grid_propagate(False)
        player_controls = ctk.CTkFrame(player_panel, fg_color="transparent")
        player_controls.grid(
            row=2, column=0, sticky="ew", padx=6, pady=(2, 6)
        )
        player_controls.grid_columnconfigure(2, weight=1)
        self.player_play_button = ctk.CTkButton(
            player_controls,
            text=_PLAY_ICON,
            width=32,
            height=26,
            command=self._on_player_play_pause,
            state="disabled",
        )
        self.player_play_button.grid(row=0, column=0, padx=(0, 2))
        self.player_stop_button = ctk.CTkButton(
            player_controls,
            text=_STOP_ICON,
            width=32,
            height=26,
            command=self._on_player_stop,
            state="disabled",
        )
        self.player_stop_button.grid(row=0, column=1, padx=(0, 4))
        self.player_slider = ctk.CTkSlider(
            player_controls,
            from_=0,
            to=1000,
            width=1,
            command=self._on_player_seek,
            state="disabled",
        )
        self.player_slider.grid(
            row=0, column=2, sticky="ew", padx=(0, 4)
        )
        self.player_slider.set(0)
        try:
            self.player_slider._canvas.bind(
                "<ButtonPress-1>", self._on_seek_press, add="+"
            )
            self.player_slider._canvas.bind(
                "<ButtonRelease-1>", self._on_seek_release, add="+"
            )
        except Exception:
            pass
        self.player_time_label = ctk.CTkLabel(
            player_controls,
            text="00:00 / 00:00",
            anchor="e",
        )
        self.player_time_label.grid(row=0, column=3, sticky="e")
        videos_panel.bind("<Configure>", self._on_videos_panel_configure)
        self.video_player = EmbeddedVideoPlayer(self.video_surface)

        # Download progress panel.
        progress_panel = ctk.CTkFrame(self)
        progress_panel.grid(row=3, column=0, sticky="ew", padx=12, pady=6)
        progress_panel.grid_columnconfigure(0, weight=1)
        progress_panel.grid_columnconfigure(1, weight=1)
        self.current_channel_label = ctk.CTkLabel(
            progress_panel, text="Channel: —", anchor="w"
        )
        self.current_channel_label.grid(
            row=0, column=0, sticky="w", padx=10, pady=(4, 0)
        )
        self.current_video_label = ctk.CTkLabel(
            progress_panel, text="Video: —", anchor="w"
        )
        self.current_video_label.grid(
            row=0, column=1, sticky="w", padx=10, pady=(4, 0)
        )
        self.current_filename_label = ctk.CTkLabel(
            progress_panel, text="File: —", anchor="w"
        )
        self.current_filename_label.grid(
            row=1, column=0, columnspan=2, sticky="w", padx=10, pady=1
        )
        self.video_progress = ctk.CTkProgressBar(progress_panel)
        self.video_progress.grid(
            row=2, column=0, columnspan=2, sticky="ew", padx=10, pady=2
        )
        self.video_progress.set(0)
        self.speed_label = ctk.CTkLabel(
            progress_panel, text="Speed: —", anchor="w"
        )
        self.speed_label.grid(
            row=3, column=0, sticky="w", padx=10, pady=1
        )
        self.counts_label = ctk.CTkLabel(
            progress_panel, text="Videos: —", anchor="e"
        )
        self.counts_label.grid(row=3, column=1, sticky="e", padx=10, pady=1)
        self.overall_progress = ctk.CTkProgressBar(progress_panel)
        self.overall_progress.grid(
            row=4, column=0, columnspan=2, sticky="ew", padx=10, pady=2
        )
        self.overall_progress.set(0)
        self.stop_button = ctk.CTkButton(
            progress_panel,
            text="Stop",
            width=110,
            command=self._on_stop_clicked,
            state="disabled",
        )
        self.stop_button.grid(
            row=5, column=0, sticky="w", padx=10, pady=(2, 6)
        )
        self.retry_button = ctk.CTkButton(
            progress_panel,
            text="Retry Failed",
            width=130,
            command=self._on_retry_clicked,
            state="disabled",
        )
        self.retry_button.grid(
            row=5, column=1, sticky="e", padx=10, pady=(2, 6)
        )

        # Error log and status bar.
        errors_panel = ctk.CTkFrame(self)
        errors_panel.grid(row=4, column=0, sticky="ew", padx=12, pady=(0, 4))
        errors_panel.grid_columnconfigure(0, weight=1)
        ctk.CTkLabel(errors_panel, text="Errors", anchor="w").grid(
            row=0, column=0, sticky="w", padx=10, pady=(4, 0)
        )
        self.error_textbox = ctk.CTkTextbox(errors_panel, height=42)
        self.error_textbox.grid(
            row=1, column=0, sticky="ew", padx=10, pady=(0, 4)
        )
        self.status_label = ctk.CTkLabel(
            self, text="Ready", anchor="w"
        )
        self.status_label.grid(
            row=5, column=0, sticky="ew", padx=14, pady=(0, 6)
        )

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------
    def start(self, poll: bool = True) -> None:
        self.controller.start_app()
        if poll:
            self._polling = True
            self._schedule_poll()
        else:
            self._polling = False

    def _schedule_poll(self) -> None:
        self._poll_job = self.after(self.poll_interval_ms, self.pump_events)

    def pump_events(self) -> None:
        self._poll_job = None
        for event in self.controller.drain_events():
            self.handle_event(event)
        if self._polling:
            self._schedule_poll()

    def handle_event(self, event: UIEvent) -> None:
        payload = event.payload
        if event.kind == "channels":
            self.refresh_channels()
        elif event.kind == "videos":
            username = payload.get("username")
            if username is None or (
                self.selected_channel is not None
                and username.lower() == self.selected_channel.lower()
            ):
                self.refresh_videos()
        elif event.kind == "status":
            self.status_label.configure(text=payload.get("message", ""))
        elif event.kind == "error":
            self._handle_error(payload)
        elif event.kind == "download_state":
            self._handle_download_state(payload)
        elif event.kind == "progress":
            self._handle_progress(payload)
        elif event.kind == "sync_progress":
            self._handle_sync_progress(payload)

    def on_close(self) -> None:
        self._polling = False
        if self._poll_job is not None:
            try:
                self.after_cancel(self._poll_job)
            except Exception:
                pass
            self._poll_job = None
        try:
            self.settings.geometry = self.geometry()
            self.settings.sort_desc = self.sort_desc
            self.settings.player_width = self._player_width
            self.settings.save()
        except Exception:
            pass
        try:
            self.controller.shutdown()
        except Exception:
            pass
        self._cancel_pending_callbacks()
        self.destroy()

    def destroy(self) -> None:
        if self._player_poll_job is not None:
            try:
                self.after_cancel(self._player_poll_job)
            except Exception:
                pass
            self._player_poll_job = None
        if self.video_player is not None:
            self.video_player.shutdown()
        super().destroy()
        # Collect Tk widget cycles on the UI thread; garbage-collecting Tk
        # font objects from a worker thread can block that worker.
        gc.collect()

    def _cancel_pending_callbacks(self) -> None:
        """Cancel pending Tk timers without touching registered commands."""
        try:
            jobs = self.tk.splitlist(self.tk.call("after", "info"))
        except Exception:
            return
        for job in jobs:
            try:
                self.tk.call("after", "cancel", job)
            except Exception:
                pass

    # ------------------------------------------------------------------
    # Channels
    # ------------------------------------------------------------------
    def refresh_channels(self) -> None:
        channels = self.controller.get_channels()
        for child in self.channels_frame.winfo_children():
            child.destroy()
        self.channel_rows = {}
        names = {channel.username.lower() for channel in channels}
        if (
            self.selected_channel is not None
            and self.selected_channel.lower() not in names
        ):
            self.selected_channel = None
            self.refresh_videos()
        for channel in channels:
            self._build_channel_row(channel)
        self._highlight_selected_channel()

    @staticmethod
    def _channel_column_width(column: int) -> int:
        return {0: 100, 1: 120, 2: 64, 3: 54, 4: 54}.get(column, 54)

    @staticmethod
    def _note_preview(notes: str, max_chars: int = 16) -> str:
        text = " ".join((notes or "").split())
        if len(text) > max_chars:
            return text[: max_chars - 1].rstrip() + "…"
        return text

    def _build_channel_row(self, channel: ChannelSummary) -> None:
        row = ctk.CTkFrame(self.channels_frame, fg_color="transparent")
        row.pack(fill="x", pady=2)
        row.grid_columnconfigure(0, weight=1)
        row.grid_columnconfigure(1, weight=0)
        name_button = ctk.CTkButton(
            row,
            text=f"@{channel.username}",
            anchor="w",
            height=30,
            fg_color=_NORMAL_COLOR,
            hover_color=("gray85", "gray25"),
            command=lambda name=channel.username: self.select_channel(name),
        )
        name_button.grid(row=0, column=0, sticky="ew")
        notes_label = ctk.CTkLabel(
            row,
            text=self._note_preview(channel.notes),
            width=self._channel_column_width(1),
            anchor="w",
        )
        notes_label.grid(row=0, column=1, sticky="ew", padx=(4, 4))
        new_text = (
            f"● {channel.new_video_count} new"
            if channel.new_video_count > 0
            else ""
        )
        new_label = ctk.CTkLabel(
            row,
            text=new_text,
            text_color=_NEW_COLOR,
            width=self._channel_column_width(2),
            anchor="center",
        )
        new_label.grid(row=0, column=2, sticky="ew", padx=(2, 2))
        count_label = ctk.CTkLabel(
            row,
            text=(
                f"{channel.video_count} "
                f"{'video' if channel.video_count == 1 else 'videos'}"
            ),
            width=self._channel_column_width(3),
            anchor="center",
        )
        count_label.grid(row=0, column=3, sticky="ew", padx=(0, 2))
        size_label = ctk.CTkLabel(
            row,
            text=format_file_size(channel.total_size),
            width=self._channel_column_width(4),
            anchor="e",
        )
        size_label.grid(row=0, column=4, sticky="ew", padx=(0, 2))
        for widget in (new_label, count_label, size_label):
            widget.bind(
                "<Button-1>",
                lambda _event, name=channel.username: self.select_channel(name),
            )
        notes_label.bind(
            "<Button-1>",
            lambda _event, name=channel.username: self._show_notes_dialog(name),
        )
        self.channel_rows[channel.username] = {
            "frame": row,
            "name_button": name_button,
            "notes_label": notes_label,
            "new_label": new_label,
            "count_label": count_label,
            "size_label": size_label,
        }

    def _highlight_selected_channel(self) -> None:
        for username, widgets in self.channel_rows.items():
            selected = (
                self.selected_channel is not None
                and username.lower() == self.selected_channel.lower()
            )
            widgets["frame"].configure(
                fg_color=_SELECTED_COLOR if selected else _NORMAL_COLOR
            )
            widgets["name_button"].configure(
                fg_color=_SELECTED_COLOR if selected else _NORMAL_COLOR
            )

    def select_channel(self, username: Optional[str]) -> None:
        self.selected_channel = username
        # Normalize to the channel's stored casing when possible.
        matches = [
            existing
            for existing in self.channel_rows
            if username is not None and existing.lower() == username.lower()
        ]
        if matches:
            self.selected_channel = matches[0]
        self._highlight_selected_channel()
        self.refresh_videos()

    def _require_selection(self) -> bool:
        if not self.selected_channel:
            self.status_label.configure(text="Select a channel first.")
            return False
        return True

    def _on_add_clicked(self) -> None:
        text = self.channel_input.get()
        if self.controller.add_channel(text):
            self.channel_input.delete(0, "end")

    def _on_refresh_selected(self) -> None:
        if not self._require_selection():
            return
        self.controller.refresh_channel(self.selected_channel)

    def _on_refresh_all(self) -> None:
        self.controller.refresh_all()

    def _on_download_selected(self) -> None:
        if not self._require_selection():
            return
        self.controller.download_channel(self.selected_channel)

    def _on_open_selected_folder(self) -> None:
        if not self._require_selection():
            return
        self.controller.open_channel_directory(self.selected_channel)

    def _on_edit_notes_clicked(self) -> None:
        if not self._require_selection():
            return
        self._show_notes_dialog(self.selected_channel)

    def _on_remove_selected(self) -> None:
        if not self._require_selection():
            return
        self._show_remove_dialog(self.selected_channel)

    # ------------------------------------------------------------------
    # Channel removal confirmation
    # ------------------------------------------------------------------
    def _show_remove_dialog(self, username: str) -> None:
        if self._remove_dialog is not None:
            try:
                self._remove_dialog.destroy()
            except Exception:
                pass
        dialog = ctk.CTkToplevel(self)
        dialog.title("Remove channel")
        dialog.geometry("460x210")
        dialog.transient(self)
        self._remove_dialog = dialog
        self._remove_dialog_username = username
        ctk.CTkLabel(
            dialog,
            text=f"Remove @{username}?",
            font=ctk.CTkFont(size=15, weight="bold"),
        ).pack(pady=(16, 4))
        ctk.CTkLabel(
            dialog,
            text=(
                "Media files are kept unless you explicitly choose to delete "
                "them."
            ),
            wraplength=420,
        ).pack(padx=16, pady=4)
        buttons = ctk.CTkFrame(dialog, fg_color="transparent")
        buttons.pack(pady=12)
        self._remove_keep_button = ctk.CTkButton(
            buttons,
            text="Remove (keep media)",
            width=150,
            command=lambda: self._finish_remove(username, "keep"),
        )
        self._remove_keep_button.pack(side="left", padx=4)
        self._remove_delete_button = ctk.CTkButton(
            buttons,
            text="Delete media and remove",
            width=165,
            fg_color=("#b91c1c", "#7f1d1d"),
            hover_color=("#991b1b", "#6b1717"),
            command=lambda: self._finish_remove(username, "delete"),
        )
        self._remove_delete_button.pack(side="left", padx=4)
        self._remove_cancel_button = ctk.CTkButton(
            buttons,
            text="Cancel",
            width=80,
            command=lambda: self._finish_remove(username, None),
        )
        self._remove_cancel_button.pack(side="left", padx=4)
        dialog.protocol(
            "WM_DELETE_WINDOW", lambda: self._finish_remove(username, None)
        )

    def _finish_remove(self, username: str, choice: Optional[str]) -> None:
        if self._remove_dialog is not None:
            try:
                self._remove_dialog.destroy()
            except Exception:
                pass
        self._remove_dialog = None
        self._remove_dialog_username = None
        if choice not in ("keep", "delete"):
            return
        self.controller.remove_channel(
            username, delete_media=(choice == "delete")
        )
        if (
            self.selected_channel is not None
            and self.selected_channel.lower() == username.lower()
        ):
            self.selected_channel = None
            self.refresh_videos()

    # ------------------------------------------------------------------
    # Channel notes
    # ------------------------------------------------------------------
    def _show_notes_dialog(self, username: str) -> None:
        if self._notes_dialog is not None:
            try:
                self._notes_dialog.destroy()
            except Exception:
                pass
        dialog = ctk.CTkToplevel(self)
        dialog.title("Channel notes")
        dialog.geometry("460x250")
        dialog.transient(self)
        self._notes_dialog = dialog
        self._notes_dialog_username = username
        ctk.CTkLabel(
            dialog,
            text=f"Notes for @{username}",
            font=ctk.CTkFont(size=15, weight="bold"),
        ).pack(pady=(16, 2))
        ctk.CTkLabel(
            dialog, text="Describe what this channel is about."
        ).pack(padx=16, pady=(0, 4))
        self._notes_textbox = ctk.CTkTextbox(dialog, height=90)
        self._notes_textbox.pack(fill="x", padx=16, pady=6)
        self._notes_textbox.insert(
            "1.0", self.controller.get_channel_notes(username)
        )
        buttons = ctk.CTkFrame(dialog, fg_color="transparent")
        buttons.pack(pady=10)
        self._notes_save_button = ctk.CTkButton(
            buttons,
            text="Save",
            width=100,
            command=lambda: self._finish_notes(
                username, self._notes_textbox.get("1.0", "end-1c")
            ),
        )
        self._notes_save_button.pack(side="left", padx=4)
        self._notes_cancel_button = ctk.CTkButton(
            buttons,
            text="Cancel",
            width=100,
            fg_color=("gray70", "gray30"),
            hover_color=("gray60", "gray20"),
            command=lambda: self._finish_notes(username, None),
        )
        self._notes_cancel_button.pack(side="left", padx=4)
        dialog.protocol(
            "WM_DELETE_WINDOW", lambda: self._finish_notes(username, None)
        )

    def _finish_notes(self, username: str, notes: Optional[str]) -> None:
        dialog = self._notes_dialog
        self._notes_dialog = None
        self._notes_dialog_username = None
        self._notes_textbox = None
        if dialog is not None:
            try:
                dialog.destroy()
            except Exception:
                pass
        if notes is None:
            return
        if self.controller.set_channel_notes(username, notes):
            self.refresh_channels()

    # ------------------------------------------------------------------
    # Channel contents / videos
    # ------------------------------------------------------------------
    def _sort_button_text(self) -> str:
        return "Sort: Newest first" if self.sort_desc else "Sort: Oldest first"

    def toggle_sort(self) -> None:
        self.sort_desc = not self.sort_desc
        self.settings.sort_desc = self.sort_desc
        self.sort_button.configure(text=self._sort_button_text())
        self.refresh_videos()

    def refresh_videos(self) -> None:
        for child in self.videos_frame.winfo_children():
            child.destroy()
        self.video_rows = []
        if not self.selected_channel:
            self.video_count_label.configure(text="Downloaded videos: 0")
            return
        videos = self.controller.get_videos(
            self.selected_channel, sort_desc=self.sort_desc
        )
        self.video_count_label.configure(
            text=f"Downloaded videos: {len(videos)}"
        )
        for video in videos:
            self._build_video_row(video)
        self._update_video_highlights()

    def _update_video_highlights(self) -> None:
        for entry in self.video_rows:
            video = entry["video"]
            active = False
            if self._playing_filepath is not None:
                try:
                    active = Path(video.filepath).resolve() == self._playing_filepath
                except OSError:
                    active = False
            entry["row"].configure(
                fg_color=_PLAYING_COLOR if active else _NORMAL_COLOR
            )

    @staticmethod
    def _transcript_preview(text: str, max_chars: int = 44) -> str:
        compact = " ".join((text or "").split())
        if len(compact) > max_chars:
            return compact[: max_chars - 1].rstrip() + "…"
        return compact

    def _build_video_row(self, video: VideoRow) -> None:
        row = ctk.CTkFrame(self.videos_frame, fg_color="transparent")
        row.pack(fill="x", pady=2)
        filename_label = ctk.CTkLabel(
            row, text=video.filename, anchor="w", height=20
        )
        filename_label.pack(fill="x", padx=(4, 4))
        preview_text = self._transcript_preview(video.transcript)
        comment_label = ctk.CTkLabel(
            row,
            text=preview_text or "—",
            anchor="w",
            height=18,
            text_color=(
                ("#1d4ed8", "#93c5fd")
                if preview_text
                else ("gray50", "gray55")
            ),
            cursor="hand2" if preview_text else "arrow",
        )
        comment_label.pack(fill="x", padx=(4, 4))
        comment_label.bind(
            "<Button-1>",
            lambda _event, name=video.filename, text=video.transcript: (
                self._show_transcript_dialog(name, text)
            ),
        )
        details = ctk.CTkFrame(row, fg_color="transparent")
        details.pack(fill="x", padx=(4, 4))
        date_label = ctk.CTkLabel(
            details,
            text=video.publication_date,
            width=80,
            height=20,
            anchor="w",
        )
        date_label.pack(side="left", padx=(0, 3))
        size_label = ctk.CTkLabel(
            details,
            text=format_file_size(video.filesize),
            width=60,
            height=20,
            anchor="e",
        )
        size_label.pack(side="left", padx=(0, 3))
        actions = ctk.CTkFrame(row, fg_color="transparent")
        actions.pack(fill="x", padx=(4, 4))
        play_button = ctk.CTkButton(
            actions,
            text="Play",
            width=44,
            height=24,
            command=lambda path=video.filepath, name=video.filename: (
                self._play_video(path, name)
            ),
        )
        play_button.pack(side="left", padx=(0, 2))
        more_button = ctk.CTkButton(
            actions,
            text="More ▾",
            width=70,
            height=24,
            command=lambda: None,
        )
        more_button.configure(
            command=lambda btn=more_button, vid=video: (
                self._show_video_actions_menu(vid, btn)
            )
        )
        more_button.pack(side="left", padx=(0, 2))
        self.video_rows.append(
            {
                "row": row,
                "filename_label": filename_label,
                "comment_label": comment_label,
                "date_label": date_label,
                "size_label": size_label,
                "play_button": play_button,
                "more_button": more_button,
                "video": video,
            }
        )

    def _build_video_actions_menu(self, video: VideoRow) -> tk.Menu:
        dark = ctk.get_appearance_mode().lower() == "dark"
        menu = tk.Menu(
            self,
            tearoff=0,
            bg="#2b2b2b" if dark else "#f9fafb",
            fg="#ffffff" if dark else "#111827",
            activebackground="#1f6aa5",
            activeforeground="#ffffff",
            bd=0,
        )
        menu.add_command(
            label="Open",
            command=lambda path=video.filepath: self.controller.open_video_file(
                path
            ),
        )
        menu.add_command(
            label="Folder",
            command=lambda path=video.filepath: self.controller.open_video_folder(
                path
            ),
        )
        menu.add_separator()
        menu.add_command(
            label="Transcribe",
            command=lambda path=video.filepath: self.controller.transcribe_video(
                path
            ),
        )
        menu.add_command(
            label="Get/Renew Comments",
            command=lambda path=video.filepath, vid=video.video_id: (
                self.controller.download_comments(path, vid)
            ),
        )
        if video.has_comments:
            menu.add_command(
                label="See Comments",
                command=lambda path=video.filepath, name=video.filename: (
                    self._open_comments_for_video(path, name)
                ),
            )
        return menu

    def _show_video_actions_menu(self, video: VideoRow, button) -> None:
        if self._video_actions_menu is not None:
            try:
                self._video_actions_menu.destroy()
            except Exception:
                pass
        menu = self._build_video_actions_menu(video)
        self._video_actions_menu = menu
        try:
            x = button.winfo_rootx()
            y = button.winfo_rooty() + button.winfo_height()
            menu.tk_popup(x, y)
        finally:
            try:
                menu.grab_release()
            except Exception:
                pass

    def _show_transcript_dialog(self, filename: str, text: str) -> None:
        if not text:
            return
        if self._transcript_dialog is not None:
            try:
                self._transcript_dialog.destroy()
            except Exception:
                pass
        dialog = ctk.CTkToplevel(self)
        dialog.title(f"Transcript — {filename}")
        dialog.geometry("600x440")
        dialog.transient(self)
        self._transcript_dialog = dialog
        self._transcript_dialog_text = text
        ctk.CTkLabel(
            dialog,
            text=filename,
            font=ctk.CTkFont(size=14, weight="bold"),
            wraplength=560,
            justify="left",
        ).pack(padx=16, pady=(14, 4))
        self._transcript_textbox = ctk.CTkTextbox(dialog, wrap="word")
        self._transcript_textbox.pack(
            fill="both", expand=True, padx=16, pady=6
        )
        self._transcript_textbox.insert("1.0", text)
        self._transcript_textbox.configure(state="disabled")
        buttons = ctk.CTkFrame(dialog, fg_color="transparent")
        buttons.pack(pady=(4, 12))
        self._transcript_copy_button = ctk.CTkButton(
            buttons,
            text="Copy",
            width=100,
            command=self._copy_transcript_text,
        )
        self._transcript_copy_button.pack(side="left", padx=4)
        self._transcript_close_button = ctk.CTkButton(
            buttons,
            text="Close",
            width=100,
            fg_color=("gray70", "gray30"),
            hover_color=("gray60", "gray20"),
            command=self._close_transcript_dialog,
        )
        self._transcript_close_button.pack(side="left", padx=4)
        dialog.protocol("WM_DELETE_WINDOW", self._close_transcript_dialog)

    def _copy_transcript_text(self) -> None:
        if not self._transcript_dialog_text:
            return
        try:
            self.clipboard_clear()
            self.clipboard_append(self._transcript_dialog_text)
            self.update_idletasks()
            self.status_label.configure(text="Transcript copied.")
        except Exception:
            pass

    def _close_transcript_dialog(self) -> None:
        dialog = self._transcript_dialog
        self._transcript_dialog = None
        self._transcript_textbox = None
        self._transcript_dialog_text = ""
        if dialog is not None:
            try:
                dialog.destroy()
            except Exception:
                pass

    def _open_comments_for_video(self, filepath: str, filename: str) -> None:
        text = self.controller.read_comments(filepath)
        if not text:
            self.status_label.configure(
                text=f"No comments file found for {filename}."
            )
            return
        self._show_comments_dialog(filename, text)

    def _show_comments_dialog(self, filename: str, text: str) -> None:
        if not text:
            return
        if self._comments_dialog is not None:
            try:
                self._comments_dialog.destroy()
            except Exception:
                pass
        dialog = ctk.CTkToplevel(self)
        dialog.title(f"Comments — {filename}")
        dialog.geometry("600x440")
        dialog.transient(self)
        self._comments_dialog = dialog
        self._comments_dialog_text = text
        ctk.CTkLabel(
            dialog,
            text=filename,
            font=ctk.CTkFont(size=14, weight="bold"),
            wraplength=560,
            justify="left",
        ).pack(padx=16, pady=(14, 4))
        self._comments_textbox = ctk.CTkTextbox(dialog, wrap="word")
        self._comments_textbox.pack(
            fill="both", expand=True, padx=16, pady=6
        )
        self._comments_textbox.insert("1.0", text)
        self._comments_textbox.configure(state="disabled")
        buttons = ctk.CTkFrame(dialog, fg_color="transparent")
        buttons.pack(pady=(4, 12))
        self._comments_copy_button = ctk.CTkButton(
            buttons,
            text="Copy",
            width=100,
            command=self._copy_comments_text,
        )
        self._comments_copy_button.pack(side="left", padx=4)
        self._comments_close_button = ctk.CTkButton(
            buttons,
            text="Close",
            width=100,
            fg_color=("gray70", "gray30"),
            hover_color=("gray60", "gray20"),
            command=self._close_comments_dialog,
        )
        self._comments_close_button.pack(side="left", padx=4)
        dialog.protocol("WM_DELETE_WINDOW", self._close_comments_dialog)

    def _copy_comments_text(self) -> None:
        if not self._comments_dialog_text:
            return
        try:
            self.clipboard_clear()
            self.clipboard_append(self._comments_dialog_text)
            self.update_idletasks()
            self.status_label.configure(text="Comments copied.")
        except Exception:
            pass

    def _close_comments_dialog(self) -> None:
        dialog = self._comments_dialog
        self._comments_dialog = None
        self._comments_textbox = None
        self._comments_dialog_text = ""
        if dialog is not None:
            try:
                dialog.destroy()
            except Exception:
                pass

    # ------------------------------------------------------------------
    # Embedded video player
    # ------------------------------------------------------------------
    def _play_video(self, filepath: str, filename: str = "") -> None:
        if self.video_player is None:
            return
        try:
            self.video_player.play(filepath)
        except VideoPlayerError as exc:
            self._handle_error({"message": str(exc)})
            self.status_label.configure(text="Cannot play video.")
            return
        self._player_filename = filename or Path(filepath).name
        self._playing_filepath = Path(filepath).resolve()
        self.player_title_label.configure(
            text=f"Playing: {self._player_filename}"
        )
        self.player_play_button.configure(state="normal", text=_PAUSE_ICON)
        self.player_stop_button.configure(state="normal")
        self.player_slider.configure(state="normal")
        self.player_slider.set(0)
        self.player_time_label.configure(text="00:00 / 00:00")
        self.status_label.configure(text=f"Playing {self._player_filename}")
        self._update_video_highlights()
        self._schedule_player_poll()

    def _on_player_play_pause(self) -> None:
        if self.video_player is None or not self.video_player.has_media:
            return
        try:
            self.video_player.toggle_pause()
        except VideoPlayerError as exc:
            self._handle_error({"message": str(exc)})
            return
        self._update_player_controls()
        self._schedule_player_poll()

    def _on_player_stop(self) -> None:
        if self.video_player is None:
            return
        self.video_player.stop()
        self._update_player_controls()

    def _schedule_player_poll(self) -> None:
        if self._player_poll_job is None:
            self._player_poll_job = self.after(250, self._poll_player)

    def _poll_player(self) -> None:
        self._player_poll_job = None
        if self.video_player is None or not self.video_player.has_media:
            return
        if self.video_player.has_error():
            self.status_label.configure(
                text=f"Playback failed: {self._player_filename}"
            )
        self._update_player_controls()
        self._schedule_player_poll()

    def _update_player_controls(self) -> None:
        if self.video_player is None or not self.video_player.has_media:
            return
        playing = self.video_player.is_playing()
        self.player_play_button.configure(
            state="normal", text=_PAUSE_ICON if playing else _PLAY_ICON
        )
        self.player_stop_button.configure(state="normal")
        current = self.video_player.get_time()
        length = self.video_player.get_length()
        self.player_time_label.configure(
            text=(
                f"{format_playback_time(current)} / "
                f"{format_playback_time(length)}"
            )
        )
        if not self._player_slider_dragging:
            if length > 0:
                fraction = max(0.0, min(1.0, current / length))
                self.player_slider.set(fraction * 1000.0)
            else:
                self.player_slider.set(0)

    def _on_player_seek(self, value: float) -> None:
        if self.video_player is None or not self.video_player.has_media:
            return
        length = self.video_player.get_length()
        if length <= 0:
            return
        target_ms = int(length * max(0.0, min(1.0, float(value) / 1000.0)))
        try:
            self.video_player.seek(target_ms)
        except VideoPlayerError as exc:
            self._handle_error({"message": str(exc)})
            return
        self.player_time_label.configure(
            text=(
                f"{format_playback_time(target_ms)} / "
                f"{format_playback_time(length)}"
            )
        )
        self._schedule_player_poll()

    def _on_seek_press(self, _event: Any) -> None:
        self._player_slider_dragging = True

    def _on_seek_release(self, _event: Any) -> None:
        self._player_slider_dragging = False

    # ------------------------------------------------------------------
    # Resizable player / videos list divider
    # ------------------------------------------------------------------
    def _max_player_width(self) -> int:
        try:
            panel_width = int(self.videos_panel.winfo_width())
        except Exception:
            panel_width = 0
        if panel_width <= 100:
            return 1200
        available = (
            panel_width
            - _MIN_VIDEOS_LIST_WIDTH
            - _DIVIDER_COLUMN_WIDTH
            - _PANEL_PADDING_ALLOWANCE
        )
        return max(_MIN_PLAYER_WIDTH, available)

    def _set_player_width(self, width: int) -> None:
        max_width = self._max_player_width()
        clamped = max(
            _MIN_PLAYER_WIDTH, min(max_width, int(width))
        )
        if clamped == self._player_width:
            return
        self._player_width = clamped
        self.videos_panel.grid_columnconfigure(2, minsize=clamped)
        self.player_panel.configure(width=clamped)
        self.player_title_label.configure(
            wraplength=max(120, clamped - 24)
        )

    def _on_divider_press(self, event: Any) -> None:
        self._divider_drag_start_x = int(getattr(event, "x_root", 0))
        self._divider_drag_start_width = self._player_width

    def _on_divider_motion(self, event: Any) -> None:
        if self._divider_drag_start_x is None:
            return
        dx = int(getattr(event, "x_root", 0)) - self._divider_drag_start_x
        self._set_player_width(self._divider_drag_start_width - dx)

    def _on_divider_release(self, event: Any) -> None:
        self._divider_drag_start_x = None
        self.settings.player_width = self._player_width

    def _on_videos_panel_configure(self, event: Any) -> None:
        if getattr(event, "width", 0) <= 100:
            return
        max_width = self._max_player_width()
        if self._player_width > max_width:
            self._set_player_width(max_width)

    # ------------------------------------------------------------------
    # Download progress / errors
    # ------------------------------------------------------------------
    def _on_stop_clicked(self) -> None:
        self.controller.cancel_download()

    def _on_retry_clicked(self) -> None:
        count = self.controller.retry_failed()
        if count == 0:
            self.status_label.configure(text="Nothing to retry.")
        else:
            self.status_label.configure(
                text=f"Retrying {count} failed operation(s)..."
            )
        if not self.controller.has_failed_operations():
            self.retry_button.configure(state="disabled")

    def _handle_download_state(self, payload: dict[str, Any]) -> None:
        active = bool(payload.get("active"))
        if active:
            channel = payload.get("channel")
            if channel:
                self.current_channel_label.configure(
                    text=f"Channel: @{channel}"
                )
            cancelling = bool(payload.get("cancelling"))
            self.stop_button.configure(
                state="disabled" if cancelling else "normal"
            )
        else:
            self.stop_button.configure(state="disabled")
            self.current_video_label.configure(text="Video: —")
            self.current_filename_label.configure(text="File: —")
            self.speed_label.configure(text="Speed: —")
            self.video_progress.set(0)

    def _handle_progress(self, payload: dict[str, Any]) -> None:
        channel = payload.get("channel")
        if channel:
            self.current_channel_label.configure(text=f"Channel: @{channel}")
        video_id = payload.get("video_id")
        self.current_video_label.configure(text=f"Video: {video_id or '—'}")
        filename = payload.get("filename") or "—"
        self.current_filename_label.configure(text=f"File: {filename}")
        percent = payload.get("percent")
        if percent is None:
            self.video_progress.set(0)
        else:
            try:
                value = max(0.0, min(1.0, float(percent) / 100.0))
            except (TypeError, ValueError):
                value = 0.0
            self.video_progress.set(value)
        speed = payload.get("speed")
        self.speed_label.configure(text=f"Speed: {format_speed(speed)}")

    def _update_counts(self, done: int, total: int) -> None:
        self._batch_done = done
        self._batch_total = total
        self.counts_label.configure(text=f"Videos: {done} / {total}")
        self.overall_progress.set(
            0.0 if total <= 0 else max(0.0, min(1.0, done / total))
        )

    def _handle_sync_progress(self, payload: dict[str, Any]) -> None:
        event_type = payload.get("type")
        channel = payload.get("channel")
        if event_type == "scan_started":
            self.current_channel_label.configure(
                text=f"Channel: @{channel}"
            )
            self.current_video_label.configure(text="Video: —")
            self.current_filename_label.configure(text="File: —")
            self.speed_label.configure(text="Speed: —")
            self.video_progress.set(0)
            self.counts_label.configure(text="Videos: scanning...")
        elif event_type == "scan_complete":
            total = int(payload.get("total") or 0)
            if channel:
                self.current_channel_label.configure(
                    text=f"Channel: @{channel}"
                )
            self._update_counts(0, total)
        elif event_type == "video_started":
            total = int(payload.get("total") or 0)
            done = int(payload.get("downloaded_count") or 0)
            if channel:
                self.current_channel_label.configure(
                    text=f"Channel: @{channel}"
                )
            self.current_video_label.configure(
                text=(
                    f"Video: {payload.get('video_id')} "
                    f"({payload.get('index')}/{total})"
                )
            )
            self.current_filename_label.configure(text="File: —")
            self.speed_label.configure(text="Speed: —")
            self.video_progress.set(0)
            self._update_counts(done, total)
        elif event_type == "video_finished":
            total = int(payload.get("total") or 0)
            done = int(payload.get("downloaded_count") or 0)
            self._update_counts(done, total)
        elif event_type == "cancelled":
            total = int(payload.get("total") or 0)
            done = int(payload.get("downloaded_count") or 0)
            self._update_counts(done, total)
        elif event_type == "scan_failed":
            self.counts_label.configure(text="Videos: —")

    def _handle_error(self, payload: dict[str, Any]) -> None:
        message = payload.get("message") or ""
        if message:
            existing = self.error_textbox.get("1.0", "end-1c")
            combined = f"{existing}\n{message}" if existing else message
            self.error_textbox.delete("1.0", "end")
            self.error_textbox.insert("1.0", combined)
            self.error_textbox.see("end")
        self.retry_button.configure(
            state="normal" if self.controller.has_failed_operations() else "disabled"
        )
