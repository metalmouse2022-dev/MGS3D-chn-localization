#!/usr/bin/env python3
"""MGS3D /movie.dat subtitle parser, round-trip verifier, and Simplified Chinese patcher."""

from __future__ import annotations

import argparse
import struct
import sys
from dataclasses import dataclass
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import mgs3_codec as mc  # noqa: E402


@dataclass
class SubLine:
    start: int
    dur: int
    tag: int
    text_raw: bytes


@dataclass
class SubChunk:
    offset: int
    orig_size: int
    w2: int
    w3: int
    chunk_hdr_u32: int
    lines: list[SubLine]
    fon_data: bytes


def parse_movie_stream(buf: bytes, start_off: int = 0) -> tuple[bytes, list[SubChunk], bytes, int]:
    """Parse one movie entry inside /movie.dat starting at start_off.
    Returns (stream_prefix_48B, sub_chunks, end_f0_16B, end_offset).
    """
    prefix = buf[start_off : start_off + 0x30]
    pos = start_off + 0x30
    chunks: list[SubChunk] = []
    while pos + 16 <= len(buf):
        sid, ssz, w2, w3 = struct.unpack_from("<IIII", buf, pos)
        if sid == 0xF0:
            return prefix, chunks, buf[pos : pos + 16], pos + 16
        if sid != 4 or ssz < 0x20:
            raise ValueError(f"Unexpected movie chunk @0x{pos:X}: id=0x{sid:X} sz=0x{ssz:X}")
        c = buf[pos : pos + ssz]
        chunk_hdr_u32 = struct.unpack_from("<I", c, 0x10)[0]
        p = 0x14
        lines: list[SubLine] = []
        max_k = 0
        fon_data = b""

        while p + 0x10 <= ssz:
            l_start, l_dur, l_z, l_lt = struct.unpack_from("<IIII", c, p)
            if max_k > 0 and l_start == max_k * 64 and p + 4 + l_start <= ssz:
                fon_data = c[p + 4 : p + 4 + l_start]
                break
            line_tag = (l_lt >> 16) & 0xFFFF
            t_start = p + 0x10
            j = t_start
            while j < ssz:
                b0 = c[j]
                if b0 == 0:
                    break
                if b0 >= 0x80 and j + 1 < ssz:
                    if 0x90 <= b0 <= 0x93 and c[j + 1] >= 1:
                        max_k = max(max_k, (b0 - 0x90) * 255 + c[j + 1])
                    j += 2
                else:
                    j += 1
            lines.append(SubLine(l_start, l_dur, line_tag, c[t_start:j]))
            p = ((j + 1) + 3) & ~3
            if p >= ssz - 4 and max_k == 0:
                break

        chunks.append(SubChunk(pos, ssz, w2, w3, chunk_hdr_u32, lines, fon_data))
        pos += ssz
    raise ValueError("Reached EOF without 0xF0 terminator")


def build_sub_chunk(
    w2: int,
    w3: int,
    chunk_hdr_u32: int,
    lines: list[SubLine],
    fon_data: bytes,
    orig_size: int | None = None,
) -> bytes:
    body = bytearray()
    body.extend(struct.pack("<I", chunk_hdr_u32))
    for ln in lines:
        raw_nul_len = len(ln.text_raw) + 1
        aligned_len = (raw_nul_len + 3) & ~3
        rec_size = 0x10 + aligned_len
        body.extend(struct.pack("<IIIHH", ln.start, ln.dur, 0, rec_size, ln.tag))
        body.extend(ln.text_raw)
        body.append(0)
        body.extend(b"\x00" * (aligned_len - raw_nul_len))
    if fon_data:
        struct.pack_into("<I", body, 0, len(body) - 4)
        body.extend(struct.pack("<I", len(fon_data)))
        body.extend(fon_data)
    total = 16 + len(body)
    pad = ((total + 15) & ~15) - total
    if orig_size is not None and total <= orig_size and orig_size - total < 16:
        pad = orig_size - total
    body.extend(b"\x00" * pad)
    sub_sz = 16 + len(body)
    return struct.pack("<IIII", 4, sub_sz, w2, w3) + bytes(body)


def patch_movie0_subtitles(
    movie_dat: bytes,
    mvmovietable: bytes,
    translations: dict[tuple[int, int], str],
    font_size: int = 14,
) -> tuple[bytes, bytes, list[tuple[str, bytes, bytes]]]:
    """Patch movie[0] (@0x00000..0x0A800) with Simplified Chinese lines + 16x16 2bpp inline glyphs,
    and update 0x10xxxxxx stream sector offsets in mvmovietable if stream 0 crosses 0x800 boundaries.
    """
    prefix, chunks, end_f0, _ = parse_movie_stream(movie_dat, 0)
    out_stream = bytearray(prefix)
    qa_rows: list[tuple[str, bytes, bytes]] = []

    for ci, ch in enumerate(chunks):
        pool = mc.InlineGlyphPool(base_hi=0x90, font_path=mc.HARMONY_MEDIUM, font_size=font_size)
        new_lines: list[SubLine] = []
        pending_qa: list[tuple[str, bytes]] = []
        for li, ln in enumerate(ch.lines):
            key = (ci, li)
            if key in translations:
                raw_cn = mc.encode_chinese_text(translations[key], pool, ascii_2byte=True)
                new_lines.append(SubLine(ln.start, ln.dur, ln.tag, raw_cn))
                pending_qa.append((f"mv0[{ci:02d}.{li}]", raw_cn))
            else:
                new_lines.append(ln)
        fon_bytes = pool.to_bytes()
        for label, raw_cn in pending_qa:
            qa_rows.append((label, raw_cn, fon_bytes))
        chunk_bytes = build_sub_chunk(ch.w2, ch.w3, ch.chunk_hdr_u32, new_lines, fon_bytes)
        out_stream.extend(chunk_bytes)

    out_stream.extend(end_f0)
    old_slot_end = 0xA800
    new_slot_end = (len(out_stream) + 0x7FF) & ~0x7FF
    out_stream.extend(b"\x00" * (new_slot_end - len(out_stream)))

    delta_sectors = (new_slot_end - old_slot_end) // 0x800
    mt_buf = bytearray(mvmovietable)
    stride = 44
    for idx in range(1, len(mt_buf) // stride):
        w0 = struct.unpack_from("<I", mt_buf, idx * stride)[0]
        if (w0 >> 24) == 0x10:
            struct.pack_into("<I", mt_buf, idx * stride, w0 + delta_sectors)

    new_movie_dat = bytes(out_stream) + movie_dat[old_slot_end:]
    return new_movie_dat, bytes(mt_buf), qa_rows


def cmd_roundtrip(args: argparse.Namespace) -> int:
    orig = Path(args.movie_dat).read_bytes()
    prefix, chunks, end_f0, end_off = parse_movie_stream(orig, 0)
    rebuilt = bytearray(prefix)
    for ch in chunks:
        rebuilt.extend(
            build_sub_chunk(
                ch.w2, ch.w3, ch.chunk_hdr_u32, ch.lines, ch.fon_data, orig_size=ch.orig_size
            )
        )
    rebuilt.extend(end_f0)
    if len(rebuilt) != end_off:
        print(f"FAIL: movie[0] size mismatch! orig={end_off} rebuilt={len(rebuilt)}", file=sys.stderr)
        return 1
    _, rchunks, rf0, rend = parse_movie_stream(bytes(rebuilt), 0)
    if rend != end_off or rf0 != end_f0 or len(rchunks) != len(chunks):
        print("FAIL: movie[0] re-parse structural mismatch!", file=sys.stderr)
        return 1
    for ci, (c0, c1) in enumerate(zip(chunks, rchunks)):
        if (c0.orig_size, c0.w2, c0.w3, c0.chunk_hdr_u32, c0.fon_data, c0.lines) != (
            c1.orig_size, c1.w2, c1.w3, c1.chunk_hdr_u32, c1.fon_data, c1.lines
        ):
            print(f"FAIL: movie[0] chunk[{ci}] semantic/header mismatch!", file=sys.stderr)
            return 1
    print(f"PASS: {args.movie_dat} movie[0] round-trip 100% structural & exact-length match ({end_off} bytes, {len(chunks)} chunks)")
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="MGS3D movie.dat subtitle tool")
    sub = p.add_subparsers(dest="cmd", required=True)
    p_rt = sub.add_parser("roundtrip-test")
    p_rt.add_argument("movie_dat")
    p_rt.set_defaults(func=cmd_roundtrip)
    return p


if __name__ == "__main__":
    parser = build_parser()
    a = parser.parse_args()
    raise SystemExit(a.func(a))
