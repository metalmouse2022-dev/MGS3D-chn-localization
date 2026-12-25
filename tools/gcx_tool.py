#!/usr/bin/env python3
"""MGS3D GCX parser, round-trip verifier, and surgical string/FON patcher."""

from __future__ import annotations

import argparse
import struct
import sys
from dataclasses import dataclass
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import mgs3_codec as mc  # noqa: E402


def gcx_crypt(data: bytes, seed: int) -> bytes:
    s = seed & 0xFFFFFFFF
    out = bytearray(len(data))
    for i, b in enumerate(data):
        s = (s * 0x7D2B89DD + 0xCF9) & 0xFFFFFFFF
        out[i] = b ^ ((s >> 15) & 0xFF)
    return bytes(out)


@dataclass
class GcxFile:
    prefix: bytes  # timestamp + proc table + 0xFFFFFFFF
    blk_sz: int
    res_off: int
    str_rel: int
    fon_rel: int
    seed: int
    header_extra: bytes  # bytes between seed+4 and entries[0]
    entries: list[int]
    str_plain: bytes
    fon_raw: bytes  # includes leading u32 font_bytes when present
    script_tail: bytes  # from hb + blk_sz to end of GCX


def parse_gcx(data: bytes) -> GcxFile:
    p_ff = data.find(b"\xff\xff\xff\xff", 4)
    if p_ff == -1 or p_ff + 28 > len(data):
        raise ValueError("Invalid GCX: missing 0xFFFFFFFF proc terminator")
    hb = p_ff + 4
    blk_sz, res_off, str_rel, fon_rel = struct.unpack_from("<IIII", data, hb)
    seed = struct.unpack_from("<I", data, hb + 16)[0]
    tbl_start = res_off if res_off == str_rel else (res_off + 4)
    if not (0x14 <= res_off <= tbl_start <= str_rel <= fon_rel <= blk_sz):
        raise ValueError(
            f"Invalid GCX offsets: res=0x{res_off:X} str=0x{str_rel:X} fon=0x{fon_rel:X} blk=0x{blk_sz:X}"
        )
    header_extra = data[hb + 20 : hb + tbl_start]
    n_ents = (str_rel - tbl_start) // 4
    entries = list(struct.unpack_from(f"<{n_ents}I", data, hb + tbl_start)) if n_ents else []
    str_plain = gcx_crypt(data[hb + str_rel : hb + fon_rel], seed) if str_rel < fon_rel else b""
    fon_raw = data[hb + fon_rel : hb + blk_sz]
    script_tail = data[hb + blk_sz :]
    return GcxFile(
        prefix=data[:hb],
        blk_sz=blk_sz,
        res_off=res_off,
        str_rel=str_rel,
        fon_rel=fon_rel,
        seed=seed,
        header_extra=header_extra,
        entries=entries,
        str_plain=str_plain,
        fon_raw=fon_raw,
        script_tail=script_tail,
    )


def build_gcx(gcx: GcxFile) -> bytes:
    str_enc = gcx_crypt(gcx.str_plain, gcx.seed)
    tbl_start = gcx.res_off if (not gcx.entries and gcx.res_off == gcx.str_rel) else (gcx.res_off + 4)
    str_rel = tbl_start + len(gcx.entries) * 4
    fon_rel = str_rel + len(str_enc)
    blk_sz = fon_rel + len(gcx.fon_raw)

    out = bytearray()
    out.extend(gcx.prefix)
    out.extend(struct.pack("<IIIII", blk_sz, gcx.res_off, str_rel, fon_rel, gcx.seed))
    out.extend(gcx.header_extra)
    out.extend(struct.pack(f"<{len(gcx.entries)}I", *gcx.entries))
    out.extend(str_enc)
    out.extend(gcx.fon_raw)
    out.extend(gcx.script_tail)
    return bytes(out)


def extract_str_entries(gcx: GcxFile) -> list[tuple[int, int, bytes]]:
    """Return [(entry_idx, offset, raw_plain_bytes_without_nul)] for all 0x80-flagged entries."""
    out: list[tuple[int, int, bytes]] = []
    for idx, val in enumerate(gcx.entries):
        if (val >> 24) == 0x80:
            off = val & 0x00FFFFFF
            z = gcx.str_plain.find(b"\x00", off)
            raw = gcx.str_plain[off:z] if z != -1 else gcx.str_plain[off:]
            out.append((idx, off, raw))
    return out


def patch_gcx_strings(
    gcx: GcxFile,
    replacements: dict[int, str],
    font_size: int = 14,
) -> tuple[GcxFile, mc.InlineGlyphPool]:
    """Surgically replace selected 0x80 string entries with Simplified Chinese,
    preserving untouched Japanese entries (remapping their 0x8Cxx glyphs cleanly)
    and all non-0x80 binary entries byte-for-byte.
    """
    str_entries = extract_str_entries(gcx)
    if not str_entries:
        raise ValueError("GCX has no 0x80 string entries")

    first_str_off = min(off for _, off, _ in str_entries)
    has_interleaved = any(
        (val >> 24) != 0x80 and (val & 0x00FFFFFF) >= first_str_off
        for val in gcx.entries
    )

    orig_fon_bytes = gcx.fon_raw[4:] if len(gcx.fon_raw) >= 4 else b""
    new_entries = list(gcx.entries)

    if has_interleaved:
        # Preserve entire original str_plain prefix intact so interleaved non-0x80 structs
        # and untouched 0x80 strings keep exact byte offsets, while reclaiming freed kanji slots.
        orig_glyphs = [orig_fon_bytes[i : i + 64] for i in range(0, len(orig_fon_bytes) // 64 * 64, 64)]
        used_old: set[int] = set()

        def scan_kanji_indices(buf: bytes) -> None:
            i = 0
            n = len(buf)
            while i < n:
                b0 = buf[i]
                if b0 < 0x80:
                    i += 1
                elif i + 1 < n:
                    b1 = buf[i + 1]
                    if 0x8C <= b0 <= 0x8F and b1 >= 1:
                        k_idx = (b0 - 0x8C) * 255 + b1
                        if 1 <= k_idx <= len(orig_glyphs):
                            used_old.add(k_idx)
                    elif 0x94 <= b0 <= 0x97 and b1 >= 1:
                        k_idx = 1020 + (b0 - 0x94) * 255 + b1
                        if 1 <= k_idx <= len(orig_glyphs):
                            used_old.add(k_idx)
                    i += 2
                else:
                    i += 1

        scan_kanji_indices(gcx.str_plain[:first_str_off])
        for idx, _off, raw in str_entries:
            if idx not in replacements:
                scan_kanji_indices(raw)

        reclaim = [k for k in range(1, len(orig_glyphs) + 1) if k not in used_old]
        pool = mc.InlineGlyphPool(
            base_hi=0x8C,
            font_path=mc.HARMONY_MEDIUM,
            font_size=font_size,
            initial_glyphs=orig_glyphs,
            reclaim_slots=reclaim,
        )
        new_str_buf = bytearray(gcx.str_plain)
        for idx, _off, raw in str_entries:
            if idx in replacements:
                encoded = mc.encode_chinese_text(replacements[idx], pool, ascii_2byte=False)
            else:
                encoded = raw
            new_off = len(new_str_buf)
            new_str_buf.extend(encoded)
            new_str_buf.append(0)
            new_entries[idx] = 0x80000000 | new_off
    else:
        pool = mc.InlineGlyphPool(base_hi=0x8C, font_path=mc.HARMONY_MEDIUM, font_size=font_size)
        old_to_new_glyph: dict[int, bytes] = {}

        def remap_untouched_kanji(raw: bytes) -> bytes:
            out = bytearray()
            i = 0
            n = len(raw)
            while i < n:
                b0 = raw[i]
                if b0 < 0x80:
                    out.append(b0)
                    i += 1
                elif i + 1 < n:
                    b1 = raw[i + 1]
                    if (0x8C <= b0 <= 0x8F or 0x94 <= b0 <= 0x97) and b1 >= 1:
                        if 0x8C <= b0 <= 0x8F:
                            old_idx = (b0 - 0x8C) * 255 + b1
                        else:
                            old_idx = 1020 + (b0 - 0x94) * 255 + b1
                        if old_idx not in old_to_new_glyph:
                            g_off = (old_idx - 1) * 64
                            if g_off + 64 > len(orig_fon_bytes):
                                raise ValueError(f"Original FON glyph index {old_idx} out of bounds")
                            new_idx = pool.add_raw_glyph(orig_fon_bytes[g_off : g_off + 64])
                            old_to_new_glyph[old_idx] = pool.index_to_bytes(new_idx)
                        out.extend(old_to_new_glyph[old_idx])
                    else:
                        out.extend((b0, b1))
                    i += 2
                else:
                    out.append(b0)
                    i += 1
            return bytes(out)

        new_str_buf = bytearray(gcx.str_plain[:first_str_off])

        # Deduplicate by offset preserving shared offsets where untouched
        offset_to_new: dict[int, int] = {}
        for idx, off, raw in str_entries:
            if idx in replacements:
                encoded = mc.encode_chinese_text(replacements[idx], pool, ascii_2byte=False)
                new_off = len(new_str_buf)
                new_str_buf.extend(encoded)
                new_str_buf.append(0)
                new_entries[idx] = 0x80000000 | new_off
            else:
                if off not in offset_to_new:
                    remapped = remap_untouched_kanji(raw)
                    new_off = len(new_str_buf)
                    new_str_buf.extend(remapped)
                    new_str_buf.append(0)
                    offset_to_new[off] = new_off
                new_entries[idx] = 0x80000000 | offset_to_new[off]

    # Align str_plain end to 4 bytes before FON (matching MGS3 GCX alignment)
    while len(new_str_buf) % 4 != 0:
        new_str_buf.append(0)

    fon_payload = pool.to_bytes()
    if len(gcx.fon_raw) >= 4 or fon_payload:
        new_fon_raw = struct.pack("<I", len(fon_payload)) + fon_payload
    else:
        new_fon_raw = b""

    patched = GcxFile(
        prefix=gcx.prefix,
        blk_sz=0,
        res_off=gcx.res_off,
        str_rel=0,
        fon_rel=0,
        seed=gcx.seed,
        header_extra=gcx.header_extra,
        entries=new_entries,
        str_plain=bytes(new_str_buf),
        fon_raw=new_fon_raw,
        script_tail=gcx.script_tail,
    )
    return patched, pool


def cmd_roundtrip(args: argparse.Namespace) -> int:
    orig = Path(args.gcx).read_bytes()
    gcx = parse_gcx(orig)
    rebuilt = build_gcx(gcx)
    if rebuilt == orig:
        print(f"PASS: {args.gcx} round-trip 100% byte-identical ({len(orig)} bytes, {len(gcx.entries)} entries)")
        return 0
    diff = next((i for i, (a, b) in enumerate(zip(orig, rebuilt)) if a != b), min(len(orig), len(rebuilt)))
    print(f"FAIL: {args.gcx} mismatch! orig={len(orig)} rebuilt={len(rebuilt)} first_diff=0x{diff:X}", file=sys.stderr)
    return 1


def cmd_dump(args: argparse.Namespace) -> int:
    orig = Path(args.gcx).read_bytes()
    gcx = parse_gcx(orig)
    lines = []
    for idx, off, raw in extract_str_entries(gcx):
        lines.append(f"[{idx:04d}] len={len(raw):3d} | {mc.decode_mgs3_bytes(raw, 0x8C)} || HEX={raw.hex()}")
    Path(args.out_txt).write_text("\n".join(lines), encoding="utf-8")
    if args.out_kanji and len(gcx.fon_raw) > 4:
        mc.render_kanji_sheet(gcx.fon_raw[4:], None, Path(args.out_kanji))
    print(f"Dumped {len(lines)} string(s) from {args.gcx} -> {args.out_txt}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="MGS3D GCX tool")
    sub = p.add_subparsers(dest="cmd", required=True)
    p_rt = sub.add_parser("roundtrip-test")
    p_rt.add_argument("gcx")
    p_rt.set_defaults(func=cmd_roundtrip)

    p_dp = sub.add_parser("dump")
    p_dp.add_argument("gcx")
    p_dp.add_argument("out_txt")
    p_dp.add_argument("--out-kanji")
    p_dp.set_defaults(func=cmd_dump)
    return p


if __name__ == "__main__":
    parser = build_parser()
    a = parser.parse_args()
    raise SystemExit(a.func(a))
