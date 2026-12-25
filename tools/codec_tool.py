#!/usr/bin/env python3
"""MGS3D /codec.dat GCX extractor, locator packer, and stage script_tail patcher.

Verified against .code @ 0x002A8BD8..0x002A8C5C:
  - packed_loc u32 = (size_units << 24) | (byte_offset >> 4)
  - Engine reads (size_units + 1) * 0x2000 bytes starting at (byte_offset & ~0x7FF),
    then offsets buffer by (byte_offset & 0x7F0).
"""

from __future__ import annotations

import struct
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import gcx_tool as gt  # noqa: E402
import inspect_3ds as i3d  # noqa: E402

OPENING_CODECS: list[dict] = [
    {
        "id": "v001a_0_call1",
        "loc": 0x02004838,
        "stage": "/stage/v001a_0/scenerio.gcx",
        "title": "Opening Major Tom Call #1 (v001a_0: Codename Naked Snake / Mask off)",
    },
    {
        "id": "v001a_0_call2",
        "loc": 0x02004553,
        "stage": "/stage/v001a_0/scenerio.gcx",
        "title": "Opening Major Tom Call #2 (v001a_0: Kept you waiting / Sneaking Mission / OSP)",
    },
    {
        "id": "v001a_call_alt",
        "loc": 0x0200434A,
        "stage": "/stage/v001a/scenerio.gcx",
        "title": "Virtuous Mission Opening Call Short Variant (v001a: Codename Naked Snake)",
    },
    {
        "id": "v001a_walk_warn",
        "loc": 0x010421B6,
        "stage": "/stage/v001a/scenerio.gcx",
        "title": "Dremuchij South Warning: Walking Away Without Backpack",
    },
    {
        "id": "v001a_tree_hint",
        "loc": 0x0101A7A8,
        "stage": "/stage/v001a/scenerio.gcx",
        "title": "Dremuchij South Tutorial: Tree Branch & 3DS Gyro Balance for Backpack",
    },
    {
        "id": "v001a_injury_call",
        "loc": 0x02038BD6,
        "stage": "/stage/v001a/scenerio.gcx",
        "title": "First Injury Call: Para-Medic & Major Tom LIFE Gauge",
    },
    {
        "id": "v001a_backpack_get",
        "loc": 0x05004BA1,
        "stage": "/stage/v001a/scenerio.gcx",
        "title": "Backpack Retrieved: Major Tom / Para-Medic / The Boss / Survival Viewer / Save",
    },
]


def unpack_codec_locator(loc: int) -> tuple[int, int, int, int]:
    """Return (byte_off, sector_off, in_sec_off, read_size) matching .code @0x2A8C00."""
    off = (loc & 0x00FFFFFF) << 4
    sec_off = off & ~0x7FF
    in_sec = off & 0x7F0
    size_units = (loc >> 24) & 0xFF
    read_size = (size_units + 1) * 0x2000
    return off, sec_off, in_sec, read_size


def pack_codec_locator(byte_off: int, rec_len: int) -> int:
    """Encode packed u32 locator for any 16-byte-aligned offset and byte length."""
    assert byte_off % 16 == 0, f"Offset 0x{byte_off:X} not 16-byte aligned"
    assert (byte_off >> 4) <= 0x00FFFFFF, f"Offset 0x{byte_off:X} overflows 24-bit unit address"
    in_sec = byte_off & 0x7F0
    size_units = (in_sec + rec_len - 1) // 0x2000
    assert 0 <= size_units <= 0xFF, f"Record too large ({rec_len} B) for 8-bit size_units"
    return (size_units << 24) | (byte_off >> 4)


def validate_gcx_record(rec: bytes, label: str = "") -> tuple[int, int, int]:
    """Verify exact self-describing GCX lengths and .code @0x1082B4..0x1082D4 main_proc invariant."""
    tag = f" ({label})" if label else ""
    p_ff = rec.find(b"\xff\xff\xff\xff", 4)
    if p_ff == -1:
        raise ValueError(f"Missing 0xFFFFFFFF proc terminator{tag}")
    hb = p_ff + 4
    if hb + 4 > len(rec):
        raise ValueError(f"Truncated GCX block header{tag}")
    blk_sz = struct.unpack_from("<I", rec, hb)[0]
    tail_off = hb + blk_sz
    if tail_off + 4 > len(rec):
        raise ValueError(f"Truncated script_tail header{tag}: tail_off=0x{tail_off:X}, len=0x{len(rec):X}")
    main_off = struct.unpack_from("<I", rec, tail_off)[0]
    if tail_off + 8 + main_off > len(rec):
        raise ValueError(
            f"main_proc header out of bounds{tag}: main_off=0x{main_off:X}, tail_len=0x{len(rec) - tail_off:X}"
        )
    main_sz = struct.unpack_from("<I", rec, tail_off + 4 + main_off)[0]
    exact_end = tail_off + 8 + main_off + main_sz
    if exact_end > len(rec):
        raise ValueError(
            f"main_proc body truncated{tag}: exact_end=0x{exact_end:X} > len=0x{len(rec):X}"
        )
    trailing = rec[exact_end:]
    if len(trailing) > 15 or any(b != 0 for b in trailing):
        raise ValueError(
            f"Unexpected trailing bytes after main_proc{tag}: trailing={len(trailing)} B"
        )
    main_b0 = rec[tail_off + 8 + main_off]
    if (main_b0 & 0xF0) != 0x80:
        raise ValueError(
            f"Invalid main_proc first byte 0x{main_b0:02X} (expected 0x8x nibble){tag}"
        )
    return tail_off, main_off, main_sz


def extract_codec_record(cdat: bytes, loc: int) -> bytes:
    """Extract one exact GCX record from /codec.dat using self-describing GCX boundaries."""
    off, _sec, _in_sec, read_size = unpack_codec_locator(loc)
    p_ff = cdat.find(b"\xff\xff\xff\xff", off + 4, off + 0x1000)
    if p_ff == -1:
        raise ValueError(f"Missing 0xFFFFFFFF proc terminator near 0x{off:X}")
    hb = p_ff + 4
    blk_sz = struct.unpack_from("<I", cdat, hb)[0]
    tail_off = hb + blk_sz
    main_off = struct.unpack_from("<I", cdat, tail_off)[0]
    main_sz = struct.unpack_from("<I", cdat, tail_off + 4 + main_off)[0]
    exact_end = tail_off + 8 + main_off + main_sz
    rec_len = exact_end - off
    if rec_len <= 0 or exact_end > len(cdat) or rec_len > read_size:
        raise ValueError(
            f"Invalid self-describing GCX length {rec_len} at 0x{off:X} (read_size={read_size})"
        )
    rec = cdat[off:exact_end]
    validate_gcx_record(rec, f"orig@0x{off:X}")
    return rec


def read_romfs_file_from_cia(cia_path: Path, romfs_path: str) -> bytes:
    keys, _ = i3d.load_aes_keys(None)
    with cia_path.open("rb") as f:
        _, _, parts = i3d.parse_container_partitions(f, cia_path)
        info = i3d.parse_ncch_header(f, parts[0])
        _pri, sec, _ = i3d.resolve_section_keys(info, keys)
        _, files = i3d.parse_romfs_tree(f, info, sec)
        fmap = {p: (o, s) for p, o, s in files}
        off, sz = fmap[romfs_path]
        return i3d.read_section(f, info, info.romfs_off, 3, off, sz, sec)


def patch_stage_codec_locator(gcx_bytes: bytes, old_loc: int, new_loc: int) -> bytes:
    """Replace exact codec locator opcode argument `63 ec 11 33 01 05 37 0a <old_loc>` in stage script_tail."""
    g = gt.parse_gcx(gcx_bytes)
    sig_prefix = bytes.fromhex("63ec11330105370a")
    old_pat = sig_prefix + struct.pack("<I", old_loc)
    new_pat = sig_prefix + struct.pack("<I", new_loc)
    cnt = g.script_tail.count(old_pat)
    if cnt != 1:
        raise ValueError(f"Expected 1 locator match for 0x{old_loc:08X} in script_tail, found {cnt}")
    patched_tail = g.script_tail.replace(old_pat, new_pat, 1)
    rebuilt = gt.GcxFile(
        prefix=g.prefix,
        blk_sz=g.blk_sz,
        res_off=g.res_off,
        str_rel=g.str_rel,
        fon_rel=g.fon_rel,
        seed=g.seed,
        header_extra=g.header_extra,
        entries=g.entries,
        str_plain=g.str_plain,
        fon_raw=g.fon_raw,
        script_tail=patched_tail,
    )
    return gt.build_gcx(rebuilt)
