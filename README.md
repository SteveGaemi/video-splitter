# Video Splitter

Splits large QuickTime/MP4 videos into parts no bigger than a chosen size, without re-encoding. Video, audio and all metadata (including Apple camera metadata tracks) are copied byte-for-byte. Parts can be rejoined into a file whose headers, metadata and samples match the original.

- `video_splitter_app.py`: the window app
- `movsplit.py`: splitter, rejoiner and comparer (also a command-line tool)
- `tests/test_movsplit.py`: split/verify/rejoin/compare check on a synthetic clip
- `roundtrip_test.py`: the same check on a real video, with optional ffmpeg decoding

GitHub Actions builds `VideoSplitter.exe` (Windows) and `Video Splitter.app` (macOS 11+, Intel and Apple Silicon) on every push.
