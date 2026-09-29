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
