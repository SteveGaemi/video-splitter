# Video Splitter

Splits large QuickTime/MP4 videos into parts no bigger than a chosen size, without re-encoding. Video, audio and all metadata (including Apple camera metadata tracks) are copied byte-for-byte. Parts can be rejoined into a file whose headers, metadata and samples match the original.

- `video_splitter_app.py`: the window app
- `movsplit.py`: splitter, rejoiner and comparer (also a command-line tool)
- `tests/test_movsplit.py`: split/verify/rejoin/compare check on a synthetic clip
- `roundtrip_test.py`: the same check on a real video, with optional ffmpeg decoding

GitHub Actions builds `VideoSplitter.exe` (Windows) and `Video Splitter.app` (macOS 11+, Intel and Apple Silicon) on every push.

## Command-line use

The window app is the usual way in. `movsplit.py` does the same work from a terminal, which is handy for scripting or for checking files in bulk. Any Python 3.9+ works; no packages and no Tk are needed for the command line.

Run the commands from the folder holding `movsplit.py`. Quote paths that contain spaces.

Split a recording into parts of at most 200 MB:

```bash
python3 movsplit.py split "/path/to/IMG_0033.MOV" --size 200MB
```

The parts (`IMG_0033_part01.MOV`, `_part02`, …) go into a new `split/` folder beside the original. Use `--out "/some/other/folder"` to send them elsewhere.

Verify that the parts rebuild the original exactly. Give the original and any one part; the rest are found automatically:

```bash
python3 movsplit.py verify "/path/to/IMG_0033.MOV" "/path/to/split/IMG_0033_part01.MOV"
```

It prints `MATCH` or `MISMATCH` and exits 0 or 1, so it can be used in a script.

Rejoin the parts into a single file. Again, any one part is enough:

```bash
python3 movsplit.py join "/path/to/split/IMG_0033_part01.MOV"
```

The result is written as `rejoined_<original name>` beside the parts, unless `--out` says otherwise.

Compare any two files sample by sample, for example an original against a rejoined copy:

```bash
python3 movsplit.py compare "/path/to/IMG_0033.MOV" "/path/to/split/rejoined_IMG_0033.MOV"
```

Notes:

- `--size` takes `500MB`, `2GB` or `1.5GB`, and is a strict maximum: no part ever exceeds it. Only `MB` and `GB` are understood, and a bare number such as `2` means gigabytes.
- The smallest workable size is the span between two keyframes (about 2.5 MB for 1080p60 iPad recordings). Smaller requests are refused with a message.
- `python3 movsplit.py split --help` lists the options for any subcommand.

## Other documents

- `DEPENDENCIES.md`: what the apps bundle, and what is needed to run, build or test them
- `PATCH_NOTES.md`: version history and known limitations
