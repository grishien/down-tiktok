# TikTok Archive — Roadmap

## Project Goal

Build a Windows desktop application for downloading, organizing, and managing TikTok video archives.

The application must support multiple TikTok channels, incremental downloads, new-video detection, download progress, and local archive browsing.

### Technology Stack

- Python 3.12+
- CustomTkinter — desktop UI
- yt-dlp — TikTok metadata extraction and downloading
- SQLite — application metadata and download history
- pathlib — filesystem operations
- threading / queue — background downloads and UI updates

Keep the architecture simple. No web server, JavaScript, React, Docker, or unnecessary abstractions.

### Storage Structure

```text
project/
├── app.py
├── requirements.txt
├── roadmap.md
├── .gitignore
├── media/
│   ├── fabio_cristi/
│   │   ├── 2026-12-15-topic-123456.mp4
│   │   └── ...
│   └── another_author/
├── data/
│   └── archive.db
└── src/
    ├── core/
    ├── ui/
    └── database/
```

Actual implementation may adjust the source layout if justified.

### Video Filename Convention

`<DATE>-<TOPIC>-<VIDEO_ID>.mp4`

Rules:
- Use the publication date formatted as `YYYY-MM-DD` whenever available (no time component).
- Use the video title/caption to generate TOPIC.
- Extract the first 2–5 meaningful words.
- Remove filesystem-invalid characters.
- Normalize whitespace and special characters.
- Keep filenames reasonably short.
- If the publication date is unavailable, use `undated`.
- Never invent publication dates.
- Video ID must always be included to guarantee uniqueness.
- Preserve the original video file extension.

---

## Phase 0 — Project Initialization

- [x] Inspect the existing project directory and environment.
- [x] Initialize Git if not already initialized.
- [x] Create `.gitignore` (exclude virtual environments, caches, database files where appropriate, and downloaded media).
- [x] Create the initial project structure.
- [x] Create `requirements.txt`.
- [x] Create initial `README.md`.
- [x] Ask the human whether a Git remote should be configured.
- [x] If requested, configure the remote and verify its connection.
- [x] Create the initial commit.

**Commit:** `chore: initialize project`

## Phase 1 — Core Download Engine

Implement the downloading functionality independently of the UI.

- [x] Create a yt-dlp integration module.
- [x] Implement TikTok profile URL normalization (`@username` or full URL).
- [x] Implement channel metadata extraction.
- [x] Implement video metadata extraction (ID, title, caption, upload timestamp, duration, URL).
- [x] Implement video downloading.
- [x] Implement filename generation using the specified convention.
- [x] Implement filesystem-safe filename sanitization.
- [x] Implement channel-specific storage directories.
- [x] Implement download archive / duplicate prevention using video IDs.
- [x] Implement download resumption and retry handling.
- [x] Expose download progress information and download events.
- [x] Handle unavailable, deleted, private, and inaccessible videos gracefully.

**Commit:** `feat: implement TikTok download engine`

## Phase 2 — Local Archive and Database

Implement persistent archive management.

- [x] Create SQLite database and initialization logic.
- [x] Implement channel records.
- [x] Implement video records with metadata and download status.
- [x] Implement channel and video CRUD operations.
- [x] Implement filesystem scanning of the entire `media/` directory.
- [x] Detect existing channels and video files independently of the database.
- [x] Reconcile database records with actual filesystem contents.
- [x] Recover archive state after database loss or inconsistency.
- [x] Calculate channel video counts and total storage size.
- [x] Support channels added manually by placing folders inside `media/`.

**Commit:** `feat: implement local archive management`

## Phase 3 — New Video Detection and Synchronization

Implement incremental archive updates.

- [x] Implement metadata-only channel scanning without downloading video files.
- [x] Retrieve the currently available video IDs for a channel.
- [x] Compare remote video IDs against locally downloaded video IDs.
- [x] Calculate the number of new videos.
- [x] Store the last successful scan timestamp.
- [x] Implement manual channel refresh.
- [x] Implement refresh-all-channels.
- [x] Display new-video counts for existing channels.
- [x] Implement incremental downloading of missing videos.
- [x] Ensure existing videos are never downloaded again unnecessarily.
- [x] Handle incomplete scans and temporary TikTok failures without incorrectly marking a channel as up to date.

**Commit:** `feat: implement incremental synchronization`

## Phase 4 — Desktop UI

Implement the main Windows desktop interface using CustomTkinter.

### Main Window

- [x] Create the main application window.
- [x] Add a channel input field.
- [x] Add an Add Channel button.
- [x] Display all discovered channels from `media/`.
- [x] Display channel name, video count, and total size.
- [x] Display new-video indicators next to channel names.
- [x] Add a channel refresh action.
- [x] Add a refresh-all action.
- [x] Add a download/update action for individual channels.
- [x] Add a button to open the channel directory in Windows Explorer.
- [x] Add a channel removal action (never delete media without explicit confirmation).

### Channel Contents

- [x] Display the videos belonging to the selected channel.
- [x] Display filename, publication date, and file size.
- [x] Support sorting by publication date.
- [x] Support opening the video file or its containing folder.
- [x] Display the total number of downloaded videos.

### Download Progress

- [x] Display the currently downloading channel and video.
- [x] Display progress bars.
- [x] Display downloaded/total video counts when available.
- [x] Display download speed when available.
- [x] Display current video filename.
- [x] Implement Stop/Pause or safe cancellation of the current download.
- [x] Display errors and provide retry actions.
- [x] Ensure all downloads and metadata scans run outside the UI thread.
- [x] Use thread-safe event communication for UI updates.

### Application State

- [x] Load archive state on application startup.
- [x] Automatically scan the local filesystem on startup.
- [x] Persist window settings where useful.
- [x] Handle application shutdown during active downloads safely.

**Commit:** `feat: implement desktop application UI`

## Phase 5 — Final Integration and Usability

- [x] Integrate all application modules.
- [x] Verify adding a new channel.
- [x] Verify downloading an entire channel.
- [x] Verify filename generation and uniqueness.
- [x] Verify incremental downloading.
- [x] Verify new-video indicators.
- [x] Verify filesystem/database reconciliation.
- [x] Verify application restart and recovery after interruption.
- [x] Verify UI responsiveness during downloads and scans.
- [x] Improve error messages for common TikTok access restrictions.
- [x] Update README with installation and usage instructions.
- [x] Add a Windows launcher script (`run.bat`).

**Commit:** `feat: complete TikTok archive application`

## Implementation Rules

1. Complete phases sequentially. Do not start a phase until all its tasks are checked.
2. Commit after every completed phase.
3. Do not implement functionality ahead of its assigned phase.
4. Prefer simple, maintainable Python code over abstractions.
5. Do not introduce additional dependencies without a concrete reason.
6. Keep the UI responsive during all background operations.
7. The filesystem is the ultimate source of truth for downloaded media. SQLite is an index, not a replacement for actual files.
8. Use video IDs as the primary duplicate-detection mechanism.
9. Never delete downloaded videos automatically.
10. Do not assume TikTok exposes complete channel history or reliable metadata. Handle unavailable information gracefully.
11. Do not modify completed phases without a concrete reason.
12. Keep `roadmap.md` updated as tasks are completed.