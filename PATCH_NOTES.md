# Video Splitter: Patch Notes

Newest first. The version number is shown in the app's title bar.

How to read the entries:
- **Fixed** — a bug that was present in earlier versions, and what it meant for files made with them.
- **Changed** — a difference you will notice while using the app.
- **Tested** — what was checked for that release.

---

## 1.0.1 — 2026-09-29

**Fixed: false "the parts do not match" report on videos over 4 GB.**
Splitting a video larger than 4 GB produced correct parts, but the automatic check afterwards reported a mismatch.

- *What went wrong:* videos over 4 GB record the position of each frame in a 64-bit table. Each part is smaller, so its positions fit in a 32-bit table, and the parts used the smaller one. The check compared the two formats and treated the difference as a problem, even though every frame, audio packet and piece of metadata was identical.
- *Effect on files made with version 1.0:* none. Their parts are correct and rejoin correctly. Only the message was wrong, and version 1.0.1 confirms those parts as matching.
- *The fix:* parts now keep the original's table format, and the check treats the two formats as equivalent.
- *Found by:* splitting `data/REP01_Baseline_ipad2.MOV` (6.68 GB), the first test file over 4 GB.

**Tested**
- REP01_Baseline_ipad2.MOV (6.68 GB, 10.9 min) at 4 GB: 2 parts (4.00 GB + 2.68 GB), rebuilt the original exactly. First file to use 64-bit positions.
- REP01_Baseline_ipad2.MOV at 2 GB: 4 parts, rejoined and fully decoded. All 39,095 video frames and all audio identical, both in the rejoined file and in the parts played end to end.
- All 8 CAM_2 recordings at 40 MB and 150 MB: 11 splits, all passed, up to 22 parts.
- All earlier tests re-run to confirm the fix broke nothing.
- The existing parts in `data/pilot/CAM_1_split/` (IMG_0033 at 200 MB) confirmed to rebuild the original exactly.
- The packaged Mac app tested on the 6.68 GB file, natively and in Intel mode.

---

## 1.0 — 2026-09-17

First release. Splits a video into parts no larger than a size you choose, without re-encoding, and rejoins them.

**Features**
- Window app for macOS 11+ (Intel and Apple Silicon) and Windows 10/11. Nothing to install.
- Split one video or every video in a folder.
- Maximum part size in MB or GB. No part is ever over the limit.
- Video, audio and all metadata copied byte-for-byte. Originals never modified.
- Videos already within the limit are skipped.
- After splitting, the app checks that the parts rebuild the original exactly.
- "Rejoin Parts…" rebuilds the full video from its parts.

**Notes on how it works**
- Cuts are made at keyframes, about one per second in these recordings, so parts are slightly under the size you choose.
- Neighbouring parts share a fraction of a second of video and audio so that each part plays on its own. The parts therefore add up to slightly more than the original.
- The iPhone/iPad crash-recovery records stored inside a recording are not copied; no track uses them.
- ffmpeg is not used: its stream copy damages the Apple camera metadata.

**Tested**
- IMG_0033 (855 MB) and IMG_0036 (807 MB) at 200 MB, and IMG_0030 at 30 MB: parts rejoined and compared with the original by structure, by every sample's bytes, by ffprobe's packet listing, and by decoding every frame and all audio. All identical.
- All 8 CAM_1 files at 12 MB, 40 MB, 150 MB, 300 MB and 1 GB: 17 splits, all passed, up to 74 parts.
- Apple's video framework opens the parts, keeps the camera and lens information, and decodes each part's start.

---

## Known limitations

- The apps are not signed with an Apple Developer ID or a Windows certificate, so each computer shows a security warning the first time. The guides explain how to get past it.
- Only QuickTime/MP4 videos (`.mov`, `.mp4`, `.m4v`). Files that store media outside the file, fragmented MP4 files, and files with multi-entry edit lists are refused with a message rather than split.
- The smallest possible part is the stretch between two keyframes, about 2.5 MB for these recordings. The app says so if the requested size is too small.

---

## Dependencies

As of version 1.0.1, checked 2026-12-10. Each layer is separate: a collaborator running the app needs nothing from the layers below.

### Running the app (collaborators)

**Nothing to install.** Everything the app needs is inside it:

| Bundled | Version |
|---|---|
| Python runtime | 3.13.15 |
| Tcl/Tk (window toolkit) | as supplied with that Python |
| OpenSSL library (`libcrypto`), used by Python's `hashlib` | as supplied with that Python |
| Python standard-library modules | as supplied with that Python |

Only the operating system is required: macOS 11 or later (Intel or Apple Silicon), or 64-bit Windows 10/11. No Python, no FFmpeg, no administrator rights.

### Running from source

Python 3.9 or later, with no packages to install. The two shipped files import only the standard library:

`argparse`, `bisect`, `ctypes`, `fractions`, `glob`, `hashlib`, `json`, `os`, `queue`, `re`, `struct`, `sys`, `threading`, `tkinter`, `traceback`

- The window app needs a working `tkinter`. On macOS, Apple's built-in `/usr/bin/python3` ships Tk 8.5 and draws a blank window on current macOS; use Homebrew's `python@3.14` with `python-tk@3.14`.
- `movsplit.py` on the command line needs no `tkinter` and runs on Apple's built-in Python.
- There are no networking imports (no `socket`, `urllib`, `http`, `requests`), so the app cannot transmit anything. This is the basis for the security answers given to collaborating institutions.

### Building the apps

| Dependency | Purpose |
|---|---|
| PyInstaller 6.11 or later (below 7) | Packages the app into a single file or bundle |
| Python 3.13.15 from python.org (macOS) | Gives the Mac app Intel + Apple Silicon support and macOS 11 compatibility |
| GitHub Actions runners (`windows-latest`, `macos-latest`) | Build and test on real Windows and macOS |

### Running the tests

`ffmpeg` and `ffprobe` are used only by `roundtrip_test.py` and `tests/test_movsplit.py`, as an independent decoder to check the splitter's output. They are never used to split or rejoin anything, and are not part of the app. `tests/test_movsplit.py` skips its decoding checks if FFmpeg is not installed.
