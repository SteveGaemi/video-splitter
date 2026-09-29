"""Split QuickTime/MP4 videos into size-limited parts without re-encoding.

The splitter works directly on the file's box structure instead of going
through ffmpeg. Every sample (video frame, audio packet, metadata sample) is
copied byte-for-byte, and every box that is not a sample table (sample
descriptions, camera metadata, track references, ...) is copied verbatim.
Only the sample tables, durations and edit lists are rebuilt for each part.

Parts are cut at video keyframes. Frames that display before the keyframe but
decode after it (leading pictures) stay in the earlier part, so every frame a
part shows can be decoded from that part alone. Audio and metadata tracks keep the samples that overlap the cut
(plus any pre-roll the codec needs), and an edit list hides the overlap, so
playback is gapless. Each part carries a small `free` box recording how many
leading samples it shares with the previous part, which lets `join` rebuild
the original sample sequence exactly.

Command line:
    python3 movsplit.py split  VIDEO --size 2GB [--out DIR]
    python3 movsplit.py join   PART01 [--out FILE]
    python3 movsplit.py verify ORIGINAL PART01
    python3 movsplit.py compare ORIGINAL OTHER
"""

import argparse
import bisect
import glob
import hashlib
import json
import os
import re
import struct
import sys
from fractions import Fraction

CONTAINERS = {b"moov", b"trak", b"mdia", b"minf", b"stbl", b"edts"}
# Sample-table boxes that are rebuilt; everything else in stbl is copied as-is.
TABLE_BOXES = {b"stts", b"ctts", b"stss", b"sdtp", b"stsz", b"stsc", b"stco",
               b"co64", b"sbgp", b"csgm", b"cslg"}
PASSTHROUGH_STBL = {b"stsd", b"sgpd"}
LAYOUT_BOXES = {b"stsc", b"stco", b"co64"}  # describe where bytes sit, not what they are

MANIFEST_MAGIC = b"RELOAD-VIDEO-SPLITTER\n"
MANIFEST_SIZE = 2048
COPY_BLOCK = 16 * 1024 * 1024


class SplitError(Exception):
    pass


# --------------------------------------------------------------------------
# Box tree
# --------------------------------------------------------------------------

class Box:
    __slots__ = ("type", "raw", "children")

    def __init__(self, typ, raw=None, children=None):
        self.type = typ
        self.raw = raw            # full box bytes for leaves
        self.children = children  # list of Box for containers

    @property
    def payload(self):
        size = struct.unpack_from(">I", self.raw, 0)[0]
        return self.raw[16:] if size == 1 else self.raw[8:]

    def find(self, typ):
        for c in self.children:
            if c.type == typ:
                return c
        return None

    def find_all(self, typ):
        return [c for c in self.children if c.type == typ]


def iter_boxes(buf, start, end):
    pos = start
    while pos + 8 <= end:
        size, typ = struct.unpack_from(">I4s", buf, pos)
        hdr = 8
        if size == 1:
            size = struct.unpack_from(">Q", buf, pos + 8)[0]
            hdr = 16
        elif size == 0:
            size = end - pos
        if size < hdr or pos + size > end:
            raise SplitError("Corrupt box %r at offset %d" % (typ, pos))
        yield typ, pos, hdr, size
        pos += size


def parse_tree(buf, start, end):
    out = []
    for typ, pos, hdr, size in iter_boxes(buf, start, end):
        if typ in CONTAINERS:
            out.append(Box(typ, children=parse_tree(buf, pos + hdr, pos + size)))
        else:
            out.append(Box(typ, raw=bytes(buf[pos:pos + size])))
    return out


def make_box(typ, payload):
    if len(payload) + 8 < 2 ** 32:
        return struct.pack(">I4s", len(payload) + 8, typ) + payload
    return struct.pack(">I4sQ", 1, typ, len(payload) + 16) + payload


def serialize(box, replace=None):
    """Serialize a box; `replace(box)` may return new full bytes for a leaf."""
    if box.children is not None:
        body = b"".join(serialize(c, replace) for c in box.children)
        return make_box(box.type, body)
    if replace is not None:
        new = replace(box)
        if new is not None:
            return new
    return box.raw


def scan_top_level(path):
    """Return [(type, offset, header_size, size)] for the file's top-level boxes."""
    boxes = []
    fsize = os.path.getsize(path)
    with open(path, "rb") as f:
        pos = 0
        while pos + 8 <= fsize:
            f.seek(pos)
            head = f.read(16)
            size, typ = struct.unpack_from(">I4s", head, 0)
            hdr = 8
            if size == 1:
                size = struct.unpack_from(">Q", head, 8)[0]
                hdr = 16
            elif size == 0:
                size = fsize - pos
            if size < hdr or pos + size > fsize:
                raise SplitError("%s: corrupt top-level box at offset %d"
                                 % (os.path.basename(path), pos))
            boxes.append((typ, pos, hdr, size))
            pos += size
    return boxes


# --------------------------------------------------------------------------
# Table codecs
# --------------------------------------------------------------------------

def rle(values):
    runs = []
    for v in values:
        if runs and runs[-1][1] == v:
            runs[-1][0] += 1
        else:
            runs.append([1, v])
    return runs


def expand_runs(runs):
    out = []
    for count, value in runs:
        out.extend([value] * count)
    return out


def u32s(buf, pos, n):
    return list(struct.unpack_from(">%dI" % n, buf, pos))


class Group:
    """A sample-to-group mapping (sbgp or Apple's compact csgm)."""

    def __init__(self, kind, header, grouping_type, per_sample, patterns=None,
                 index_bits=None):
        self.kind = kind                  # b"sbgp" or b"csgm"
        self.header = header              # version/flags (+ parameter) bytes kept verbatim
        self.grouping_type = grouping_type
        self.per_sample = per_sample      # group description index per sample
        self.patterns = patterns          # csgm: [(indices tuple, sample_count)]
        self.index_bits = index_bits

    def sliced(self, first, last):
        pats = slice_patterns(self.patterns, first, last) if self.patterns is not None else None
        return Group(self.kind, self.header, self.grouping_type,
                     self.per_sample[first:last], pats, self.index_bits)


def parse_sbgp(payload, n):
    version = payload[0]
    grouping_type = payload[4:8]
    pos = 8
    if version == 1:
        pos += 4
    header = payload[:pos]
    count = struct.unpack_from(">I", payload, pos)[0]
    vals = u32s(payload, pos + 4, count * 2)
    per_sample = expand_runs([(vals[2 * i], vals[2 * i + 1]) for i in range(count)])
    per_sample = (per_sample + [0] * n)[:n]
    return Group(b"sbgp", header, grouping_type, per_sample)


def encode_sbgp(group):
    runs = rle(group.per_sample)
    body = group.header + struct.pack(">I", len(runs))
    body += b"".join(struct.pack(">II", c, v) for c, v in runs)
    return make_box(b"sbgp", body)


def parse_csgm(payload, n):
    # Apple layout: version/flags, grouping_type, u32 reserved, u32 index size in
    # bits, u32 pattern_count, then (pattern_length, sample_count) u32 pairs and
    # finally the packed pattern indices, most significant bit first.
    if payload[0] != 0:
        raise SplitError("Unsupported csgm version %d" % payload[0])
    grouping_type = payload[4:8]
    header = payload[:12]
    bits, count = struct.unpack_from(">II", payload, 12)
    if bits not in (4, 8, 16, 32):
        raise SplitError("Unsupported csgm index size %d" % bits)
    pairs = u32s(payload, 20, count * 2)
    bitstream = int.from_bytes(payload[20 + 8 * count:], "big")
    total_bits = (len(payload) - 20 - 8 * count) * 8
    pos = 0
    mask = (1 << bits) - 1
    patterns = []
    for i in range(count):
        length, samples = pairs[2 * i], pairs[2 * i + 1]
        idx = []
        for _ in range(length):
            pos += bits
            idx.append((bitstream >> (total_bits - pos)) & mask)
        patterns.append((tuple(idx), samples))
    if pos > total_bits:
        raise SplitError("Truncated csgm box")
    per_sample = expand_patterns(patterns)
    per_sample = (per_sample + [0] * n)[:n]
    return Group(b"csgm", header, grouping_type, per_sample, patterns, bits)


def expand_patterns(patterns):
    out = []
    for idx, count in patterns:
        reps, rem = divmod(count, len(idx))
        out.extend(list(idx) * reps + list(idx[:rem]))
    return out


def rotate(idx, k):
    k %= len(idx)
    return idx[k:] + idx[:k]


def append_pattern(patterns, idx, count):
    if count <= 0:
        return
    if patterns:
        pidx, pcount = patterns[-1]
        if len(pidx) == len(idx) and rotate(pidx, pcount) == idx:
            patterns[-1] = (pidx, pcount + count)
            return
    patterns.append((idx, count))


def slice_patterns(patterns, first, last):
    out = []
    start = 0
    for idx, count in patterns:
        end = start + count
        lo, hi = max(first, start), min(last, end)
        if lo < hi:
            append_pattern(out, rotate(idx, lo - start), hi - lo)
        start = end
    return out


def encode_csgm(group):
    pats = group.patterns
    bits = group.index_bits
    body = group.header + struct.pack(">II", bits, len(pats))
    body += b"".join(struct.pack(">II", len(idx), c) for idx, c in pats)
    value, nbits = 0, 0
    for idx, _ in pats:
        for i in idx:
            value = (value << bits) | i
            nbits += bits
    pad = (-nbits) % 8
    body += (value << pad).to_bytes((nbits + pad) // 8, "big")
    return make_box(b"csgm", body)


def signed32(v):
    return v - (1 << 32) if v >= 1 << 31 else v


# --------------------------------------------------------------------------
# Movie model
# --------------------------------------------------------------------------

class Track:
    """Sample tables of one track, plus where each sample's bytes live."""

    def __init__(self, trak):
        self.trak = trak
        mdia = trak.find(b"mdia")
        minf = mdia.find(b"minf")
        stbl = minf.find(b"stbl")
        self.stbl = stbl
        self.handler = mdia.find(b"hdlr").payload[8:12]
        tkhd = trak.find(b"tkhd").payload
        self.track_id = struct.unpack_from(">I", tkhd, 20 if tkhd[0] == 1 else 12)[0]
        mdhd = mdia.find(b"mdhd").payload
        if mdhd[0] == 1:
            self.timescale, self.mdhd_duration = struct.unpack_from(">IQ", mdhd, 20)
        else:
            self.timescale, self.mdhd_duration = struct.unpack_from(">II", mdhd, 12)

        dref = minf.find(b"dinf")
        if dref is not None and dref.raw is not None:
            dpay = dref.raw[8:]
            for typ, pos, hdr, size in iter_boxes(dpay, 0, len(dpay)):
                if typ == b"dref":
                    body = dpay[pos + hdr:pos + size]
                    for etyp, epos, ehdr, esize in iter_boxes(body, 8, len(body)):
                        flags = struct.unpack_from(">I", body, epos + ehdr)[0] & 0xFFFFFF
                        if not flags & 1:
                            raise SplitError("Track %d stores media in an external file"
                                             % self.track_id)

        for child in stbl.children:
            if child.type not in TABLE_BOXES and child.type not in PASSTHROUGH_STBL:
                raise SplitError("Unsupported box '%s' in track %d"
                                 % (child.type.decode("latin1"), self.track_id))

        stsz = stbl.find(b"stsz").payload
        const, n = struct.unpack_from(">II", stsz, 4)
        self.n = n
        self.stsz_const = const
        self.sizes = [const] * n if const else u32s(stsz, 12, n)

        stts = stbl.find(b"stts").payload
        count = struct.unpack_from(">I", stts, 4)[0]
        vals = u32s(stts, 8, count * 2)
        self.durations = expand_runs([(vals[2 * i], vals[2 * i + 1]) for i in range(count)])
        if len(self.durations) != n:
            raise SplitError("Track %d: stts covers %d samples, expected %d"
                             % (self.track_id, len(self.durations), n))

        ctts_box = stbl.find(b"ctts")
        self.ctts = None
        self.ctts_header = None
        if ctts_box is not None:
            p = ctts_box.payload
            count = struct.unpack_from(">I", p, 4)[0]
            vals = u32s(p, 8, count * 2)
            self.ctts_header = p[:4]
            self.ctts = expand_runs([(vals[2 * i], vals[2 * i + 1]) for i in range(count)])[:n]

        stss_box = stbl.find(b"stss")
        self.sync = None
        if stss_box is not None:
            p = stss_box.payload
            count = struct.unpack_from(">I", p, 4)[0]
            self.sync = [False] * n
            for i in u32s(p, 8, count):
                if 1 <= i <= n:
                    self.sync[i - 1] = True

        sdtp_box = stbl.find(b"sdtp")
        self.sdtp = None if sdtp_box is None else sdtp_box.payload[4:4 + n]

        # Chunk layout -> per-sample file offsets and description indices.
        stsc = stbl.find(b"stsc").payload
        count = struct.unpack_from(">I", stsc, 4)[0]
        stsc_vals = u32s(stsc, 8, count * 3)
        co = stbl.find(b"stco") or stbl.find(b"co64")
        p = co.payload
        ncunks = struct.unpack_from(">I", p, 4)[0]
        if co.type == b"co64":
            chunk_offsets = list(struct.unpack_from(">%dQ" % ncunks, p, 8))
        else:
            chunk_offsets = u32s(p, 8, ncunks)
        self.offsets = [0] * n
        self.sdi = [1] * n
        self.chunks = []  # (file offset, first sample, sample count)
        s = 0
        for e in range(count):
            first_chunk, spc, sdi = stsc_vals[3 * e:3 * e + 3]
            next_first = stsc_vals[3 * (e + 1)] if e + 1 < count else ncunks + 1
            for c in range(first_chunk - 1, next_first - 1):
                off = chunk_offsets[c]
                self.chunks.append((off, s, spc))
                for k in range(spc):
                    if s >= n:
                        raise SplitError("Track %d: chunk table overruns samples" % self.track_id)
                    self.offsets[s] = off
                    self.sdi[s] = sdi
                    off += self.sizes[s]
                    s += 1
        if s != n:
            raise SplitError("Track %d: chunk table covers %d of %d samples"
                             % (self.track_id, s, n))

        self.groups = []
        for child in stbl.children:
            if child.type == b"sbgp":
                self.groups.append(parse_sbgp(child.payload, n))
            elif child.type == b"csgm":
                self.groups.append(parse_csgm(child.payload, n))

        self.roll = {}
        for sgpd in stbl.find_all(b"sgpd"):
            p = sgpd.payload
            if p[4:8] != b"roll":
                continue
            version = p[0]
            pos = 8
            default_len = 0
            if version >= 1:
                default_len = struct.unpack_from(">I", p, pos)[0]
                pos += 4
            if version >= 2:
                pos += 4
            count = struct.unpack_from(">I", p, pos)[0]
            pos += 4
            for i in range(count):
                length = default_len
                if version >= 1 and default_len == 0:
                    length = struct.unpack_from(">I", p, pos)[0]
                    pos += 4
                self.roll[i + 1] = struct.unpack_from(">h", p, pos)[0]
                pos += length if version >= 1 else 2

        self.dts = [0] * n
        t = 0
        for i, d in enumerate(self.durations):
            self.dts[i] = t
            t += d
        self.media_end = t

        edts = trak.find(b"edts")
        elst = edts.find(b"elst") if edts is not None else None
        self.elst_version = 0
        if elst is None:
            self.media_time = 0
            self.seg_duration = None  # filled in by Movie (needs movie timescale)
        else:
            p = elst.payload
            self.elst_version = p[0]
            count = struct.unpack_from(">I", p, 4)[0]
            if count == 0:
                self.media_time, self.seg_duration = 0, 0
            elif count != 1:
                raise SplitError("Track %d has %d edit list entries; only 1 is supported"
                                 % (self.track_id, count))
            elif p[0] == 1:
                seg, mt, rate = struct.unpack_from(">QqI", p, 8)
            else:
                seg, mt, rate = struct.unpack_from(">IiI", p, 8)
            if mt < 0 or rate != 0x10000:
                raise SplitError("Track %d has an unsupported edit list" % self.track_id)
            self.media_time = mt
            self.seg_duration = seg

    def pts(self, i):
        return self.dts[i] + (signed32(self.ctts[i]) if self.ctts else 0)

    def is_sync(self, i):
        return True if self.sync is None else self.sync[i]

    def roll_distance(self, i):
        for g in self.groups:
            if g.grouping_type == b"roll":
                return self.roll.get(g.per_sample[i] & 0xFFFF, 0)
        return 0


class Movie:
    def __init__(self, path):
        self.path = path
        self.size = os.path.getsize(path)
        self.top = scan_top_level(path)
        moovs = [b for b in self.top if b[0] == b"moov"]
        if len(moovs) != 1:
            raise SplitError("%s: expected one moov box, found %d"
                             % (os.path.basename(path), len(moovs)))
        if any(b[0] == b"moof" for b in self.top):
            raise SplitError("Fragmented files are not supported")
        typ, pos, hdr, size = moovs[0]
        with open(path, "rb") as f:
            f.seek(pos)
            buf = f.read(size)
        self.moov = Box(b"moov", children=parse_tree(buf, hdr, size))
        mvhd = self.moov.find(b"mvhd").payload
        if mvhd[0] == 1:
            self.timescale, self.duration = struct.unpack_from(">IQ", mvhd, 20)
        else:
            self.timescale, self.duration = struct.unpack_from(">II", mvhd, 12)
        self.tracks = [Track(t) for t in self.moov.find_all(b"trak")]
        for t in self.tracks:
            if t.seg_duration is None:
                t.seg_duration = t.media_end * self.timescale // t.timescale
        self.manifest = None
        with open(path, "rb") as f:
            for typ, pos, hdr, size in self.top:
                if typ == b"free" and size - hdr >= len(MANIFEST_MAGIC):
                    f.seek(pos + hdr)
                    body = f.read(size - hdr)
                    if body.startswith(MANIFEST_MAGIC):
                        self.manifest = json.loads(body[len(MANIFEST_MAGIC):].decode())

    def other_top_boxes(self):
        """Top-level boxes other than media data, moov and our manifest, split by
        whether they come before or after the first mdat."""
        before, after = [], []
        seen_mdat = False
        with open(self.path, "rb") as f:
            for typ, pos, hdr, size in self.top:
                if typ == b"mdat":
                    seen_mdat = True
                    continue
                if typ == b"moov":
                    continue
                f.seek(pos)
                raw = f.read(size)
                if typ == b"free" and raw[hdr:].startswith(MANIFEST_MAGIC):
                    continue
                (after if seen_mdat else before).append(raw)
        return before, after

    def video_track(self):
        for t in self.tracks:
            if t.handler == b"vide":
                return t
        raise SplitError("No video track found")


# --------------------------------------------------------------------------
# Output tables and writer
# --------------------------------------------------------------------------

class OutTrack:
    """Sample tables for one output track. Sample bytes are referenced as
    (source index, file offset, size)."""

    def __init__(self, src):
        self.src = src                  # Track used as template
        self.sizes = []
        self.durations = []
        self.ctts = [] if src.ctts is not None else None
        self.sync = [] if src.sync is not None else None
        self.sdtp = bytearray() if src.sdtp is not None else None
        self.sdi = []
        self.refs = []                  # (source index, offset)
        self.groups = None
        self.media_time = 0
        self.seg_duration = 0
        self.mdhd_duration = 0

    @property
    def n(self):
        return len(self.sizes)

    def append(self, track, first, last, source_index):
        self.sizes += track.sizes[first:last]
        self.durations += track.durations[first:last]
        if self.ctts is not None:
            self.ctts += track.ctts[first:last]
        if self.sync is not None:
            self.sync += track.sync[first:last]
        if self.sdtp is not None:
            self.sdtp += track.sdtp[first:last]
        self.sdi += track.sdi[first:last]
        self.refs += [(source_index, o) for o in track.offsets[first:last]]
        sliced = [g.sliced(first, last) for g in track.groups]
        if self.groups is None:
            self.groups = sliced
        else:
            for mine, new in zip(self.groups, sliced):
                mine.per_sample = mine.per_sample + new.per_sample
                if mine.patterns is not None:
                    for idx, count in new.patterns:
                        append_pattern(mine.patterns, idx, count)
        self.mdhd_duration += sum(track.durations[first:last])


def build_stbl_leaf(box, out, chunk_offsets, chunk_runs):
    typ = box.type
    if typ == b"stts":
        runs = rle(out.durations)
        return make_box(typ, b"\0\0\0\0" + struct.pack(">I", len(runs)) +
                        b"".join(struct.pack(">II", c, v) for c, v in runs))
    if typ == b"ctts":
        runs = rle(out.ctts)
        return make_box(typ, out.src.ctts_header + struct.pack(">I", len(runs)) +
                        b"".join(struct.pack(">II", c, v) for c, v in runs))
    if typ == b"stss":
        idx = [i + 1 for i, s in enumerate(out.sync) if s]
        return make_box(typ, b"\0\0\0\0" + struct.pack(">I%dI" % len(idx), len(idx), *idx))
    if typ == b"sdtp":
        return make_box(typ, b"\0\0\0\0" + bytes(out.sdtp))
    if typ == b"stsz":
        if out.src.stsz_const and all(s == out.src.stsz_const for s in out.sizes):
            return make_box(typ, struct.pack(">III", 0, out.src.stsz_const, out.n))
        return make_box(typ, struct.pack(">III%dI" % out.n, 0, 0, out.n, *out.sizes))
    if typ == b"stsc":
        return make_box(typ, b"\0\0\0\0" + struct.pack(">I", len(chunk_runs)) +
                        b"".join(struct.pack(">III", *r) for r in chunk_runs))
    if typ in (b"stco", b"co64"):
        # Keep the original's 32/64-bit choice unless larger offsets force co64.
        if typ == b"co64" or (chunk_offsets and max(chunk_offsets) >= 2 ** 32):
            return make_box(b"co64", b"\0\0\0\0" + struct.pack(
                ">I%dQ" % len(chunk_offsets), len(chunk_offsets), *chunk_offsets))
        return make_box(b"stco", b"\0\0\0\0" + struct.pack(
            ">I%dI" % len(chunk_offsets), len(chunk_offsets), *chunk_offsets))
    if typ == b"cslg":
        return build_cslg(box, out)
    return None


def build_cslg(box, out):
    p = box.payload
    if not out.ctts or not out.n:
        return box.raw
    offs = [signed32(c) for c in out.ctts]
    least, greatest = min(offs), max(offs)
    shift = -least if least < 0 else 0
    t = 0
    start = end = None
    for d, o in zip(out.durations, offs):
        c = t + o
        start = c if start is None else min(start, c)
        end = c + d if end is None else max(end, c + d)
        t += d
    if p[0] == 1:
        body = p[:4] + struct.pack(">qqqqq", shift, least, greatest, start, end)
    else:
        body = p[:4] + struct.pack(">iiiii", shift, least, greatest, start, end)
    return make_box(b"cslg", body)


def patch_duration(raw, kind, value):
    """Return box bytes with the duration field of tkhd/mdhd/mvhd replaced."""
    buf = bytearray(raw)
    size = struct.unpack_from(">I", buf, 0)[0]
    base = 16 if size == 1 else 8
    version = buf[base]
    if kind == b"tkhd":
        pos, wide = (base + 28, True) if version == 1 else (base + 20, False)
    else:  # mvhd / mdhd
        pos, wide = (base + 24, True) if version == 1 else (base + 16, False)
    if wide:
        struct.pack_into(">Q", buf, pos, value)
    else:
        if value >= 2 ** 32:
            raise SplitError("Duration too large for version 0 %s" % kind.decode())
        struct.pack_into(">I", buf, pos, value)
    return bytes(buf)


def build_elst(track, out):
    if out.n == 0:
        entries = []
    else:
        entries = [(out.seg_duration, out.media_time)]
    if track.elst_version == 1:
        body = b"\x01\0\0\0" + struct.pack(">I", len(entries)) + b"".join(
            struct.pack(">QqI", s, m, 0x10000) for s, m in entries)
    else:
        body = b"\0\0\0\0" + struct.pack(">I", len(entries)) + b"".join(
            struct.pack(">IiI", s, m, 0x10000) for s, m in entries)
    return make_box(b"elst", body)


def build_moov(movie, outs, layout):
    """Serialize moov for the given output tracks. `layout` maps track index to
    (chunk offsets, stsc runs)."""
    movie_duration = max([o.seg_duration for o in outs] + [0])
    parts = []
    trak_i = 0
    for child in movie.moov.children:
        if child.type == b"mvhd":
            parts.append(patch_duration(child.raw, b"mvhd", movie_duration))
        elif child.type == b"trak":
            parts.append(build_trak(child, movie.tracks[trak_i], outs[trak_i],
                                    *layout[trak_i]))
            trak_i += 1
        else:
            parts.append(serialize(child))
    return make_box(b"moov", b"".join(parts))


def build_trak(trak, track, out, chunk_offsets, chunk_runs):
    def replace(box):
        if box.type == b"tkhd":
            return patch_duration(box.raw, b"tkhd", out.seg_duration)
        if box.type == b"mdhd":
            return patch_duration(box.raw, b"mdhd", out.mdhd_duration)
        if box.type == b"elst":
            return build_elst(track, out)
        if box.type in (b"sbgp", b"csgm"):
            group = out.groups[group_counter[0]]
            group_counter[0] += 1
            return encode_sbgp(group) if box.type == b"sbgp" else encode_csgm(group)
        if box.type in TABLE_BOXES:
            return build_stbl_leaf(box, out, chunk_offsets, chunk_runs)
        return None

    group_counter = [0]
    body = []
    has_edts = trak.find(b"edts") is not None
    for child in trak.children:
        body.append(serialize(child, replace))
        if child.type == b"tkhd" and not has_edts and (out.media_time or out.n == 0):
            body.append(make_box(b"edts", build_elst(track, out)))
    return make_box(b"trak", b"".join(body))


def plan_layout(outs, chunk_order, data_start):
    """chunk_order: [(track index, first sample, count)] in file order.
    Returns per-track (offsets, stsc runs), copy spans and payload size."""
    per_track = [([], []) for _ in outs]
    chunk_sdi = [[] for _ in outs]
    spans = []  # (source index, source offset, length)
    pos = data_start
    for ti, first, count in chunk_order:
        out = outs[ti]
        per_track[ti][0].append(pos)
        chunk_sdi[ti].append((count, out.sdi[first]))
        for s in range(first, first + count):
            src, off = out.refs[s]
            size = out.sizes[s]
            if spans and spans[-1][0] == src and spans[-1][1] + spans[-1][2] == off:
                spans[-1][2] += size
            else:
                spans.append([src, off, size])
            pos += size
    layout = []
    for ti in range(len(outs)):
        runs = []
        for c, (count, sdi) in enumerate(chunk_sdi[ti]):
            if runs and runs[-1][1] == count and runs[-1][2] == sdi:
                continue
            runs.append((c + 1, count, sdi))
        layout.append((per_track[ti][0], runs))
    return layout, spans, pos - data_start


def assemble(movie, outs, chunk_order, manifest=None):
    """Compute every byte of the output except the media data. Returns
    (head bytes, spans, payload size, tail bytes)."""
    before, after = movie.other_top_boxes()
    head_prefix = b"".join(before)
    payload = sum(sum(o.sizes) for o in outs)
    wide_header = payload + 8 >= 2 ** 32
    mdat_hdr = 16 if wide_header else 8
    data_start = len(head_prefix) + mdat_hdr
    layout, spans, payload2 = plan_layout(outs, chunk_order, data_start)
    assert payload2 == payload
    if wide_header:
        mdat_head = struct.pack(">I4sQ", 1, b"mdat", payload + 16)
    else:
        mdat_head = struct.pack(">I4s", payload + 8, b"mdat")
    moov = build_moov(movie, outs, layout)
    tail = moov + b"".join(after)
    if manifest is not None:
        text = MANIFEST_MAGIC + json.dumps(manifest, sort_keys=True).encode()
        if len(text) > MANIFEST_SIZE - 8:
            raise SplitError("Manifest too large")
        tail += make_box(b"free", text.ljust(MANIFEST_SIZE - 8, b" "))
    return head_prefix + mdat_head, spans, payload, tail


def write_output(path, head, spans, tail, sources, progress=None):
    tmp = path + ".partial"
    handles = {}
    done = 0
    try:
        with open(tmp, "wb") as out:
            out.write(head)
            for src, off, length in spans:
                f = handles.get(src)
                if f is None:
                    f = handles[src] = open(sources[src], "rb")
                f.seek(off)
                remaining = length
                while remaining:
                    block = f.read(min(COPY_BLOCK, remaining))
                    if not block:
                        raise SplitError("Unexpected end of %s" % sources[src])
                    out.write(block)
                    remaining -= len(block)
                    done += len(block)
                    if progress:
                        progress(done)
            out.write(tail)
        os.replace(tmp, path)
    finally:
        for f in handles.values():
            f.close()
        if os.path.exists(tmp):
            os.remove(tmp)


# --------------------------------------------------------------------------
# Splitting
# --------------------------------------------------------------------------

class Splitter:
    def __init__(self, movie):
        self.movie = movie
        self.ref = movie.video_track()
        ref = self.ref
        n = ref.n
        pts = [ref.pts(i) for i in range(n)]
        prefix_max = [None] * n
        m = None
        for i in range(n):
            prefix_max[i] = m
            m = pts[i] if m is None else max(m, pts[i])
        suffix_min = [0] * n
        m = None
        for i in range(n - 1, -1, -1):
            m = pts[i] if m is None else min(m, pts[i])
            suffix_min[i] = m
        # Cut candidates: keyframes where every earlier frame (in decode order)
        # displays before the keyframe. Frames decoded right after it may still
        # display before it (HEVC leading pictures, e.g. RASL after a CRA); those
        # need the previous stretch to decode, so the previous part keeps them
        # (its edit list ends at the keyframe) and the next part hides them.
        self.cuts = [0]
        self.lead_end = {}
        for k in range(1, n):
            if not ref.is_sync(k) or prefix_max[k] >= pts[k] or pts[k] <= ref.media_time:
                continue
            j = k + 1
            while j < n and pts[j] < pts[k]:
                j += 1
            if j < n and suffix_min[j] < pts[k]:
                continue
            self.cuts.append(k)
            self.lead_end[k] = j
        self.pts = pts

    def cut_time(self, c):
        """Presentation time (seconds, exact) of cut candidate c; None = end."""
        if c >= len(self.cuts):
            return None
        k = self.cuts[c]
        if k == 0:
            return Fraction(0)
        return Fraction(self.pts[k] - self.ref.media_time, self.ref.timescale)

    def track_range(self, track, ca, cb):
        """Samples [first, last) of `track` for the part between cuts ca and cb."""
        ta, tb = self.cut_time(ca), self.cut_time(cb)
        if track is self.ref:
            last = track.n if tb is None else self.lead_end[self.cuts[cb]]
            return self.cuts[ca], last
        if ca == 0:
            first = 0
        else:
            ma = round(ta * track.timescale) + track.media_time
            first = max(0, bisect.bisect_right(track.dts, ma) - 1)
            if first < track.n and track.dts[first] + track.durations[first] <= ma \
                    and track.durations[first] > 0:
                first += 1
            if first < track.n:
                roll = track.roll_distance(first)
                if roll < 0:
                    first = max(0, first + roll)
            if track.sync is not None:
                while first > 0 and not track.sync[first]:
                    first -= 1
        if tb is None:
            last = track.n
        else:
            mb = round(tb * track.timescale) + track.media_time
            last = bisect.bisect_left(track.dts, mb)
        first = min(first, track.n)
        return first, max(first, last)

    def piece(self, ca, cb, part=None, parts=None, prev_last=None):
        movie = self.movie
        ta, tb = self.cut_time(ca), self.cut_time(cb)
        M = movie.timescale
        ba = round(ta * M)
        bb = None if tb is None else round(tb * M)
        outs, ranges, leads = [], [], []
        for ti, track in enumerate(movie.tracks):
            first, last = self.track_range(track, ca, cb)
            out = OutTrack(track)
            out.append(track, first, last, 0)
            if track is self.ref:
                ma = track.media_time if ca == 0 else self.pts[first]
            else:
                ma = track.media_time if ta == 0 else round(ta * track.timescale) + track.media_time
            out.media_time = (ma - track.dts[first]) if first < track.n else 0
            end = track.seg_duration
            out.seg_duration = (end if bb is None else min(bb, end)) - min(ba, end)
            outs.append(out)
            ranges.append((first, last))
            leads.append(0 if prev_last is None else max(0, prev_last[ti] - first))
        chunk_order = []
        for ti, track in enumerate(movie.tracks):
            first, last = ranges[ti]
            for off, s, count in track.chunks:
                lo, hi = max(s, first), min(s + count, last)
                if lo < hi:
                    chunk_order.append((off, ti, lo - first, hi - lo))
        chunk_order.sort(key=lambda c: (c[0], c[1]))
        chunk_order = [(ti, s, c) for _, ti, s, c in chunk_order]
        manifest = {
            "format": 1,
            "source_name": os.path.basename(movie.path),
            "source_size": movie.size,
            "part": part or 0,
            "parts": parts or 0,
            "start_seconds": float(ta),
            "lead_samples": leads,
        }
        head, spans, payload, tail = assemble(movie, outs, chunk_order, manifest)
        return {"head": head, "spans": spans, "tail": tail, "ranges": ranges,
                "size": len(head) + payload + len(tail), "start": ta, "end": tb}

    def plan(self, target_bytes, progress=None):
        """Greedy plan: each part ends at the latest cut that keeps it within
        target_bytes. Returns list of (cut a, cut b)."""
        ncuts = len(self.cuts)
        plan = []
        a = 0
        while a < ncuts:
            lo, hi = a + 1, ncuts  # candidate end cuts; ncuts = end of file
            if self.piece(a, lo)["size"] > target_bytes:
                t = float(self.cut_time(a))
                raise SplitError(
                    "The target size is too small: the stretch between keyframes at "
                    "%.2f s alone needs %s." % (t, human(self.piece(a, lo)["size"])))
            while lo < hi:
                mid = (lo + hi + 1) // 2
                if self.piece(a, mid)["size"] <= target_bytes:
                    lo = mid
                else:
                    hi = mid - 1
            plan.append((a, lo))
            a = lo
            if progress:
                progress(a / ncuts)
        return plan


def human(n):
    for unit, div in (("GB", 1024 ** 3), ("MB", 1024 ** 2), ("KB", 1024)):
        if n >= div:
            return "%.2f %s" % (n / div, unit)
    return "%d bytes" % n


def parse_size(text):
    m = re.fullmatch(r"\s*([0-9]*\.?[0-9]+)\s*(GB|MB|G|M)?\s*", text, re.I)
    if not m:
        raise SplitError("Could not read size %r (use e.g. 2GB or 500MB)" % text)
    value = float(m.group(1))
    unit = (m.group(2) or "GB").upper()[0]
    return int(value * (1024 ** 3 if unit == "G" else 1024 ** 2))


def part_paths(src_path, out_dir, parts):
    stem, ext = os.path.splitext(os.path.basename(src_path))
    width = max(2, len(str(parts)))
    return [os.path.join(out_dir, "%s_part%0*d%s" % (stem, width, i + 1, ext))
            for i in range(parts)]


def split_file(src_path, target_bytes, out_dir, log=print, progress=None,
               confirm_overwrite=None):
    """Split one file. Returns list of written part paths ([] if skipped)."""
    size = os.path.getsize(src_path)
    name = os.path.basename(src_path)
    if size <= target_bytes:
        log("%s is %s, already within the limit. Skipped." % (name, human(size)))
        return []
    log("Reading %s (%s)..." % (name, human(size)))
    movie = Movie(src_path)
    if movie.manifest is not None:
        raise SplitError("%s is already a split part" % name)
    splitter = Splitter(movie)
    plan = splitter.plan(target_bytes)
    paths = part_paths(src_path, out_dir, len(plan))
    existing = [p for p in paths if os.path.exists(p)]
    if existing and confirm_overwrite is not None and not confirm_overwrite(existing):
        log("Cancelled: output files already exist.")
        return []
    os.makedirs(out_dir, exist_ok=True)
    log("Splitting into %d parts..." % len(plan))
    prev_last = None
    total_payload = 0
    written = []
    for i, (a, b) in enumerate(plan):
        piece = splitter.piece(a, b, part=i + 1, parts=len(plan), prev_last=prev_last)
        if piece["size"] > target_bytes:
            raise SplitError("Internal error: part %d would exceed the target" % (i + 1))
        base = total_payload

        def on_copy(done, base=base):
            if progress:
                progress((base + done) / size)
        write_output(paths[i], piece["head"], piece["spans"], piece["tail"],
                     [src_path], on_copy)
        actual = os.path.getsize(paths[i])
        if actual != piece["size"] or actual > target_bytes:
            raise SplitError("%s came out at %s, expected %s"
                             % (paths[i], human(actual), human(piece["size"])))
        total_payload += sum(length for _, _, length in piece["spans"])
        prev_last = [r[1] for r in piece["ranges"]]
        end = "end" if piece["end"] is None else "%.3f s" % piece["end"]
        log("  %s  %s  (%.3f s to %s)" % (os.path.basename(paths[i]), human(actual),
                                          piece["start"], end))
        written.append(paths[i])
    return written


# --------------------------------------------------------------------------
# Joining and comparing
# --------------------------------------------------------------------------

def find_parts(part_path):
    """Given any part, return all parts of the same split in order."""
    m = re.match(r"(.*_part)(\d+)(\.[^.]+)$", part_path)
    if not m:
        raise SplitError("%s does not look like a split part (name_partNN.ext)" % part_path)
    candidates = glob.glob(glob.escape(m.group(1)) + "*" + glob.escape(m.group(3)))
    found = {}
    for c in candidates:
        mm = re.match(re.escape(m.group(1)) + r"(\d+)" + re.escape(m.group(3)) + "$", c)
        if mm:
            found[int(mm.group(1))] = c
    return [found[k] for k in sorted(found)]


def join_model(part_paths_list):
    """Rebuild the original movie's tables from its parts (nothing is written)."""
    movies = [Movie(p) for p in part_paths_list]
    for i, mv in enumerate(movies):
        man = mv.manifest
        if man is None:
            raise SplitError("%s has no split record" % os.path.basename(mv.path))
        if man["part"] != i + 1 or man["parts"] != len(movies) or \
                man["source_name"] != movies[0].manifest["source_name"]:
            raise SplitError("Parts are incomplete or out of order: expected %d parts of %s"
                             % (man["parts"], man["source_name"]))
    base = movies[0]
    outs = []
    for ti, track in enumerate(base.tracks):
        out = OutTrack(track)
        out.media_time = track.media_time
        for pi, mv in enumerate(movies):
            t = mv.tracks[ti]
            lead = mv.manifest["lead_samples"][ti]
            if pi > 0 and lead:
                # Shared samples must match the tail already collected.
                prev = movies[pi - 1].tracks[ti]
                for k in range(lead):
                    if t.sizes[k] != prev.sizes[prev.n - lead + k]:
                        raise SplitError("Part %d track %d: shared samples differ"
                                         % (pi + 1, t.track_id))
            out.append(t, lead if pi > 0 else 0, t.n, pi)
            out.seg_duration += t.seg_duration if t.n or pi == 0 else 0
        outs.append(out)
    chunk_order = []
    for pi, mv in enumerate(movies):
        entries = []
        for ti, t in enumerate(mv.tracks):
            lead = mv.manifest["lead_samples"][ti] if pi > 0 else 0
            base_index = sum(movies[q].tracks[ti].n - (movies[q].manifest["lead_samples"][ti]
                                                       if q > 0 else 0) for q in range(pi))
            for off, s, count in t.chunks:
                lo = max(s, lead)
                if lo < s + count:
                    entries.append((off, ti, base_index + lo - lead, s + count - lo))
        entries.sort(key=lambda e: (e[0], e[1]))
        chunk_order += [(ti, s, c) for _, ti, s, c in entries]
    return base, outs, chunk_order, [m.path for m in movies]


def join_parts(part_path, out_path, log=print, progress=None):
    paths = find_parts(part_path)
    base, outs, chunk_order, sources = join_model(paths)
    head, spans, payload, tail = assemble(base, outs, chunk_order, manifest=None)
    log("Joining %d parts into %s..." % (len(paths), out_path))
    write_output(out_path, head, spans, tail, sources,
                 (lambda d: progress(d / payload)) if progress else None)
    return out_path


def moov_leaves(movie_or_bytes):
    """Flatten a moov box into [(path, bytes)] for comparison."""
    if isinstance(movie_or_bytes, bytes):
        root = Box(b"moov", children=parse_tree(movie_or_bytes, 8, len(movie_or_bytes)))
    else:
        root = movie_or_bytes.moov
    out = []

    def walk(box, path):
        if box.children is not None:
            counts = {}
            for c in box.children:
                counts[c.type] = counts.get(c.type, 0) + 1
                walk(c, "%s/%s[%d]" % (path, c.type.decode("latin1"), counts[c.type]))
        else:
            out.append((path, box.raw))
    walk(root, "moov")
    return out


def compare_structures(orig, other_moov_bytes, other_top_boxes, tracks_other, other_sources,
                       log=print, progress=None):
    """Compare an original Movie with another movie description.

    Everything must be byte-identical except the chunk layout boxes (stsc,
    stco/co64), which only say where the bytes are stored. Sample bytes are
    compared one by one."""
    ok = True
    before, after = orig.other_top_boxes()
    if before + after != other_top_boxes:
        log("  DIFFERENT: top-level boxes (%s)" % ", ".join(
            b[4:8].decode("latin1") for b in before + after))
        ok = False
    a_leaves = moov_leaves(orig)
    b_leaves = moov_leaves(other_moov_bytes)

    def shape(leaves):  # stco and co64 hold the same information in 32/64 bits
        return [p.replace("/co64[", "/stco[") for p, _ in leaves]

    if shape(a_leaves) != shape(b_leaves):
        log("  DIFFERENT: box structure")
        return False
    compared = 0
    for (path, a), (_, b) in zip(a_leaves, b_leaves):
        if path.rsplit("/", 1)[-1][:4].encode() in LAYOUT_BOXES:
            continue
        compared += 1
        if a != b:
            log("  DIFFERENT: %s" % path)
            ok = False
    log("  %d header/metadata boxes byte-identical%s" % (compared, "" if ok else " (see above)"))

    total = sum(t.n for t in orig.tracks)
    done = 0
    handles = {}
    with open(orig.path, "rb") as fa:
        for ti, (ta, tb) in enumerate(zip(orig.tracks, tracks_other)):
            if ta.n != tb.n or ta.sizes != tb.sizes:
                log("  DIFFERENT: track %d sample count/sizes" % ta.track_id)
                ok = False
                continue
            ha, hb = hashlib.sha256(), hashlib.sha256()
            bad = 0
            for i in range(ta.n):
                fa.seek(ta.offsets[i])
                da = fa.read(ta.sizes[i])
                src, off = tb.refs[i]
                fb = handles.get(src)
                if fb is None:
                    fb = handles[src] = open(other_sources[src], "rb")
                fb.seek(off)
                db = fb.read(tb.sizes[i])
                ha.update(da)
                hb.update(db)
                if da != db:
                    bad += 1
                done += 1
                if progress and done % 2000 == 0:
                    progress(done / total)
            kind = ta.handler.decode("latin1")
            if bad:
                log("  DIFFERENT: track %d (%s): %d of %d samples differ"
                    % (ta.track_id, kind, bad, ta.n))
                ok = False
            else:
                log("  track %d (%s): all %d samples identical, SHA-256 %s"
                    % (ta.track_id, kind, ta.n, ha.hexdigest()[:16]))
    for f in handles.values():
        f.close()
    return ok


class _FileTracks:
    """Adapter giving a parsed Movie's tracks the OutTrack `refs` interface."""

    def __init__(self, track):
        self.n, self.sizes, self.track_id = track.n, track.sizes, track.track_id
        self.refs = [(0, o) for o in track.offsets]


def verify_parts(original_path, part_path, log=print, progress=None):
    """Check that the parts rebuild the original exactly (no file is written)."""
    orig = Movie(original_path)
    base, outs, chunk_order, sources = join_model(find_parts(part_path))
    head, spans, payload, tail = assemble(base, outs, chunk_order, manifest=None)
    before, after = base.other_top_boxes()
    moov_len = struct.unpack_from(">I", tail, 0)[0]
    return compare_structures(orig, tail[:moov_len], before + after, outs, sources,
                              log, progress)


def compare_files(original_path, other_path, log=print, progress=None):
    orig = Movie(original_path)
    other = Movie(other_path)
    before, after = other.other_top_boxes()
    return compare_structures(orig, serialize(other.moov), before + after,
                              [_FileTracks(t) for t in other.tracks], [other_path],
                              log, progress)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("split")
    s.add_argument("video")
    s.add_argument("--size", required=True, help="e.g. 2GB or 500MB")
    s.add_argument("--out", help="output folder (default: <video folder>/split)")
    j = sub.add_parser("join")
    j.add_argument("part")
    j.add_argument("--out")
    v = sub.add_parser("verify")
    v.add_argument("original")
    v.add_argument("part")
    c = sub.add_parser("compare")
    c.add_argument("original")
    c.add_argument("other")
    args = ap.parse_args(argv)
    try:
        if args.cmd == "split":
            out = args.out or os.path.join(os.path.dirname(os.path.abspath(args.video)), "split")
            split_file(args.video, parse_size(args.size), out)
        elif args.cmd == "join":
            parts = find_parts(args.part)
            name = Movie(parts[0]).manifest["source_name"]
            out = args.out or os.path.join(os.path.dirname(os.path.abspath(args.part)),
                                           "rejoined_" + name)
            join_parts(args.part, out)
        elif args.cmd == "verify":
            ok = verify_parts(args.original, args.part)
            print("MATCH" if ok else "MISMATCH")
            return 0 if ok else 1
        elif args.cmd == "compare":
            ok = compare_files(args.original, args.other)
            print("MATCH" if ok else "MISMATCH")
            return 0 if ok else 1
    except SplitError as e:
        print("Error: %s" % e, file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
