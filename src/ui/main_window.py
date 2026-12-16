"""CustomTkinter main window for the TikTok Archive desktop application."""

from __future__ import annotations

import gc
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

_SELECTED_COLOR = ("gray75", "gray30")
_NORMAL_COLOR = "transparent"
_NEW_COLOR = ("#b45309", "#fbbf24")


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
            channels_panel, width=470, height=360
        )
        self.channels_frame.grid(
            row=2, column=0, sticky="nsew", padx=6, pady=(0, 6)
        )

        videos_panel = ctk.CTkFrame(content)
        videos_panel.grid(row=0, column=1, sticky="nsew")
        videos_panel.grid_rowconfigure(1, weight=1)
        videos_panel.grid_columnconfigure(0, weight=1)
        videos_header = ctk.CTkFrame(videos_panel, fg_color="transparent")
        videos_header.grid(row=0, column=0, sticky="ew", padx=8, pady=(8, 4))
        videos_header.grid_columnconfigure(0, weight=1)
        self.video_count_label = ctk.CTkLabel(
            videos_header,
            text="Downloaded videos: 0",
            font=ctk.CTkFont(size=14, weight="bold"),
        )
        self.video_count_label.grid(row=0, column=0, sticky="w")
        self.sort_button = ctk.CTkButton(
            videos_header,
            text=self._sort_button_text(),
            width=150,
            command=self.toggle_sort,
        )
        self.sort_button.grid(row=0, column=1, sticky="e")
        self.videos_frame = ctk.CTkScrollableFrame(videos_panel, height=360)
        self.videos_frame.grid(
            row=1, column=0, sticky="nsew", padx=6, pady=(0, 6)
        )

        # Download progress panel.
        progress_panel = ctk.CTkFrame(self)
        progress_panel.grid(row=3, column=0, sticky="ew", padx=12, pady=6)
        progress_panel.grid_columnconfigure(0, weight=1)
        progress_panel.grid_columnconfigure(1, weight=1)
        self.current_channel_label = ctk.CTkLabel(
            progress_panel, text="Channel: —", anchor="w"
        )
        self.current_channel_label.grid(
            row=0, column=0, sticky="w", padx=10, pady=(8, 2)
        )
        self.current_video_label = ctk.CTkLabel(
            progress_panel, text="Video: —", anchor="w"
        )
        self.current_video_label.grid(
            row=0, column=1, sticky="w", padx=10, pady=(8, 2)
        )
        self.current_filename_label = ctk.CTkLabel(
            progress_panel, text="File: —", anchor="w"
        )
        self.current_filename_label.grid(
            row=1, column=0, columnspan=2, sticky="w", padx=10, pady=2
        )
        self.video_progress = ctk.CTkProgressBar(progress_panel)
        self.video_progress.grid(
            row=2, column=0, columnspan=2, sticky="ew", padx=10, pady=4
        )
        self.video_progress.set(0)
        self.speed_label = ctk.CTkLabel(
            progress_panel, text="Speed: —", anchor="w"
        )
        self.speed_label.grid(
            row=3, column=0, sticky="w", padx=10, pady=2
        )
        self.counts_label = ctk.CTkLabel(
            progress_panel, text="Videos: —", anchor="e"
        )
        self.counts_label.grid(row=3, column=1, sticky="e", padx=10, pady=2)
        self.overall_progress = ctk.CTkProgressBar(progress_panel)
        self.overall_progress.grid(
            row=4, column=0, columnspan=2, sticky="ew", padx=10, pady=4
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
            row=5, column=0, sticky="w", padx=10, pady=(4, 10)
        )
        self.retry_button = ctk.CTkButton(
            progress_panel,
            text="Retry Failed",
            width=130,
            command=self._on_retry_clicked,
            state="disabled",
        )
        self.retry_button.grid(
            row=5, column=1, sticky="e", padx=10, pady=(4, 10)
        )

        # Error log and status bar.
        errors_panel = ctk.CTkFrame(self)
        errors_panel.grid(row=4, column=0, sticky="ew", padx=12, pady=(0, 6))
        errors_panel.grid_columnconfigure(0, weight=1)
        ctk.CTkLabel(errors_panel, text="Errors", anchor="w").grid(
            row=0, column=0, sticky="w", padx=10, pady=(6, 0)
        )
        self.error_textbox = ctk.CTkTextbox(errors_panel, height=70)
        self.error_textbox.grid(
            row=1, column=0, sticky="ew", padx=10, pady=(2, 8)
        )
        self.status_label = ctk.CTkLabel(
            self, text="Ready", anchor="w"
        )
        self.status_label.grid(
            row=5, column=0, sticky="ew", padx=14, pady=(0, 10)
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
        return {0: 120, 1: 150, 2: 72, 3: 62, 4: 62}.get(column, 60)

    @staticmethod
    def _note_preview(notes: str, max_chars: int = 26) -> str:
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

    def _build_video_row(self, video: VideoRow) -> None:
        row = ctk.CTkFrame(self.videos_frame, fg_color="transparent")
        row.pack(fill="x", pady=2)
        filename_label = ctk.CTkLabel(
            row, text=video.filename, anchor="w"
        )
        filename_label.pack(side="left", fill="x", expand=True, padx=(4, 6))
        date_label = ctk.CTkLabel(
            row, text=video.publication_date, width=90, anchor="center"
        )
        date_label.pack(side="left", padx=4)
        size_label = ctk.CTkLabel(
            row, text=format_file_size(video.filesize), width=75, anchor="e"
        )
        size_label.pack(side="left", padx=4)
        open_button = ctk.CTkButton(
            row,
            text="Open",
            width=60,
            command=lambda path=video.filepath: self.controller.open_video_file(
                path
            ),
        )
        open_button.pack(side="left", padx=(4, 2))
        folder_button = ctk.CTkButton(
            row,
            text="Folder",
            width=64,
            command=lambda path=video.filepath: self.controller.open_video_folder(
                path
            ),
        )
        folder_button.pack(side="left", padx=(2, 2))
        self.video_rows.append(
            {
                "row": row,
                "filename_label": filename_label,
                "date_label": date_label,
                "size_label": size_label,
                "open_button": open_button,
                "folder_button": folder_button,
                "video": video,
            }
        )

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
