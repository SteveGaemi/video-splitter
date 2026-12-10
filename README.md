# Video Splitter

Splits large QuickTime/MP4 videos into parts no bigger than a chosen size, without re-encoding. Video, audio and all metadata (including Apple camera metadata tracks) are copied byte-for-byte. Parts can be rejoined into a file whose headers, metadata and samples match the original.

- `video_splitter_app.py`: the window app
- `movsplit.py`: splitter, rejoiner and comparer (also a command-line tool)
- `tests/test_movsplit.py`: split/verify/rejoin/compare check on a synthetic clip
- `roundtrip_test.py`: the same check on a real video, with optional ffmpeg decoding

GitHub Actions builds `VideoSplitter.exe` (Windows) and `Video Splitter.app` (macOS 11+, Intel and Apple Silicon) on every push.

## Running the window app from source

The window app needs a Python with a working `tkinter`. On macOS, Apple's `/usr/bin/python3` ships Tk 8.5 and draws a blank window, so use Homebrew's:

```bash
brew install python@3.14 python-tk@3.14
```

Then, from the folder holding the two Python files:

```bash
/opt/homebrew/bin/python3.14 video_splitter_app.py
```

On macOS, double-clicking `Video Splitter.command` in the same folder runs exactly that. On Windows or Linux, any Python 3.9+ with tkinter works:

```bash
python video_splitter_app.py
```

The app prints nothing on startup; the window simply opens, and messages appear in its own log area. Output in the terminal means something went wrong.

There is also a non-interactive mode, used by the builds to test the packaged apps. It opens the window, splits a video through the window's own code path, checks the parts and exits 0 on success:

```bash
/opt/homebrew/bin/python3.14 video_splitter_app.py --selftest "<VIDEO>" <SIZE> "<OUTPUT FOLDER>"
```

where `<VIDEO>` is the full path of the video file to split, `<SIZE>` the maximum part size (e.g. `200MB`) and `<OUTPUT FOLDER>` the full path of the folder the parts are written to.

If `import tkinter` fails with `Library not loaded: .../libtcl9.0.dylib`, Homebrew has upgraded `tcl-tk` out from under `python-tk`. Rebuild it against the current version:

```bash
brew reinstall python-tk@3.14
```

## Command-line use

The window app is the usual way in. `movsplit.py` does the same work from a terminal, which is handy for scripting or for checking files in bulk. Any Python 3.9+ works; no packages and no Tk are needed for the command line.

The examples below call the script as `movsplit.py`, which works once you have changed into the folder that holds it:

```bash
cd "<FOLDER HOLDING movsplit.py>"
```

Without that step, give the full path to the script instead, for example `python3 "/Users/you/video_splitter/movsplit.py" split ...`.

Replace the angle-bracketed placeholders with your own values, and keep the quotes: paths often contain spaces. The videos being split normally live somewhere other than the script's folder, so the file placeholders are **full paths**, each beginning at the root of the disk (`/Users/...` on macOS, `C:\Users\...` on Windows). A path relative to the folder you are currently in also works, if you prefer to type less.

| Placeholder | Meaning |
|---|---|
| `<VIDEO>` | full path of the video file to split, or of the original to check against |
| `<SIZE>` | maximum size of each part, e.g. `500MB`, `2GB`, `1.5GB` |
| `<OUTPUT FOLDER>` | full path of the folder the parts or the rejoined file are written to |
| `<PART>` | full path of any one part file; its siblings are found automatically |
| `<FILE A>`, `<FILE B>` | full paths of the two files to compare |

Split a video into parts no larger than `<SIZE>`:

```bash
python3 movsplit.py split "<VIDEO>" --size <SIZE>
```

The parts are named after the original with `_part01`, `_part02`, … appended, and go into a new `split/` folder beside it. To send them elsewhere:

```bash
python3 movsplit.py split "<VIDEO>" --size <SIZE> --out "<OUTPUT FOLDER>"
```

Verify that the parts rebuild the original exactly. Give the original and any one part:

```bash
python3 movsplit.py verify "<VIDEO>" "<PART>"
```

It prints `MATCH` or `MISMATCH` and exits 0 or 1, so it can be used in a script.

Rejoin the parts into a single file. Again, any one part is enough:

```bash
python3 movsplit.py join "<PART>"
```

The result is written as `rejoined_<original name>` beside the parts, or into `<OUTPUT FOLDER>` if given:

```bash
python3 movsplit.py join "<PART>" --out "<OUTPUT FOLDER>"
```

Compare any two files sample by sample, for example an original against a rejoined copy:

```bash
python3 movsplit.py compare "<FILE A>" "<FILE B>"
```

Notes:

- `--size` takes `500MB`, `2GB` or `1.5GB`, and is a strict maximum: no part ever exceeds it. Only `MB` and `GB` are understood, and a bare number such as `2` means gigabytes.
- The smallest workable size is the span between two keyframes (about 2.5 MB for 1080p60 iPad recordings). Smaller requests are refused with a message.
- `python3 movsplit.py split --help` lists the options for any subcommand.

## Other documents

- `DEPENDENCIES.md`: what the apps bundle, and what is needed to run, build or test them
- `PATCH_NOTES.md`: version history and known limitations
