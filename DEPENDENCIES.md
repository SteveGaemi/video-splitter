# Video Splitter: Dependencies

Version 1.0.1. Checked 2026-12-10 against the shipped apps and the source code.

This document answers two questions that come up repeatedly: *what does someone need installed to use this?* (nothing) and *what is inside the app?* (a Python runtime and a window toolkit, and nothing else). It is written so it can be handed to an IT or security reviewer as it stands.

The four layers below are independent. Someone running the app needs nothing from the layers under it.

---

## 1. Running the app — nothing to install

The packaged apps carry everything they need. No Python, no FFmpeg, no libraries, no administrator rights.

| Requirement | Detail |
|---|---|
| macOS | 11 (Big Sur) or later, Intel or Apple Silicon |
| Windows | 10 or 11, 64-bit |

### What is inside the Mac app

`Video Splitter.app`, 46 MB, version 1.0.1, all binaries universal (Intel + Apple Silicon):

| Component | Purpose |
|---|---|
| `Python.framework`, `python3.13` | The Python runtime the app is written in |
| `Tcl`, `Tk`, `_tcl_data`, `_tk_data` | The window toolkit that draws the interface |
| `libcrypto.3.dylib` | OpenSSL, used only for the SHA-256 checks the app runs on its own output |
| `base_library.zip`, `lib-dynload` | Python standard-library modules |

### What is inside the Windows app

`VideoSplitter.exe`, 11.6 MB, a single file:

| Component | Purpose |
|---|---|
| `python313.dll` | The Python runtime |
| `tcl86t.dll`, `tk86t.dll`, `_tkinter.pyd` | The window toolkit |
| `VCRUNTIME140.dll`, `ucrtbase` | Microsoft C runtime, required by Python |
| `libcrypto` | OpenSSL, used only for SHA-256 checks |

Nothing is written to Windows system folders or the registry, and nothing is installed on macOS beyond copying the app.

---

## 2. Running from source — Python only

Python 3.9 or later. **No packages to install**; there is no `requirements.txt` because there is nothing to put in it.

The two shipped files (`movsplit.py`, `video_splitter_app.py`) import only the Python standard library:

```
argparse  bisect  ctypes  fractions  glob  hashlib  json  os
queue  re  struct  sys  threading  tkinter  traceback
```

Notes:

- **The window app needs a working `tkinter`.** On macOS, Apple's built-in `/usr/bin/python3` ships Tk 8.5, which draws a blank window on current macOS. Use Homebrew's `python@3.14` together with `python-tk@3.14`. If Homebrew later upgrades `tcl-tk` on its own, `import tkinter` fails with `Library not loaded: .../libtcl9.0.dylib`; `brew reinstall python-tk@3.14` rebuilds it against the current Tcl/Tk. This happened on 2026-12-10 and was fixed that way (Tk 9.1).
- **The command-line tool needs no `tkinter`.** `movsplit.py` runs on Apple's built-in Python with no extra installation.
- **`ctypes` is used once,** to tell Windows the app is high-DPI aware so text is sharp. It is wrapped in a try/except and does nothing on macOS.

### No network capability

There are no networking imports: no `socket`, `urllib`, `http`, `ssl`, `requests`, or any cloud library. The app has no account, licence check, update check or telemetry, and works with the computer offline.

This is the basis for the security answers given to collaborating institutions, and it can be verified in a few seconds by reading the import list above, or by running:

```bash
grep -nE "import (socket|urllib|http|ssl|requests)" movsplit.py video_splitter_app.py
```

which returns nothing.

---

## 3. Building the apps

Builds run automatically on GitHub Actions from the private repository `SteveGaemi/video-splitter`.

| Dependency | Version | Purpose |
|---|---|---|
| PyInstaller | 6.11 or later, below 7 | Packages the app into one file (Windows) or bundle (macOS) |
| Python from python.org | 3.13.15, universal2 installer | Gives the Mac app Intel + Apple Silicon support and macOS 11 compatibility |
| GitHub-hosted runners | `windows-latest`, `macos-latest` | Build and test on real Windows and macOS machines |

The build steps are in `video_splitter/.github/workflows/build.yml`. Every build runs the splitter tests on both platforms, then launches the finished app and makes it split and check a clip before the app is published.

---

## 4. Running the tests

| Dependency | Used by | Purpose |
|---|---|---|
| `ffmpeg`, `ffprobe` | `roundtrip_test.py`, `tests/test_movsplit.py` | An independent decoder, used to confirm the splitter's output |

FFmpeg is **not part of the app** and is never used to split or rejoin anything. It serves as a second opinion: it lists every packet and decodes every frame of the original and of the parts so the two can be compared. `tests/test_movsplit.py` skips its decoding checks when FFmpeg is not installed.

This separation is deliberate. Testing showed that FFmpeg's stream copy discards the Apple camera metadata tracks, which is why the splitter has its own container code rather than calling FFmpeg.

---

## Summary for a reviewer

- A user installs nothing; the app is self-contained and runs offline.
- The app's own code is two Python files using only the standard library, with no third-party packages and no network capability.
- The only third-party code shipped is the Python runtime, the Tcl/Tk window toolkit and OpenSSL, all as published by python.org and packaged unchanged by PyInstaller.
- The source code can be provided for inspection on request.

See also: [Video Splitter Workflow.md](Video%20Splitter%20Workflow.md) for how the tool works and how it was validated, and [Video Splitter Patch Notes.md](Video%20Splitter%20Patch%20Notes.md) for the version history.
