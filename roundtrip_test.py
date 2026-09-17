"""Round-trip test: split a video, rejoin the parts, and prove nothing changed.

    python3 roundtrip_test.py VIDEO --size 200MB --work DIR [--decode]

Checks, in order:
  1. Every part is within the size limit.
  2. movsplit: the rejoined file's headers/metadata boxes are byte-identical to
     the original and every sample of every track has identical bytes.
  3. ffprobe (independent reader): per stream, the packet list (timestamps,
     duration, size, keyframe flag, SHA-256 of the data) is identical.
  4. --decode: ffmpeg decodes the original, the rejoined file and every part.
     Decoded video frames (MD5 per frame) and decoded audio (SHA-256 of the
     PCM) must match; parts must decode without errors and, laid end to end,
     must show exactly the original's frames.
"""

import argparse
import hashlib
import os
import subprocess
import sys

import movsplit


def run(cmd):
    return subprocess.run(cmd, check=True, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE).stdout


def packet_lists(path):
    out = run(["ffprobe", "-v", "error", "-show_data_hash", "SHA256",
               "-show_entries", "packet=stream_index,pts,dts,duration,size,flags,data_hash",
               "-of", "csv=p=0", path]).decode()
    streams = {}
    for line in out.splitlines():
        fields = line.split(",")
        streams.setdefault(fields[0], []).append(line)
    return streams


def video_frame_hashes(path):
    out = run(["ffmpeg", "-v", "error", "-xerror", "-i", path, "-map", "0:v:0",
               "-f", "framemd5", "-"]).decode()
    return [l.rsplit(",", 1)[1].strip() for l in out.splitlines()
            if l and not l.startswith("#")]


def audio_pcm(path):
    return run(["ffmpeg", "-v", "error", "-xerror", "-i", path, "-map", "0:a:0",
                "-c:a", "pcm_f32le", "-f", "f32le", "-"])


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("video")
    ap.add_argument("--size", required=True)
    ap.add_argument("--work", required=True)
    ap.add_argument("--decode", action="store_true")
    args = ap.parse_args()

    target = movsplit.parse_size(args.size)
    name = os.path.basename(args.video)
    split_dir = os.path.join(args.work, "split")
    failures = []

    def check(ok, label):
        print(("  PASS  " if ok else "  FAIL  ") + label)
        if not ok:
            failures.append(label)

    print("== %s, target %s" % (name, args.size))
    parts = movsplit.split_file(args.video, target, split_dir,
                                log=lambda m: print("  " + m),
                                confirm_overwrite=lambda existing: True)
    if not parts:
        print("  (not split)")
        return 0
    check(all(os.path.getsize(p) <= target for p in parts),
          "all %d parts are within %s" % (len(parts), args.size))

    rejoined = os.path.join(args.work, "rejoined_" + name)
    movsplit.join_parts(parts[0], rejoined, log=lambda m: print("  " + m))
    print("  movsplit compare:")
    check(movsplit.compare_files(args.video, rejoined, log=lambda m: print("    " + m)),
          "rejoined file matches original (headers, metadata, every sample)")

    a, b = packet_lists(args.video), packet_lists(rejoined)
    check(sorted(a) == sorted(b), "ffprobe sees the same %d streams" % len(a))
    for s in sorted(a):
        check(a[s] == b.get(s), "ffprobe stream %s: %d packets identical (timestamps, "
              "flags, size, SHA-256)" % (s, len(a[s])))

    if args.decode:
        print("  decoding (this takes a while)...")
        orig_v = video_frame_hashes(args.video)
        check(orig_v == video_frame_hashes(rejoined),
              "decoded video: all %d frames identical (original vs rejoined)" % len(orig_v))
        part_v = []
        for p in parts:
            part_v += video_frame_hashes(p)
        check(part_v == orig_v, "decoded video: parts decode cleanly and together show "
              "exactly the original's %d frames (%d shown)" % (len(orig_v), len(part_v)))
        orig_a = audio_pcm(args.video)
        check(hashlib.sha256(orig_a).digest() == hashlib.sha256(audio_pcm(rejoined)).digest(),
              "decoded audio identical, original vs rejoined (%d samples)" % (len(orig_a) // 4))
        part_a = b"".join(audio_pcm(p) for p in parts)
        same = part_a == orig_a
        detail = "%d vs %d samples" % (len(part_a) // 4, len(orig_a) // 4)
        check(same, "decoded audio: parts end to end match the original (%s)" % detail)

    print("== %s: %s" % (name, "ALL CHECKS PASSED" if not failures else
                          "%d CHECK(S) FAILED" % len(failures)))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
