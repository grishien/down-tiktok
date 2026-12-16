# TikTok Archive

A Windows desktop application for downloading, organizing, and managing TikTok video archives.

The application will support multiple TikTok channels, incremental downloads, new-video detection, download progress, and local archive browsing.

## Planned Technology Stack

- Python 3.12+
- CustomTkinter — desktop UI
- yt-dlp — TikTok metadata extraction and downloading
- SQLite — application metadata and download history
- pathlib — filesystem operations
- threading / queue — background downloads and UI updates

## Project Structure

```text
project/
├── app.py
├── requirements.txt
├── roadmap.md
├── .gitignore
├── media/              # Downloaded videos, one folder per channel
├── data/               # SQLite database (archive.db)
└── src/
    ├── core/           # Download engine and archive logic
    ├── ui/             # CustomTkinter interface
    └── database/       # SQLite persistence
```

## Status

Phase 0 — Project Initialization is complete. Functional modules are implemented in the following phases described in `roadmap.md`.

## Setup

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```
