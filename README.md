# TikTok Archive

A Windows desktop application for downloading, organizing, and managing TikTok video archives.

It supports multiple TikTok channels, incremental downloads, new-video detection, download progress, safe cancellation, and local archive browsing.

## Technology Stack

- Python 3.12+
- CustomTkinter — desktop UI
- yt-dlp — TikTok metadata extraction and downloading
- python-vlc / VLC — embedded video playback in the desktop UI
- faster-whisper (via the sibling `mp4_transcribe` project) — optional video transcription
- SQLite — application metadata and download history
- pathlib — filesystem operations
- threading / queue — background downloads and UI updates

## Installation

Requirements: Windows 10/11, Python 3.12 or newer, an internet connection for TikTok operations, and VLC media player for embedded video playback. VLC is detected from standard Windows install locations (including a per-user install at `%LOCALAPPDATA%\Programs\VideoLAN\VLC`) or a `vlc/` folder in the project directory; you can also set `VLC_HOME`.

Transcription uses the sibling project `../mp4_transcribe` through its own `.venv\Scripts\python.exe` and `transcribe.py --json-result`. `faster-whisper` does not need to be installed in this project’s environment. Set `TIKTOK_TRANSCRIBER_DIR` if the transcription project lives elsewhere.

Open PowerShell in the project directory:

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

If PowerShell blocks the activation script, either allow script execution for the current session or call the virtual environment's Python directly:

```powershell
.venv\Scripts\python.exe -m pip install -r requirements.txt
```

## Running the Application

Double-click `run.bat` in Windows Explorer, or run it from a terminal:

```bat
run.bat
```

`run.bat` uses `.venv\Scripts\python.exe` when a virtual environment is present, otherwise it uses `python` from `PATH`, and pauses so any startup error remains visible.

To start without the launcher:

```powershell
.venv\Scripts\python.exe app.py
```

## Usage

1. **Add a channel**: enter `@username` or a TikTok profile URL in the top field and click **Add Channel**. The app creates a channel folder, scans the profile metadata only, and shows how many videos are new.
2. **Browse channels**: the left panel lists all channels discovered from `media/`, including folders placed there manually, with video count, total size, and a `● N new` indicator when unseen remote videos exist.
3. **Refresh**: select a channel and click **Refresh Channel**, or click **Refresh All** to check every channel for new videos without downloading them.
4. **Download / Update**: select a channel and click **Download / Update**. Only videos not already present locally are downloaded. Progress shows the current channel, video, filename, progress bars, downloaded/total counts, and speed. **Stop** safely cancels the current download.
5. **Errors and retries**: failures and access restrictions appear in the Errors panel. When an operation is retryable, click **Retry Failed**.
6. **Channel notes**: select a channel and click **Edit Notes** (or click the channel's Notes cell) to describe what the channel is about. Notes are shown in the **Notes** column of the channel list and saved in the archive database.
7. **Browse videos**: select a channel to see its videos with filename, transcript preview, publication date, and file size. Sort by date and use **Play** to play a video in the embedded player panel, or open the **More ▾** menu for **Open** (default external player), **Folder**, **Transcribe**, **Get/Renew Comments**, and **See Comments** (shown only when a comments file exists). **Open Folder** opens the channel directory. The player panel has Play/Pause and Stop controls, a draggable timeline, and shows playback position and duration. Drag the divider between the list and player to resize them.
8. **Transcribe**: open the **More ▾** menu on a video row and choose **Transcribe** to run the local faster-whisper project. The transcript is saved next to the video as a `.txt` file with the same filename stem. A truncated transcript preview appears in the video row; click it to open the full text dialog with a **Copy** button.
9. **Comments**: open the **More ▾** menu on a video row and choose **Get/Renew Comments** to download comments from TikTok and save them next to the video as `<filename>_comments.txt`. When the file exists, **See Comments** appears in the same menu; click it to view the comments in a popup with a **Copy** button. Renewing overwrites the comments file with fresh data.
10. **Remove a channel**: click **Remove Channel**. Removing a channel keeps media files unless you explicitly choose **Delete media and remove** in the confirmation dialog. Media is never deleted automatically.
11. **Window settings**: window size/position, sort preference, and player width are saved in `data/ui_settings.json` and restored on restart.

## Storage and Recovery

```text
project/
├── app.py
├── run.bat
├── requirements.txt
├── roadmap.md
├── README.md
├── .gitignore
├── media/
│   └── <channel_username>/
│       └── <DATE>-<TOPIC>-<VIDEO_ID>.<ext>
├── data/
│   ├── archive.db
│   ├── download_archive.json
│   └── ui_settings.json
├── src/
│   ├── core/           # Download engine, sync, filenames, archive
│   ├── ui/             # CustomTkinter window and controller
│   └── database/       # SQLite index and filesystem scanner
└── tests/
```

- Video filenames follow `<DATE>-<TOPIC>-<VIDEO_ID>.<ext>`, where DATE is the publication date formatted as `YYYY-MM-DD` (no time component). TOPIC is built from the first meaningful title/caption words, sanitized for Windows filesystems. The video ID keeps names unique and the original extension is preserved. Older files that include a time component are still recognized by the archive scanner.
- Channel notes are stored in the `notes` column of the SQLite `channels` table; existing databases are migrated automatically on startup.
- Transcript sidecars are plain UTF-8 `.txt` files placed next to each video with the same filename stem (for example `2026-12-15-topic-123.mp4` → `2026-12-15-topic-123.txt`). Existing sidecar files are loaded automatically when the video list refreshes.
- Comments sidecars are plain UTF-8 `.txt` files named `<video_stem>_comments.txt` next to the video (for example `2026-12-15-topic-123_comments.txt`). They are fetched through TikTok's web comment API using `curl-cffi`. If a video has no comments, no comments file is created and the **See Comments** button stays hidden.
- The filesystem is the source of truth. On startup the app scans `media/` and reconciles SQLite with the actual files, so manually added folders/videos are discovered and missing database rows are rebuilt.
- Deleting `data/archive.db` is recoverable: the next startup rescans `media/` and restores the archive index.
- Interrupted or cancelled downloads do not create database records for incomplete files. Partial `.part` files are ignored by the archive scan, and on restart the remaining missing videos are detected and downloaded again without re-downloading completed ones.
- If a previously downloaded file was deleted outside the app, the next refresh reports it as missing and the next update downloads it again.

## TikTok Access Restrictions

Common restriction reasons are shown in plain language:

- **Private video**: only approved viewers can access it, so it cannot be downloaded.
- **Deleted video**: the video no longer exists on TikTok.
- **Unavailable video**: it may have been removed or restricted.
- **Sign-in or verification required**: TikTok expects cookies, login, or captcha verification. Add cookies to yt-dlp or try again later.
- **Rate limiting (HTTP 429)**: TikTok is temporarily limiting requests. Wait a few minutes before retrying.
- **Region restriction**: the content is not available in your region.

Unavailable, deleted, private, or restricted videos are skipped without stopping the rest of a channel update, and failed scans never mark a channel as up to date.

## Tests

Run the full test suite (network calls are replaced with in-memory test backends):

```powershell
python -m unittest discover -s tests -v
```

## Status

All roadmap phases (0–5) are complete.
