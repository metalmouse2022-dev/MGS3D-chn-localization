#!/usr/bin/env python3
"""3DS DARC (.la2) unpacker/repacker and BCLIM texture decoder/encoder."""

from __future__ import annotations

import argparse
import math
import struct
import sys
from dataclasses import dataclass
from pathlib import Path
from PIL import Image, ImageDraw


def align_up(value: int, alignment: int) -> int:
    return (value + alignment - 1) & ~(alignment - 1)


@dataclass
class DarcEntry:
    index: int
    name: str
    full_path: str
    is_dir: bool
    name_off: int
    offset_or_parent: int
    size_or_end: int
    payload: bytes = b""
    alignment: int = 4


@dataclass
class DarcArchive:
    version: int
    ft_off: int
    ft_len: int
    data_off: int
    entries: list[DarcEntry]
    raw_string_table: bytes


def parse_darc(data: bytes) -> DarcArchive:
    if len(data) < 0x1C or data[:4] != b"darc":
        raise ValueError("Not a valid DARC archive")
    bom, hdr_len, version, file_sz, ft_off, ft_len, data_off = struct.unpack_from("<HHIIIII", data, 4)
    if bom != 0xFEFF or hdr_len != 0x1C:
        raise ValueError(f"Unsupported DARC header BOM=0x{bom:04X} hdr_len=0x{hdr_len:X}")

    _, _, total_entries = struct.unpack_from("<III", data, ft_off)
    str_base = ft_off + total_entries * 12
    raw_str_table = data[str_base : ft_off + ft_len]

    def read_wstr(rel: int) -> str:
        p = str_base + rel
        out = bytearray()
        while p + 1 < ft_off + ft_len:
            ch = data[p : p + 2]
            if ch == b"\x00\x00":
                break
            out.extend(ch)
            p += 2
        return out.decode("utf-16-le", "replace")

    entries: list[DarcEntry] = []
    dir_stack: list[tuple[str, int]] = []
    for idx in range(total_entries):
        while dir_stack and idx >= dir_stack[-1][1]:
            dir_stack.pop()
        raw_n, op, se = struct.unpack_from("<III", data, ft_off + idx * 12)
        is_dir = bool(raw_n & 0x01000000)
        name_off = raw_n & 0x00FFFFFF
        name = read_wstr(name_off)
        prefix = "/".join(d[0] for d in dir_stack if d[0] and d[0] != ".")
        if is_dir:
            full = f"{prefix}/{name}" if prefix and name != "." else name
            dir_stack.append((name, se))
            entries.append(DarcEntry(idx, name, full, True, name_off, op, se))
        else:
            full = f"{prefix}/{name}" if prefix else name
            payload = data[op : op + se]
            # Infer alignment from original offset
            if op % 0x80 == 0 and full.lower().endswith((".bclim", ".bcfnt")):
                aln = 0x80
            elif op % 0x20 == 0 and full.lower().endswith((".bclim", ".bcfnt")):
                aln = 0x20
            elif op % 0x10 == 0 and full.lower().endswith((".bclim", ".bcfnt")):
                aln = 0x10
            else:
                aln = 4
            entries.append(DarcEntry(idx, name, full, False, name_off, op, se, payload, aln))

    return DarcArchive(version, ft_off, ft_len, data_off, entries, raw_str_table)


def build_darc(arc: DarcArchive, overrides: dict[str, bytes] | None = None) -> bytes:
    overrides = overrides or {}
    # Rebuild string table only if needed? Keeping raw_string_table preserves exact original bytes!
    total = len(arc.entries)
    ft_len = total * 12 + len(arc.raw_string_table)
    data_off = align_up(arc.ft_off + ft_len, 4)

    out = bytearray(data_off)
    cursor = data_off
    new_table = bytearray()

    for ent in arc.entries:
        if ent.is_dir:
            raw_n = ent.name_off | 0x01000000
            new_table.extend(struct.pack("<III", raw_n, ent.offset_or_parent, ent.size_or_end))
        else:
            payload = overrides.get(ent.full_path, ent.payload)
            aln = ent.alignment
            # If original offset had higher alignment (e.g. first file at 0x400), check
            cursor = align_up(cursor, aln)
            if len(out) < cursor:
                out.extend(b"\x00" * (cursor - len(out)))
            off = cursor
            out.extend(payload)
            cursor += len(payload)
            new_table.extend(struct.pack("<III", ent.name_off, off, len(payload)))

    total_size = len(out)
    struct.pack_into("<4sHHIIIII", out, 0, b"darc", 0xFEFF, 0x1C, arc.version, total_size, arc.ft_off, ft_len, data_off)
    out[arc.ft_off : arc.ft_off + len(new_table)] = new_table
    out[arc.ft_off + len(new_table) : arc.ft_off + ft_len] = arc.raw_string_table
    return bytes(out)


def morton_xy(k: int) -> tuple[int, int]:
    x = (k & 1) | ((k & 4) >> 1) | ((k & 16) >> 2)
    y = ((k & 2) >> 1) | ((k & 8) >> 2) | ((k & 32) >> 3)
    return x, y


@dataclass
class BclimMeta:
    width: int
    height: int
    fmt: int
    data_size: int
    clim_offset: int
    footer: bytes


def parse_bclim_meta(data: bytes) -> BclimMeta:
    clim_pos = data.rfind(b"CLIM")
    imag_pos = data.rfind(b"imag")
    if clim_pos == -1 or imag_pos == -1 or imag_pos < clim_pos:
        raise ValueError("Missing CLIM/imag footer in BCLIM data")
    w, h, fmt, data_sz = struct.unpack_from("<HHII", data, imag_pos + 8)
    return BclimMeta(w, h, fmt, data_sz, clim_pos, data[clim_pos:])


def next_pow2(v: int) -> int:
    p = 1
    while p < v:
        p <<= 1
    return p


def bclim_padded_dims(meta: BclimMeta) -> tuple[int, int]:
    pw = next_pow2(max(8, meta.width))
    ph = next_pow2(max(8, meta.height))
    bpp_map = {13: 4, 12: 4, 0: 8, 1: 8, 2: 8, 3: 16, 5: 16, 6: 24, 7: 16, 8: 16, 9: 32, 10: 4, 11: 8}
    bpp = bpp_map.get(meta.fmt)
    if bpp is not None and (pw * ph * bpp) // 8 > meta.data_size:
        pw = align_up(meta.width, 8)
        ph = align_up(meta.height, 8)
    return pw, ph


_ETC1_MODS: tuple[tuple[int, int, int, int], ...] = (
    (2, 8, -2, -8),
    (5, 17, -5, -17),
    (9, 29, -9, -29),
    (13, 42, -13, -42),
    (18, 60, -18, -60),
    (24, 80, -24, -80),
    (33, 106, -33, -106),
    (47, 183, -47, -183),
)


def _clamp255(v: int) -> int:
    return 0 if v < 0 else (255 if v > 255 else v)


def decode_etc1_block(blk8: bytes, alpha8: bytes | None = None) -> list[tuple[int, int, int, int]]:
    """Decode one 4x4 3DS ETC1 (or ETC1A4 when alpha8 is given) sub-block to row-major RGBA."""
    val = struct.unpack_from("<Q", blk8, 0)[0]
    hi = (val >> 32) & 0xFFFFFFFF
    lo = val & 0xFFFFFFFF
    flip = hi & 1
    diff = (hi >> 1) & 1
    t2 = (hi >> 2) & 7
    t1 = (hi >> 5) & 7
    if diff:
        r1 = (hi >> 27) & 0x1F
        dr = (hi >> 24) & 7
        dr = dr - 8 if dr >= 4 else dr
        g1 = (hi >> 19) & 0x1F
        dg = (hi >> 16) & 7
        dg = dg - 8 if dg >= 4 else dg
        b1 = (hi >> 11) & 0x1F
        db_ = (hi >> 8) & 7
        db_ = db_ - 8 if db_ >= 4 else db_
        r2, g2, b2 = r1 + dr, g1 + dg, b1 + db_
        r1, g1, b1 = (r1 << 3) | (r1 >> 2), (g1 << 3) | (g1 >> 2), (b1 << 3) | (b1 >> 2)
        r2, g2, b2 = (r2 << 3) | (r2 >> 2), (g2 << 3) | (g2 >> 2), (b2 << 3) | (b2 >> 2)
    else:
        r1, r2 = ((hi >> 28) & 0xF) * 17, ((hi >> 24) & 0xF) * 17
        g1, g2 = ((hi >> 20) & 0xF) * 17, ((hi >> 16) & 0xF) * 17
        b1, b2 = ((hi >> 12) & 0xF) * 17, ((hi >> 8) & 0xF) * 17

    a_val = struct.unpack_from("<Q", alpha8, 0)[0] if alpha8 is not None else None
    out: list[tuple[int, int, int, int]] = [(0, 0, 0, 0)] * 16
    for i in range(16):
        x, y = i >> 2, i & 3
        sub = (y >= 2) if flip else (x >= 2)
        d = _ETC1_MODS[t2 if sub else t1][((lo >> i) & 1) | (((lo >> (i + 16)) & 1) << 1)]
        base = (r2, g2, b2) if sub else (r1, g1, b1)
        a = (((a_val >> (i * 4)) & 0xF) * 17) if a_val is not None else 255
        out[y * 4 + x] = (_clamp255(base[0] + d), _clamp255(base[1] + d), _clamp255(base[2] + d), a)
    return out


def encode_etc1_block(rgba4x4: list[tuple[int, int, int, int]], *, has_alpha: bool = True) -> tuple[bytes, bytes]:
    """Alpha-weighted ETC1/ETC1A4 encoder for one row-major 4x4 RGBA block. Returns (alpha8, blk8)."""
    a_val = 0
    if has_alpha:
        for i in range(16):
            x, y = i >> 2, i & 3
            a4 = min(15, (rgba4x4[y * 4 + x][3] + 8) // 17)
            a_val |= a4 << (i * 4)
    alpha8 = struct.pack("<Q", a_val) if has_alpha else b""

    def mean_rgb(indices: list[int]) -> tuple[float, float, float]:
        ws = 0
        sr = sg = sb = 0
        for i in indices:
            x, y = i >> 2, i & 3
            r, g, b, a = rgba4x4[y * 4 + x]
            w = a if has_alpha else 255
            if w > 0:
                ws += w
                sr += r * w
                sg += g * w
                sb += b * w
        if ws == 0:
            return (0.0, 0.0, 0.0)
        return (sr / ws, sg / ws, sb / ws)

    def best_half(indices: list[int], base: tuple[int, int, int]) -> tuple[int, int, list[int]]:
        br, bg, bb = base
        best_err = 1 << 60
        best_t = 0
        best_pidx = [0] * 8
        for t, mods in enumerate(_ETC1_MODS):
            cand = [(_clamp255(br + m), _clamp255(bg + m), _clamp255(bb + m)) for m in mods]
            tot = 0
            pidx_list = [0] * 8
            for k, i in enumerate(indices):
                x, y = i >> 2, i & 3
                r, g, b, a = rgba4x4[y * 4 + x]
                w = a if has_alpha else 255
                if w == 0:
                    continue
                be = 1 << 60
                bp = 0
                for p_i, (cr, cg, cb) in enumerate(cand):
                    dr = r - cr
                    dg = g - cg
                    db = b - cb
                    e = dr * dr + dg * dg + db * db
                    if e < be:
                        be = e
                        bp = p_i
                tot += be * w
                pidx_list[k] = bp
            if tot < best_err:
                best_err = tot
                best_t = t
                best_pidx = pidx_list
                if tot == 0:
                    break
        return best_err, best_t, best_pidx

    best_total = 1 << 60
    best_hi = 0
    best_lo = 0

    for flip in (0, 1):
        if flip == 0:
            idx1 = [0, 1, 2, 3, 4, 5, 6, 7]
            idx2 = [8, 9, 10, 11, 12, 13, 14, 15]
        else:
            idx1 = [0, 1, 4, 5, 8, 9, 12, 13]
            idx2 = [2, 3, 6, 7, 10, 11, 14, 15]

        m1 = mean_rgb(idx1)
        m2 = mean_rgb(idx2)

        # Candidate 1: individual RGB444 (diff=0)
        c4_1 = tuple(max(0, min(15, round(v / 17.0))) for v in m1)
        c4_2 = tuple(max(0, min(15, round(v / 17.0))) for v in m2)
        base1 = (c4_1[0] * 17, c4_1[1] * 17, c4_1[2] * 17)
        base2 = (c4_2[0] * 17, c4_2[1] * 17, c4_2[2] * 17)
        e1, t1, p1 = best_half(idx1, base1)
        e2, t2, p2 = best_half(idx2, base2)
        if e1 + e2 < best_total:
            best_total = e1 + e2
            best_hi = (
                (c4_1[0] << 28) | (c4_2[0] << 24)
                | (c4_1[1] << 20) | (c4_2[1] << 16)
                | (c4_1[2] << 12) | (c4_2[2] << 8)
                | (t1 << 5) | (t2 << 2) | flip
            )
            lo = 0
            for idx_arr, p_arr in ((idx1, p1), (idx2, p2)):
                for i, pidx in zip(idx_arr, p_arr):
                    lo |= (pidx & 1) << i
                    lo |= ((pidx >> 1) & 1) << (i + 16)
            best_lo = lo

        # Candidate 2: differential RGB555 + signed 3-bit delta (diff=1)
        c5_1 = tuple(max(0, min(31, round(v * 31.0 / 255.0))) for v in m1)
        c5_2 = tuple(max(0, min(31, round(v * 31.0 / 255.0))) for v in m2)
        dc = tuple(c5_2[k] - c5_1[k] for k in range(3))
        if all(-4 <= d <= 3 for d in dc):
            b5_1 = tuple((c << 3) | (c >> 2) for c in c5_1)
            b5_2 = tuple((c << 3) | (c >> 2) for c in c5_2)
            de1, dt1, dp1 = best_half(idx1, b5_1)
            de2, dt2, dp2 = best_half(idx2, b5_2)
            if de1 + de2 < best_total:
                best_total = de1 + de2
                dr, dg, db = (dc[0] & 7, dc[1] & 7, dc[2] & 7)
                best_hi = (
                    (c5_1[0] << 27) | (dr << 24)
                    | (c5_1[1] << 19) | (dg << 16)
                    | (c5_1[2] << 11) | (db << 8)
                    | (dt1 << 5) | (dt2 << 2) | 2 | flip
                )
                lo = 0
                for idx_arr, p_arr in ((idx1, dp1), (idx2, dp2)):
                    for i, pidx in zip(idx_arr, p_arr):
                        lo |= (pidx & 1) << i
                        lo |= ((pidx >> 1) & 1) << (i + 16)
                best_lo = lo

    blk8 = struct.pack("<Q", (best_hi << 32) | best_lo)
    return alpha8, blk8


def decode_bclim(data: bytes) -> tuple[Image.Image, BclimMeta]:
    meta = parse_bclim_meta(data)
    w, h, fmt = meta.width, meta.height, meta.fmt
    pw, ph = bclim_padded_dims(meta)
    tiles_x = pw // 8
    tiles_y = ph // 8
    pix = data[: meta.data_size]

    img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    px = img.load()

    def put(x: int, y: int, rgba: tuple[int, int, int, int]) -> None:
        if 0 <= x < w and 0 <= y < h:
            px[x, y] = rgba

    if fmt in (10, 11):
        stride = 8 if fmt == 10 else 16
        idx = 0
        for ty in range(tiles_y):
            for tx in range(tiles_x):
                for sy in range(2):
                    for sx in range(2):
                        if fmt == 11:
                            a8 = pix[idx : idx + 8]
                            b8 = pix[idx + 8 : idx + 16]
                        else:
                            a8 = None
                            b8 = pix[idx : idx + 8]
                        idx += stride
                        blk = decode_etc1_block(b8, a8)
                        for py in range(4):
                            for px_ in range(4):
                                put(tx * 8 + sx * 4 + px_, ty * 8 + sy * 4 + py, blk[py * 4 + px_])
        return img, meta

    idx = 0
    for ty in range(tiles_y):
        for tx in range(tiles_x):
            for k in range(64):
                mx, my = morton_xy(k)
                gx = tx * 8 + mx
                gy = ty * 8 + my
                if fmt == 13:  # A4
                    b = pix[idx >> 1]
                    nib = (b & 0x0F) if (idx & 1) == 0 else (b >> 4)
                    put(gx, gy, (255, 255, 255, nib * 17))
                    idx += 1
                elif fmt == 12:  # L4
                    b = pix[idx >> 1]
                    nib = (b & 0x0F) if (idx & 1) == 0 else (b >> 4)
                    v = nib * 17
                    put(gx, gy, (v, v, v, 255))
                    idx += 1
                elif fmt == 0:  # L8
                    v = pix[idx]
                    put(gx, gy, (v, v, v, 255))
                    idx += 1
                elif fmt == 1:  # A8
                    a = pix[idx]
                    put(gx, gy, (255, 255, 255, a))
                    idx += 1
                elif fmt == 2:  # LA4
                    b = pix[idx]
                    a = (b & 0x0F) * 17
                    l = (b >> 4) * 17
                    put(gx, gy, (l, l, l, a))
                    idx += 1
                elif fmt == 3:  # LA8
                    b0, b1 = pix[idx], pix[idx + 1]
                    put(gx, gy, (b1, b1, b1, b0))
                    idx += 2
                elif fmt == 8:  # RGBA4
                    val = struct.unpack_from("<H", pix, idx)[0]
                    a = (val & 0xF) * 17
                    b = ((val >> 4) & 0xF) * 17
                    g = ((val >> 8) & 0xF) * 17
                    r = ((val >> 12) & 0xF) * 17
                    put(gx, gy, (r, g, b, a))
                    idx += 2
                elif fmt == 9:  # RGBA8
                    a, b, g, r = pix[idx], pix[idx + 1], pix[idx + 2], pix[idx + 3]
                    put(gx, gy, (r, g, b, a))
                    idx += 4
                else:
                    raise NotImplementedError(f"Unsupported BCLIM format: {fmt}")
    return img, meta


def encode_bclim(
    img: Image.Image,
    template_bclim: bytes,
    *,
    preserve_x_ge: int | None = None,
    preserve_y_lt: int | None = None,
) -> bytes:
    meta = parse_bclim_meta(template_bclim)
    if img.size != (meta.width, meta.height):
        img = img.resize((meta.width, meta.height), Image.Resampling.LANCZOS)
    rgba_img = img.convert("RGBA")
    px = rgba_img.load()
    w, h, fmt = meta.width, meta.height, meta.fmt
    pw, ph = bclim_padded_dims(meta)
    tiles_x = pw // 8
    tiles_y = ph // 8
    out = bytearray(meta.data_size)

    def get(x: int, y: int) -> tuple[int, int, int, int]:
        if 0 <= x < w and 0 <= y < h:
            return px[x, y]
        return (0, 0, 0, 0)

    if fmt in (10, 11):
        has_alpha = fmt == 11
        stride = 16 if has_alpha else 8
        idx = 0
        for ty in range(tiles_y):
            for tx in range(tiles_x):
                if (preserve_x_ge is not None and tx * 8 >= preserve_x_ge) or (
                    preserve_y_lt is not None and ty * 8 < preserve_y_lt
                ):
                    out[idx : idx + stride * 4] = template_bclim[idx : idx + stride * 4]
                    idx += stride * 4
                    continue
                for sy in range(2):
                    for sx in range(2):
                        sub_rgba = [
                            get(tx * 8 + sx * 4 + px_, ty * 8 + sy * 4 + py)
                            for py in range(4)
                            for px_ in range(4)
                        ]
                        a8, b8 = encode_etc1_block(sub_rgba, has_alpha=has_alpha)
                        if has_alpha:
                            out[idx : idx + 8] = a8
                            out[idx + 8 : idx + 16] = b8
                        else:
                            out[idx : idx + 8] = b8
                        idx += stride
        return bytes(out) + meta.footer

    idx = 0
    for ty in range(tiles_y):
        for tx in range(tiles_x):
            for k in range(64):
                mx, my = morton_xy(k)
                r, g, b, a = get(tx * 8 + mx, ty * 8 + my)
                if fmt == 13:  # A4
                    nib = min(15, (a + 8) // 17)
                    if (idx & 1) == 0:
                        out[idx >> 1] = nib
                    else:
                        out[idx >> 1] |= nib << 4
                    idx += 1
                elif fmt == 12:  # L4
                    lum = (r * 77 + g * 150 + b * 29) >> 8
                    nib = min(15, (lum + 8) // 17)
                    if (idx & 1) == 0:
                        out[idx >> 1] = nib
                    else:
                        out[idx >> 1] |= nib << 4
                    idx += 1
                elif fmt == 0:
                    out[idx] = (r * 77 + g * 150 + b * 29) >> 8
                    idx += 1
                elif fmt == 1:
                    out[idx] = a
                    idx += 1
                elif fmt == 2:
                    lum = (r * 77 + g * 150 + b * 29) >> 8
                    out[idx] = (min(15, (lum + 8) // 17) << 4) | min(15, (a + 8) // 17)
                    idx += 1
                elif fmt == 3:
                    lum = (r * 77 + g * 150 + b * 29) >> 8
                    out[idx] = a
                    out[idx + 1] = lum
                    idx += 2
                elif fmt == 8:
                    val = ((r // 17) << 12) | ((g // 17) << 8) | ((b // 17) << 4) | (a // 17)
                    struct.pack_into("<H", out, idx, val)
                    idx += 2
                elif fmt == 9:
                    out[idx : idx + 4] = bytes((a, b, g, r))
                    idx += 4
                else:
                    raise NotImplementedError(f"Unsupported BCLIM encode format: {fmt}")

    return bytes(out) + meta.footer


def cmd_unpack(args: argparse.Namespace) -> int:
    data = Path(args.la2).read_bytes()
    arc = parse_darc(data)
    out_dir = Path(args.out_dir)
    count = 0
    for ent in arc.entries:
        if ent.is_dir:
            continue
        dst = out_dir / ent.full_path
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_bytes(ent.payload)
        count += 1
    print(f"Unpacked {count} files from {args.la2} -> {out_dir}")
    return 0


def cmd_repack(args: argparse.Namespace) -> int:
    orig_data = Path(args.orig_la2).read_bytes()
    arc = parse_darc(orig_data)
    ovr_dir = Path(args.override_dir)
    overrides: dict[str, bytes] = {}
    for ent in arc.entries:
        if ent.is_dir:
            continue
        cand = ovr_dir / ent.full_path
        if cand.is_file():
            overrides[ent.full_path] = cand.read_bytes()
    rebuilt = build_darc(arc, overrides)
    out_path = Path(args.out_la2)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_bytes(rebuilt)
    print(f"Repacked {args.orig_la2} with {len(overrides)} override(s) -> {out_path} ({len(rebuilt)} bytes)")
    return 0


def cmd_roundtrip(args: argparse.Namespace) -> int:
    orig_data = Path(args.la2).read_bytes()
    arc = parse_darc(orig_data)
    rebuilt = build_darc(arc)
    if rebuilt == orig_data:
        print(f"PASS: {args.la2} round-trip 100% byte-identical ({len(orig_data)} bytes, {len(arc.entries)} entries)")
        return 0
    diff_pos = next((i for i, (a, b) in enumerate(zip(orig_data, rebuilt)) if a != b), min(len(orig_data), len(rebuilt)))
    print(
        f"FAIL: {args.la2} round-trip mismatch! orig={len(orig_data)} rebuilt={len(rebuilt)} first_diff=0x{diff_pos:X}",
        file=sys.stderr,
    )
    return 1


def cmd_preview(args: argparse.Namespace) -> int:
    data = Path(args.la2).read_bytes()
    arc = parse_darc(data)
    items: list[tuple[str, Image.Image, BclimMeta]] = []
    for ent in arc.entries:
        if not ent.is_dir and ent.full_path.lower().endswith(".bclim"):
            try:
                im, meta = decode_bclim(ent.payload)
                items.append((Path(ent.full_path).name, im, meta))
            except Exception as e:
                print(f"WARN skip {ent.full_path}: {e}")

    if not items:
        raise ValueError(f"No decodable BCLIM entries in {args.la2}")

    cols = 2
    cell_w = max(max(im.width for _, im, _ in items) + 40, 320)
    cell_h = max(im.height for _, im, _ in items) + 34
    rows = math.ceil(len(items) / cols)
    canvas = Image.new("RGBA", (cols * cell_w + 20, rows * cell_h + 20), (32, 36, 40, 255))
    draw = ImageDraw.Draw(canvas)

    for idx, (name, im, meta) in enumerate(items):
        r = idx // cols
        c = idx % cols
        x0 = 10 + c * cell_w
        y0 = 10 + r * cell_h
        draw.rectangle([x0, y0, x0 + cell_w - 8, y0 + cell_h - 6], outline=(70, 76, 84, 255), fill=(40, 44, 52, 255))
        draw.text((x0 + 8, y0 + 4), f"{name} ({meta.width}x{meta.height} fmt={meta.fmt})", fill=(210, 220, 235, 255))
        # Draw checkerboard or dark pad behind texture
        tx, ty = x0 + 8, y0 + 22
        draw.rectangle([tx - 1, ty - 1, tx + im.width, ty + im.height], outline=(90, 96, 106, 255), fill=(20, 22, 26, 255))
        canvas.alpha_composite(im, (tx, ty))

    out_path = Path(args.out_png)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(out_path)
    print(f"Rendered {len(items)} BCLIM texture(s) -> {out_path}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="3DS DARC & BCLIM utility")
    sub = p.add_subparsers(dest="cmd", required=True)

    p_un = sub.add_parser("unpack", help="Unpack .la2 DARC archive")
    p_un.add_argument("la2")
    p_un.add_argument("out_dir")
    p_un.set_defaults(func=cmd_unpack)

    p_re = sub.add_parser("repack", help="Repack .la2 with modified files")
    p_re.add_argument("orig_la2")
    p_re.add_argument("override_dir")
    p_re.add_argument("out_la2")
    p_re.set_defaults(func=cmd_repack)

    p_rt = sub.add_parser("roundtrip-test", help="Verify byte-identical DARC repack")
    p_rt.add_argument("la2")
    p_rt.set_defaults(func=cmd_roundtrip)

    p_pv = sub.add_parser("preview", help="Render BCLIM contact sheet PNG")
    p_pv.add_argument("la2")
    p_pv.add_argument("out_png")
    p_pv.set_defaults(func=cmd_preview)
    return p


def main() -> int:
    return build_parser().parse_args().func(build_parser().parse_args())


if __name__ == "__main__":
    raise SystemExit(main())
