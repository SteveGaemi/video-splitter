"""Build check: split, verify, rejoin and compare a synthetic open-GOP clip.

    python tests/test_movsplit.py

If ffmpeg is on PATH, also checks that the parts decode to exactly the
original's frames.
"""

import os
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
import movsplit  # noqa: E402

CLIP = os.path.join(HERE, "synthetic_open_gop.mov")


def frames(path):
    out = subprocess.run(["ffmpeg", "-v", "error", "-xerror", "-i", path, "-map", "0:v:0",
                          "-f", "framemd5", "-"], check=True, stdout=subprocess.PIPE).stdout
    return [l.rsplit(b",", 1)[1].strip() for l in out.splitlines()
            if l and not l.startswith(b"#")]


def main():
    work = tempfile.mkdtemp()
    try:
        for size in ("400KB", "700KB", "1.5MB"):
            target = {"KB": 1024, "MB": 1024 ** 2}[size[-2:]] * float(size[:-2])
            target = int(target)
            parts = movsplit.split_file(CLIP, target, os.path.join(work, size), log=print,
                                        confirm_overwrite=lambda e: True)
            assert len(parts) >= 2, "expected a split at %s" % size
            assert all(os.path.getsize(p) <= target for p in parts), "part over limit"
            assert movsplit.verify_parts(CLIP, parts[0]), "verify failed at %s" % size
            joined = os.path.join(work, size, "joined.mov")
            movsplit.join_parts(parts[-1], joined)
            assert movsplit.compare_files(CLIP, joined), "compare failed at %s" % size
            if shutil.which("ffmpeg"):
                original = frames(CLIP)
                assert frames(joined) == original, "joined decode differs"
                shown = [f for p in parts for f in frames(p)]
                assert shown == original, "parts show %d frames, original %d" % (
                    len(shown), len(original))
                print("decode check passed (%d frames)" % len(original))
            print("PASS at %s: %d parts" % (size, len(parts)))
    finally:
        shutil.rmtree(work, ignore_errors=True)
    print("ALL PASSED")


if __name__ == "__main__":
    main()
