# TightSpace

TightSpace is a Windows desktop utility (Python 3.11+, PyQt6) that extracts large ZIP/ZIP64 archives even when your drive does not have enough free space to hold both the archive and the extracted files simultaneously.

## Folder Structure

```text
tightspace/
├── __init__.py          # Package version and public exports
├── constants.py         # 500 MB safety margin, chunk size, signatures, Windows reserved names
├── exceptions.py        # Typed exception hierarchy
├── models.py            # EntryRecord, JournalData, SimulationResult, ProgressEvent
├── validation.py        # Zip Slip, Windows names, ADS, symlinks, duplicates, conflicts
├── volume.py            # Win32 volume GUID resolution (mount points & junctions) + free space
├── locking.py           # Exclusive CreateFileW (dwShareMode=0) on Windows, flock on POSIX
├── journal.py           # Immutable base manifest + append-only fsynced NDJSON state log
├── zip_format.py        # ZIP/ZIP64 central directory, local header parser, overlap checks
├── engine.py            # Decoupled extraction engine (Safe, Space-Saver, Resume)
└── ui/
    ├── __init__.py
    ├── theme.py         # Windows-native QSS stylesheet
    ├── worker.py        # QThread wrappers for inspection & extraction
    ├── dialogs.py       # DELETE confirmation modal & Safe Mode entry selector
    └── main_window.py   # PyQt6 main window
tests/
├── __init__.py
├── helpers.py           # Builders for valid, ZIP64, data-descriptor, corrupt & malicious ZIPs
├── test_validation.py
├── test_safe_mode.py
├── test_space_saver.py
├── test_resume.py
├── test_safety.py
├── test_volume_and_lock.py
├── test_journal_scaling.py
└── test_temp_collisions.py
.github/workflows/build.yml
main.py
requirements.txt
tightspace.spec
README.md
```

## Extraction Modes

1. **Safe Mode (default)**
   - Never modifies or deletes the source ZIP.
   - Allows extracting to a different drive and choosing specific entries.
   - Uses exclusively created, unpredictable temp files (`.ts-<hex>.tmp`) that never collide with archive entries or pre-existing files, and never deletes files it did not create.

2. **Space-Saver Mode (destructive)**
   - Permanently truncates and deletes the source ZIP as files are extracted from the highest `header_offset` backward.
   - Requires the ZIP and destination folder to resolve to the **exact same actual storage volume** via Windows `GetVolumePathNameW` + `GetVolumeNameForVolumeMountPointW` (catches NTFS junctions and mounted volumes sharing a drive letter).
   - Warns that hardware or filesystem faults during truncation can make recovery impossible and requires typing `DELETE`.
   - Runs a full integrity test (decompress + CRC32 without writing) and a full space simulation keeping a **500 MB safety margin** before touching the archive.
   - Acquires an exclusive Windows file lock (`dwShareMode = 0`) so other programs cannot alter the ZIP while running.

## Space-Saver Algorithm & Append-Only Journal

Entries are sorted by descending local `header_offset` (position from the end of the ZIP, not file size).

- **Base manifest (written once, O(N))**: `<archive>.tightspace-journal.json` stores archive/destination fingerprints and the full entry list atomically before any ZIP modification.
- **State log (append-only, O(1) per transition)**: `<archive>.tightspace-journal.json.log` records one small fsynced NDJSON line per state change (`part`, `part_clear`, `state`, `complete`).
- **Temporary files**: created exclusively (`O_CREAT | O_EXCL`) with unpredictable `.ts-<24 hex>.tmp` names verified not to match any entry in the archive. Each temp path is logged before writing bytes so only session-created or journal-recorded temp files are ever removed.

States:
1. `pending` — initial state recorded once in the base manifest.
2. `verified` — streamed in 1 MiB chunks (Stored or raw Deflate `wbits=-15`) into an exclusive temp file, size and CRC32 checked, flushed and `fsync`ed.
3. `committed` — atomically renamed to its final path without overwriting, parent directory flushed.
4. `truncated` — ZIP truncated to `entry.header_offset` only if currently longer (never extended), `fsync`ed, and live free space re-read.

Once every entry reaches `truncated`, the lock is released and the empty ZIP stub, state log, and base journal manifest are deleted.

## Resume & Crash Recovery

- Replays `<archive>.tightspace-journal.json.log` onto the base manifest — never re-opens the shortened ZIP with `zipfile`.
- Safely ignores a half-written/truncated final line in the state log (and trims it before appending new records), while rejecting corruption on earlier lines.
- Confirms archive path, destination folder, volume IDs, prefix SHA-256 fingerprint, and remaining local file header hashes.
- If a `verified` entry already has its final file on disk, size and CRC32 are checked; when they match, the entry is marked `committed` **without overwriting**.
- On resume, only temp files explicitly recorded in the journal (and strictly inside the destination folder) are eligible for cleanup.

## Running Tests

```bash
python -m pip install -r requirements.txt
pytest -v
```

## Building a Single Windows EXE (PyInstaller)

```bash
pip install -r requirements.txt pyinstaller
pyinstaller --onefile --windowed --name TightSpace --clean main.py
```

Or using the included spec file:

```bash
pyinstaller tightspace.spec
```

The standalone executable is written to `dist/TightSpace.exe`.

## GitHub Actions CI

`.github/workflows/build.yml` runs on every push to `main` and manually via `workflow_dispatch` on `windows-latest` with Python 3.11:

1. Installs `requirements.txt` and `pyinstaller`.
2. Runs `pytest -v`.
3. Builds `dist/TightSpace.exe` **only if all tests pass**.
4. Uploads `dist/TightSpace.exe` as the artifact named `TightSpace-windows`.
