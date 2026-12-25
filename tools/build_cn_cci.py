#!/usr/bin/env python3
"""Zero-temp-file, single-pass streaming builder for standalone Simplified Chinese .cci.

Merges the verified LayeredFS RomFS overlay into a clean decrypted (NoCrypto=True)
NCSD cartridge image, rebuilds the full 3-level IVFC SHA-256 hash tree and NCCH/NCSD
headers, and performs comprehensive offline hash & file-parity verification.
"""

from __future__ import annotations

import argparse
import hashlib
import struct
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import inspect_3ds as i3d  # noqa: E402

BLK_SZ = 0x1000
BLK_SHIFT = 12
MU = 0x200
IO_CHUNK = 4 * 1024 * 1024

# Verified 2-byte in-place BLZ patch for MGS3D (CTR-P-AMGJ) .code:
# Expands 0x04 subtitle actor allocation at VA 0x0063B718 (file 0x53B718)
# from 0x00001460 (5,216 B -> 5,128 B buf) to 0x00002800 (10,240 B -> 10,152 B buf).
# Both bytes are standalone BLZ literals with zero back-references.
SUB4_BLZ_OFF = 3496676  # 0x355AE4 in compressed .code
SUB4_BLZ_ORIG = b"\x60\x14"
SUB4_BLZ_NEW = b"\x00\x28"
SUB4_DEC_OFF = 0x53B718


def blz_decompress(data: bytes) -> bytes:
    """Decompress 3DS ExeFS .code BLZ payload."""
    top_bot, inc_len = struct.unpack_from("<II", data, len(data) - 8)
    bot_len = (top_bot >> 24) & 0xFF
    top_len = top_bot & 0xFFFFFF
    total = len(data) + inc_len
    out = bytearray(total)
    out[: len(data)] = data
    in_pos = len(data) - bot_len
    out_pos = total
    stop_pos = len(data) - top_len
    while in_pos > stop_pos:
        in_pos -= 1
        flags = data[in_pos]
        for _ in range(8):
            if in_pos <= stop_pos:
                break
            if flags & 0x80:
                in_pos -= 2
                d = (data[in_pos + 1] << 8) | data[in_pos]
                length = ((d >> 12) & 0xF) + 3
                disp = (d & 0xFFF) + 3
                for _ in range(length):
                    out_pos -= 1
                    out[out_pos] = out[out_pos + disp]
            else:
                in_pos -= 1
                out_pos -= 1
                out[out_pos] = data[in_pos]
            flags = (flags << 1) & 0xFF
    return bytes(out)

DEFAULT_BASE_CCI = Path("Metal Gear Solid 3D - Snake Eater (Japan).cci")
DEFAULT_OVERLAY = Path("build/layeredfs/000400000007A000/romfs")
DEFAULT_OUT_CCI = Path("Metal Gear Solid 3D - Snake Eater (CHS).cci")


class BlockHashWriter:
    """Writes data to a file stream while accumulating SHA-256 digests per 4 KB block."""

    def __init__(self, dst, block_size: int = BLK_SZ):
        self.dst = dst
        self.block_size = block_size
        self.buf = bytearray()
        self.hashes = bytearray()
        self.total_written = 0

    def write(self, data: bytes | bytearray | memoryview) -> None:
        mv = memoryview(data)
        self.dst.write(mv)
        self.total_written += len(mv)

        pos = 0
        n = len(mv)
        if self.buf:
            need = self.block_size - len(self.buf)
            take = min(need, n)
            self.buf.extend(mv[:take])
            pos += take
            if len(self.buf) == self.block_size:
                self.hashes.extend(hashlib.sha256(self.buf).digest())
                self.buf.clear()

        while pos + self.block_size <= n:
            self.hashes.extend(hashlib.sha256(mv[pos : pos + self.block_size]).digest())
            pos += self.block_size

        if pos < n:
            self.buf.extend(mv[pos:])

    def write_zeros(self, count: int) -> None:
        rem = count
        zeros = b"\x00" * min(IO_CHUNK, max(1, count))
        while rem > 0:
            take = min(rem, len(zeros))
            self.write(zeros[:take])
            rem -= take

    def pad_to_block(self) -> int:
        rem = self.total_written % self.block_size
        pad = (self.block_size - rem) if rem else 0
        if pad:
            self.write_zeros(pad)
        assert not self.buf
        return pad


def hash_blocks(data: bytes, block_size: int = BLK_SZ) -> tuple[bytes, bytes]:
    """Pad data to block_size and return (padded_bytes, concatenated_sha256_digests)."""
    rem = len(data) % block_size
    padded = data + (b"\x00" * (block_size - rem) if rem else b"")
    digests = bytearray()
    for off in range(0, len(padded), block_size):
        digests.extend(hashlib.sha256(padded[off : off + block_size]).digest())
    return padded, bytes(digests)


def collect_romfs_entries(dmeta: bytes, fmeta: bytes, data_base: int) -> list[tuple[str, int, int, int]]:
    """Return [(rel_path, fmeta_entry_off, orig_abs_off_from_romfs, orig_size)] for all files."""
    out: list[tuple[str, int, int, int]] = []
    stack: list[tuple[int, str]] = [(0, "")]
    while stack:
        doff, prefix = stack.pop()
        _parent, _sib, child_dir, child_file, _hnext, nlen = struct.unpack_from("<6I", dmeta, doff)
        name = dmeta[doff + 24 : doff + 24 + nlen].decode("utf-16-le", "replace") if nlen else ""
        cur = f"{prefix}/{name}" if name else prefix

        fo = child_file
        while fo != 0xFFFFFFFF:
            _fp, fsib, foff, fsz, _fh, fnlen = struct.unpack_from("<IIQQII", fmeta, fo)
            fname = fmeta[fo + 32 : fo + 32 + fnlen].decode("utf-16-le", "replace")
            rel = f"{cur}/{fname}" if cur else f"/{fname}"
            out.append((rel, fo, data_base + foff, fsz))
            fo = fsib

        children: list[int] = []
        co = child_dir
        while co != 0xFFFFFFFF:
            children.append(co)
            _, co, _, _, _, _ = struct.unpack_from("<6I", dmeta, co)
        for co in reversed(children):
            stack.append((co, cur))
    return out


def stream_copy(src, dst, abs_off: int, length: int) -> None:
    src.seek(abs_off)
    rem = length
    while rem > 0:
        buf = src.read(min(IO_CHUNK, rem))
        if not buf:
            raise EOFError(f"Unexpected EOF reading at 0x{abs_off:X}")
        dst.write(buf)
        rem -= len(buf)


def stream_hash_file(src, abs_off: int, length: int) -> bytes:
    src.seek(abs_off)
    h = hashlib.sha256()
    rem = length
    while rem > 0:
        buf = src.read(min(IO_CHUNK, rem))
        if not buf:
            raise EOFError(f"Unexpected EOF hashing at 0x{abs_off:X}")
        h.update(buf)
        rem -= len(buf)
    return h.digest()


def verify_cn_cci(base_cci: Path, overlay_root: Path, out_cci: Path, patch_sub4_buf: bool = False) -> None:
    """Comprehensive offline verification of headers, ExeFS, IVFC 3-level hash tree, and overlay files."""
    print("\n=== Verifying standalone Chinese .cci ===", flush=True)
    with base_cci.open("rb") as fb, out_cci.open("rb") as fo:
        kind_b, _, parts_b = i3d.parse_container_partitions(fb, base_cci)
        kind_o, _, parts_o = i3d.parse_container_partitions(fo, out_cci)
        assert kind_b == "NCSD" and kind_o == "NCSD"
        assert len(parts_o) == len(parts_b) == 2

        info_b = i3d.parse_ncch_header(fb, parts_b[0])
        info_o = i3d.parse_ncch_header(fo, parts_o[0])
        assert info_o.no_crypto, "Output Partition 0 must have NoCrypto=True"

        # 1. Verify Partition 0 ExeFS & Partition 1 Manual
        assert info_b.exefs_off == info_o.exefs_off and info_b.exefs_sz == info_o.exefs_sz
        if patch_sub4_buf:
            fo.seek(parts_o[0].offset)
            ncch_p0 = fo.read(0x200)
            fo.seek(0x1200)
            assert fo.read(0x100) == ncch_p0[0x100:0x200], "NCSD P0 header copy mismatch!"
            exefs_hsz = struct.unpack_from("<I", ncch_p0, 0x1A8)[0] * MU
            fo.seek(parts_o[0].offset + info_o.exefs_off)
            eh_o = fo.read(0x200)
            assert hashlib.sha256(eh_o[:exefs_hsz]).digest() == ncch_p0[0x1C0:0x1E0], "NCCH ExeFS hash mismatch!"
            fb.seek(parts_b[0].offset + info_b.exefs_off)
            eh_b = fb.read(0x200)
            for k in range(10):
                nm = eh_o[k * 16 : k * 16 + 8].rstrip(b"\x00").decode("ascii", "ignore")
                eoff, esz = struct.unpack_from("<II", eh_o, k * 16 + 8)
                if not nm:
                    continue
                h_stored = eh_o[0x200 - (k + 1) * 32 : 0x200 - k * 32]
                fo.seek(parts_o[0].offset + info_o.exefs_off + 0x200 + eoff)
                payload_o = fo.read(esz)
                assert hashlib.sha256(payload_o).digest() == h_stored, f"ExeFS {nm} SHA-256 mismatch!"
                fb.seek(parts_b[0].offset + info_b.exefs_off + 0x200 + eoff)
                payload_b = fb.read(esz)
                if nm == ".code":
                    assert payload_b[SUB4_BLZ_OFF : SUB4_BLZ_OFF + 2] == SUB4_BLZ_ORIG
                    assert payload_o[SUB4_BLZ_OFF : SUB4_BLZ_OFF + 2] == SUB4_BLZ_NEW
                    dec_b = blz_decompress(payload_b)
                    dec_o = blz_decompress(payload_o)
                    diffs = [(i, dec_b[i], dec_o[i]) for i in range(len(dec_b)) if dec_b[i] != dec_o[i]]
                    assert diffs == [
                        (SUB4_DEC_OFF, SUB4_BLZ_ORIG[0], SUB4_BLZ_NEW[0]),
                        (SUB4_DEC_OFF + 1, SUB4_BLZ_ORIG[1], SUB4_BLZ_NEW[1]),
                    ], f"Unexpected .code BLZ diff: {diffs[:5]}"
                else:
                    assert payload_o == payload_b, f"Untouched ExeFS entry {nm} changed!"
            # Also verify ExHeader (0x200..0xA00) untouched
            assert stream_hash_file(fb, parts_b[0].offset + 0x200, 0x800) == stream_hash_file(
                fo, parts_o[0].offset + 0x200, 0x800
            ), "ExHeader changed!"
        else:
            h_exefs_b = stream_hash_file(fb, parts_b[0].offset + info_b.exefs_off, info_b.exefs_sz)
            h_exefs_o = stream_hash_file(fo, parts_o[0].offset + info_o.exefs_off, info_o.exefs_sz)
            assert h_exefs_b == h_exefs_o, "Partition 0 ExeFS hash mismatch!"

        assert parts_b[1].size == parts_o[1].size
        h_p1_b = stream_hash_file(fb, parts_b[1].offset, parts_b[1].size)
        h_p1_o = stream_hash_file(fo, parts_o[1].offset, parts_o[1].size)
        assert h_p1_b == h_p1_o, "Partition 1 Manual hash mismatch!"
        exefs_msg = ".code sub4 2-byte BLZ patch (0x1460->0x2800) + ExeFS/NCCH SHA-256" if patch_sub4_buf else "Base ExeFS"
        print(f"  [PASS 1/5] {exefs_msg} & Partition 1 Manual 100% verified.", flush=True)

        # 2. Verify NCCH RomFS superblock hash + full IVFC Master->L1->L2->L3 hash tree
        p0_off = parts_o[0].offset
        fo.seek(p0_off)
        ncch_o = fo.read(0x200)
        romfs_hsz = struct.unpack_from("<I", ncch_o, 0x1B8)[0] * MU
        romfs_abs = p0_off + info_o.romfs_off

        fo.seek(romfs_abs)
        sb = fo.read(romfs_hsz)
        assert hashlib.sha256(sb).digest() == ncch_o[0x1E0:0x200], "NCCH RomFS superblock hash mismatch!"

        magic, ivfc_id, master_sz = struct.unpack_from("<4sII", sb, 0)
        assert magic == b"IVFC" and ivfc_id == 0x10000
        l1_log, l1_sz, _ = struct.unpack_from("<QQI", sb, 0x0C)
        l2_log, l2_sz, _ = struct.unpack_from("<QQI", sb, 0x24)
        l3_log, l3_sz, _ = struct.unpack_from("<QQI", sb, 0x3C)
        l3_phys = i3d.align_up(0x60 + master_sz, BLK_SZ)
        l1_phys = l3_phys + i3d.align_up(l3_sz, BLK_SZ)
        l2_phys = l1_phys + i3d.align_up(l1_sz, BLK_SZ)
        assert i3d.align_up(l2_phys + i3d.align_up(l2_sz, BLK_SZ), BLK_SZ) == info_o.romfs_sz

        # Check ALL Master hashes -> ALL L1 blocks
        fo.seek(romfs_abs + l1_phys)
        l1_padded = fo.read(i3d.align_up(l1_sz, BLK_SZ))
        for i in range(master_sz // 32):
            exp = sb[0x60 + i * 32 : 0x60 + (i + 1) * 32]
            got = hashlib.sha256(l1_padded[i * BLK_SZ : (i + 1) * BLK_SZ]).digest()
            assert got == exp, f"Master->L1 hash mismatch at block {i}"

        # Check ALL L1 hashes -> ALL L2 blocks
        fo.seek(romfs_abs + l2_phys)
        l2_padded = fo.read(i3d.align_up(l2_sz, BLK_SZ))
        for i in range(l1_sz // 32):
            exp = l1_padded[i * 32 : (i + 1) * 32]
            got = hashlib.sha256(l2_padded[i * BLK_SZ : (i + 1) * BLK_SZ]).digest()
            assert got == exp, f"L1->L2 hash mismatch at block {i}"

        # Check ALL L2 hashes -> ALL L3 blocks (full sequential stream pass)
        fo.seek(romfs_abs + l3_phys)
        n_l3_blk = l2_sz // 32
        for i in range(n_l3_blk):
            blk = fo.read(BLK_SZ)
            exp = l2_padded[i * 32 : (i + 1) * 32]
            got = hashlib.sha256(blk).digest()
            assert got == exp, f"L2->L3 hash mismatch at block {i}"
        print(
            f"  [PASS 2/5] Full IVFC 3-level hash tree verified "
            f"(master={master_sz//32}, L1={l1_sz//32}, L2={n_l3_blk} blocks = 100% SHA-256 valid).",
            flush=True,
        )

        # 3. Parse RomFS directory/file tree from output CCI and check 917 total files
        _, files_b = i3d.parse_romfs_tree(fb, info_b, None)
        _, files_o = i3d.parse_romfs_tree(fo, info_o, None)
        assert len(files_o) == len(files_b) == 917, f"RomFS file count mismatch: {len(files_o)}"
        fmap_b = {p: (o, s) for p, o, s in files_b}
        fmap_o = {p: (o, s) for p, o, s in files_o}
        assert set(fmap_b) == set(fmap_o), "RomFS path set changed!"
        print("  [PASS 3/5] RomFS file tree valid (all 917 paths present).", flush=True)

        # 4. Verify ALL 164 localized overlay files read back 100% SHA-256 identical
        ov_files = sorted(p for p in overlay_root.rglob("*") if p.is_file())
        for bp in ov_files:
            rel = "/" + bp.relative_to(overlay_root).as_posix()
            off_o, sz_o = fmap_o[rel]
            exp_sz = bp.stat().st_size
            assert sz_o == exp_sz, f"Size mismatch in CCI for {rel}: {sz_o} != {exp_sz}"
            h_disk = hashlib.sha256(bp.read_bytes()).digest()
            h_cci = stream_hash_file(fo, p0_off + info_o.romfs_off + off_o, sz_o)
            assert h_disk == h_cci, f"SHA-256 mismatch in CCI for {rel}!"
        print(f"  [PASS 4/5] All {len(ov_files)}/{len(ov_files)} localized files read back 100% SHA-256 identical.", flush=True)

        # 5. Spot-check untouched large/small files match base CCI SHA-256
        ov_rels = {"/" + bp.relative_to(overlay_root).as_posix() for bp in ov_files}
        untouched = [p for p in sorted(fmap_b) if p not in ov_rels]
        samples = [untouched[0], untouched[len(untouched) // 2], untouched[-1]]
        for sp in samples:
            ob, sb_len = fmap_b[sp]
            oo, so_len = fmap_o[sp]
            assert sb_len == so_len
            hb = stream_hash_file(fb, parts_b[0].offset + info_b.romfs_off + ob, sb_len)
            ho = stream_hash_file(fo, p0_off + info_o.romfs_off + oo, so_len)
            assert hb == ho, f"Untouched file mismatch: {sp}"
        print(f"  [PASS 5/5] Untouched RomFS samples verified ({len(untouched)} untouched files).", flush=True)


def build_cn_cci(base_cci: Path, overlay_root: Path, out_cci: Path, patch_sub4_buf: bool = False) -> None:
    if out_cci.resolve() == base_cci.resolve():
        raise ValueError("Refusing to overwrite base CCI!")

    t0 = time.time()
    ov_files = sorted(p for p in overlay_root.rglob("*") if p.is_file())
    ov_map = {"/" + p.relative_to(overlay_root).as_posix(): p for p in ov_files}
    if not ov_map:
        raise ValueError(f"No overlay files found in {overlay_root}")

    with base_cci.open("rb") as fb:
        kind, _, parts = i3d.parse_container_partitions(fb, base_cci)
        assert kind == "NCSD" and len(parts) == 2
        info = i3d.parse_ncch_header(fb, parts[0])
        assert info.no_crypto, "Base CCI must already be decrypted (NoCrypto=True)"

        fb.seek(0)
        ncsd_hdr = bytearray(fb.read(0x4000))
        p0_off = parts[0].offset
        fb.seek(p0_off)
        p0_ncch = bytearray(fb.read(0x200))

        # Read original RomFS IVFC + L3 metadata header/tables
        l3_base = i3d.find_romfs_l3_base(fb, info, None)
        rh = i3d.read_section(fb, info, info.romfs_off, 3, l3_base, 0x28, None)
        (_hdr_sz, _dh_off, _dh_sz, dmeta_off, dmeta_sz, _fh_off, _fh_sz, fmeta_off, fmeta_sz, data_off) = struct.unpack(
            "<10I", rh
        )
        meta_buf = bytearray(i3d.read_section(fb, info, info.romfs_off, 3, l3_base, data_off, None))
        dmeta = bytes(meta_buf[dmeta_off : dmeta_off + dmeta_sz])
        fmeta = bytes(meta_buf[fmeta_off : fmeta_off + fmeta_sz])

        entries = collect_romfs_entries(dmeta, fmeta, l3_base + data_off)
        known_paths = {rel for rel, _, _, _ in entries}
        unknown = sorted(set(ov_map) - known_paths)
        if unknown:
            raise ValueError(f"Overlay contains files missing from base RomFS: {unknown[:5]}")

        # Preserve original physical order for optimal streaming locality
        entries.sort(key=lambda item: (item[2], item[0]))

        cur_rel = 0
        plan: list[tuple[str, int, int, Path | None]] = []
        for rel, fmeta_entry_off, orig_abs, orig_sz in entries:
            ov_p = ov_map.get(rel)
            new_sz = ov_p.stat().st_size if ov_p is not None else orig_sz
            cur_rel = i3d.align_up(cur_rel, 16)
            new_foff = cur_rel
            cur_rel += new_sz
            struct.pack_into("<QQ", meta_buf, fmeta_off + fmeta_entry_off + 8, new_foff, new_sz)
            plan.append((rel, orig_abs, new_sz, ov_p))

        # Compute exact IVFC L3 -> L1 -> L2 geometry
        new_l3_sz = data_off + cur_rel
        n_l3_blk = (new_l3_sz + BLK_SZ - 1) // BLK_SZ
        new_l2_sz = n_l3_blk * 32
        n_l2_blk = (new_l2_sz + BLK_SZ - 1) // BLK_SZ
        new_l1_sz = n_l2_blk * 32
        n_l1_blk = (new_l1_sz + BLK_SZ - 1) // BLK_SZ
        new_master_sz = n_l1_blk * 32
        new_romfs_hsz = i3d.align_up(0x60 + new_master_sz, MU)

        new_l3_phys = i3d.align_up(0x60 + new_master_sz, BLK_SZ)
        new_l1_phys = new_l3_phys + i3d.align_up(new_l3_sz, BLK_SZ)
        new_l2_phys = new_l1_phys + i3d.align_up(new_l1_sz, BLK_SZ)
        new_romfs_sz = i3d.align_up(new_l2_phys + i3d.align_up(new_l2_sz, BLK_SZ), BLK_SZ)

        new_p0_sz = i3d.align_up(info.romfs_off + new_romfs_sz, MU)
        new_p1_off = 0x4000 + new_p0_sz
        new_p1_aligned_sz = i3d.align_up(parts[1].size, MU)
        new_total_sz = new_p1_off + new_p1_aligned_sz

        print(
            f"Building {out_cci.name} ({new_total_sz:,d} B): "
            f"merging {len(ov_map)}/{len(entries)} RomFS files, L3={new_l3_sz:,d} B...",
            flush=True,
        )

        out_cci.parent.mkdir(parents=True, exist_ok=True)
        with out_cci.open("w+b") as fo:
            # 1. Placeholders for NCSD (0x4000) and P0 NCCH (0x200)
            fo.write(ncsd_hdr)
            fo.write(p0_ncch)

            # 2. Copy ExHeader + Plain + Logo + ExeFS verbatim from P0 [0x200 .. romfs_off]
            stream_copy(fb, fo, p0_off + 0x200, info.romfs_off - 0x200)

            # Optional verified 2-byte .code BLZ patch (VA 0x0063B718: 0x1460 -> 0x2800)
            if patch_sub4_buf:
                exefs_abs = 0x4000 + info.exefs_off
                fo.seek(exefs_abs)
                eh = bytearray(fo.read(0x200))
                code_idx = next(
                    k
                    for k in range(10)
                    if eh[k * 16 : k * 16 + 8].rstrip(b"\x00") == b".code"
                )
                code_off, code_sz = struct.unpack_from("<II", eh, code_idx * 16 + 8)
                code_abs = exefs_abs + 0x200 + code_off
                fo.seek(code_abs)
                code_comp = bytearray(fo.read(code_sz))
                assert code_comp[SUB4_BLZ_OFF : SUB4_BLZ_OFF + 2] == SUB4_BLZ_ORIG, (
                    f"Unexpected bytes at .code+0x{SUB4_BLZ_OFF:X}: {code_comp[SUB4_BLZ_OFF:SUB4_BLZ_OFF+2].hex()}"
                )
                code_comp[SUB4_BLZ_OFF : SUB4_BLZ_OFF + 2] = SUB4_BLZ_NEW
                fo.seek(code_abs)
                fo.write(code_comp)
                eh[0x200 - (code_idx + 1) * 32 : 0x200 - code_idx * 32] = hashlib.sha256(code_comp).digest()
                fo.seek(exefs_abs)
                fo.write(eh)
                exefs_hsz = struct.unpack_from("<I", p0_ncch, 0x1A8)[0] * MU
                p0_ncch[0x1C0:0x1E0] = hashlib.sha256(eh[:exefs_hsz]).digest()
                fo.seek(0x4000 + info.romfs_off)
                print("  Applied verified 2-byte .code BLZ patch (VA 0x0063B718: 0x1460 -> 0x2800).", flush=True)

            # 3. Placeholder IVFC superblock area [0 .. new_l3_phys]
            ivfc_abs = fo.tell()
            assert ivfc_abs == 0x4000 + info.romfs_off
            fo.write(b"\x00" * new_l3_phys)

            # 4. Stream L3 metadata + all 917 file payloads while hashing 4 KB blocks -> L2
            hw = BlockHashWriter(fo, BLK_SZ)
            hw.write(meta_buf)
            data_written = 0
            for idx, (rel, orig_abs, new_sz, ov_p) in enumerate(plan, 1):
                pad = i3d.align_up(data_written, 16) - data_written
                if pad:
                    hw.write_zeros(pad)
                    data_written += pad
                if ov_p is not None:
                    with ov_p.open("rb") as f_ov:
                        while True:
                            chunk = f_ov.read(IO_CHUNK)
                            if not chunk:
                                break
                            hw.write(chunk)
                else:
                    stream_copy(fb, hw, parts[0].offset + info.romfs_off + orig_abs, new_sz)
                data_written += new_sz
                if idx % 250 == 0 or idx == len(plan):
                    print(f"  Streamed {idx}/{len(plan)} files ({hw.total_written:,d} B)...", flush=True)

            assert hw.total_written == new_l3_sz, f"L3 size mismatch: {hw.total_written} != {new_l3_sz}"
            hw.pad_to_block()
            l2_bytes = bytes(hw.hashes)
            assert len(l2_bytes) == new_l2_sz

            # 5. Compute L1 from L2 and Master from L1
            l2_padded, l1_bytes = hash_blocks(l2_bytes, BLK_SZ)
            assert len(l1_bytes) == new_l1_sz
            l1_padded, master_bytes = hash_blocks(l1_bytes, BLK_SZ)
            assert len(master_bytes) == new_master_sz

            # 6. Write L1 -> L2 + trailing padding to new_p0_sz
            assert fo.tell() == ivfc_abs + new_l1_phys
            fo.write(l1_padded)
            assert fo.tell() == ivfc_abs + new_l2_phys
            fo.write(l2_padded)
            p0_written = fo.tell() - 0x4000
            if p0_written < new_p0_sz:
                fo.write(b"\x00" * (new_p0_sz - p0_written))

            # 7. Write Partition 1 (Manual) verbatim
            assert fo.tell() == new_p1_off
            stream_copy(fb, fo, parts[1].offset, parts[1].size)
            p1_pad = new_p1_aligned_sz - parts[1].size
            if p1_pad:
                fo.write(b"\x00" * p1_pad)
            assert fo.tell() == new_total_sz

            # 8. Build final IVFC superblock & update NCCH + NCSD headers
            sb = bytearray(new_l3_phys)
            struct.pack_into("<4sII", sb, 0, b"IVFC", 0x10000, new_master_sz)
            l1_log = 0
            l2_log = len(l1_padded)
            l3_log = l2_log + len(l2_padded)
            struct.pack_into("<QQI", sb, 0x0C, l1_log, new_l1_sz, BLK_SHIFT)
            struct.pack_into("<QQI", sb, 0x24, l2_log, new_l2_sz, BLK_SHIFT)
            struct.pack_into("<QQI", sb, 0x3C, l3_log, new_l3_sz, BLK_SHIFT)
            struct.pack_into("<I", sb, 0x54, 0x5C)
            sb[0x60 : 0x60 + new_master_sz] = master_bytes

            fo.seek(ivfc_abs)
            fo.write(sb)

            # Update P0 NCCH header
            struct.pack_into("<I", p0_ncch, 0x104, new_p0_sz // MU)
            struct.pack_into("<I", p0_ncch, 0x1B4, new_romfs_sz // MU)
            struct.pack_into("<I", p0_ncch, 0x1B8, new_romfs_hsz // MU)
            p0_ncch[0x1E0:0x200] = hashlib.sha256(sb[:new_romfs_hsz]).digest()
            fo.seek(0x4000)
            fo.write(p0_ncch)

            # Update NCSD header + Partition 0 copy at 0x1200..0x1300
            struct.pack_into("<I", ncsd_hdr, 0x104, new_total_sz // MU)
            struct.pack_into("<II", ncsd_hdr, 0x120, 0x4000 // MU, new_p0_sz // MU)
            struct.pack_into("<II", ncsd_hdr, 0x128, new_p1_off // MU, new_p1_aligned_sz // MU)
            ncsd_hdr[0x1200:0x1300] = p0_ncch[0x100:0x200]
            fo.seek(0)
            fo.write(ncsd_hdr)

    print(f"Built {out_cci} in {time.time() - t0:.1f}s!", flush=True)


def main() -> int:
    ap = argparse.ArgumentParser(description="Build standalone Simplified Chinese decrypted .cci")
    ap.add_argument("--base-cci", type=Path, default=DEFAULT_BASE_CCI)
    ap.add_argument("--overlay", type=Path, default=DEFAULT_OVERLAY)
    ap.add_argument("--out-cci", type=Path, default=DEFAULT_OUT_CCI)
    ap.add_argument("--patch-sub4-buf", action="store_true", help="Apply verified 2-byte .code BLZ patch for 0x04 subtitle buffer (0x1460 -> 0x2800)")
    ap.add_argument("--verify-only", action="store_true")
    args = ap.parse_args()

    if not args.verify_only:
        build_cn_cci(args.base_cci, args.overlay, args.out_cci, patch_sub4_buf=args.patch_sub4_buf)
    verify_cn_cci(args.base_cci, args.overlay, args.out_cci, patch_sub4_buf=args.patch_sub4_buf)
    print("\n=== STANDALONE CHINESE .CCI BUILD & VERIFICATION PASSED ===")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
