#!/usr/bin/env python3
"""Zero-temp-file streaming converter from Nintendo 3DS .cia to decrypted .cci (NCSD).

Reads the source .cia strictly read-only, decrypts NCCH sections using Azahar's
aes_keys.txt via inspect_3ds helpers (without ever printing key bytes), and writes
a clean NoCrypto=True .cci cartridge image ready to open directly in Azahar.
"""

from __future__ import annotations

import argparse
import hashlib
import struct
import sys
from pathlib import Path
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

sys.path.insert(0, str(Path(__file__).resolve().parent))
import inspect_3ds as i3d  # noqa: E402

CHUNK_SIZE = 4 * 1024 * 1024  # 4 MB, multiple of 16


def _copy_plain_range(src, dst, abs_off: int, length: int) -> None:
    src.seek(abs_off)
    rem = length
    while rem > 0:
        buf = src.read(min(CHUNK_SIZE, rem))
        if not buf:
            raise EOFError(f"Unexpected EOF reading plain range at 0x{abs_off:X}")
        dst.write(buf)
        rem -= len(buf)


def _decrypt_section_stream(
    src,
    dst,
    info: i3d.NCCHInfo,
    sec_rel_base: int,
    sec_type: int,
    sec_size: int,
    key: bytes | None,
) -> None:
    if sec_size <= 0:
        return
    if info.no_crypto:
        _copy_plain_range(src, dst, info.partition.offset + sec_rel_base, sec_size)
        return
    if key is None:
        raise RuntimeError(f"Partition {info.partition.index} section type {sec_type} is encrypted without key")

    iv = i3d.initial_section_counter(info, sec_rel_base, sec_type).to_bytes(16, "big")
    decryptor = Cipher(algorithms.AES(key), modes.CTR(iv)).decryptor()
    src.seek(info.partition.offset + sec_rel_base)

    rem = sec_size
    while rem > 0:
        want = min(CHUNK_SIZE, rem)
        aligned = i3d.align_up(want, 16)
        buf = src.read(aligned)
        if not buf:
            raise EOFError(f"Unexpected EOF decrypting section type {sec_type} at +0x{sec_rel_base:X}")
        dec = decryptor.update(buf)
        dst.write(dec[:want])
        rem -= want
    tail = decryptor.finalize()
    if tail:
        # Finalize only produces leftovers if non-block-aligned; unused for CTR
        pass


def convert_cia_to_cci(cia_path: Path, cci_path: Path, keys_path: Path | None = None) -> None:
    keys, key_src = i3d.load_aes_keys(keys_path)
    print(f"Loaded {len(keys)} AES keys from: {key_src}")

    with cia_path.open("rb") as src:
        kind, _meta, parts = i3d.parse_container_partitions(src, cia_path)
        if kind != "CIA":
            raise ValueError(f"Expected CIA container, got {kind}")
        if not parts:
            raise ValueError("CIA contains zero NCCH partitions")

        infos: list[i3d.NCCHInfo] = []
        part_keys: list[tuple[bytes | None, bytes | None]] = []
        patched_headers: list[bytearray] = []

        for p in parts:
            info = i3d.parse_ncch_header(src, p)
            pri, sec, reasons = i3d.resolve_section_keys(info, keys)
            if reasons:
                raise RuntimeError(f"Cannot decrypt Partition[{p.index}]: {'; '.join(reasons)}")
            if not info.no_crypto and pri != sec:
                raise RuntimeError(
                    f"Partition[{p.index}] has primary_key != secondary_key (CryptoMethod=0x{info.crypto_method:02X}); re-plan needed"
                )
            src.seek(p.offset)
            hdr = bytearray(src.read(0x200))
            if len(hdr) != 0x200 or hdr[0x100:0x104] != b"NCCH":
                raise ValueError(f"Invalid NCCH header at Partition[{p.index}]")
            # Mark decrypted (NoCrypto = True -> flags[7] |= 0x04, clear FixedKey/SeedCrypto, flags[3]=0)
            hdr[0x18B] = 0x00
            hdr[0x18F] = (hdr[0x18F] & ~0x21) | 0x04
            infos.append(info)
            part_keys.append((pri, sec))
            patched_headers.append(hdr)

        mu = 0x200
        ncsd_hdr = bytearray(0x4000)
        ncsd_hdr[0x100:0x104] = b"NCSD"

        # Lay out partitions starting at 0x4000 (media unit 0x20), each aligned to 0x200
        cur_off = 0x4000
        part_offsets: list[int] = []
        part_aligned_sizes: list[int] = []
        for idx, info in enumerate(infos):
            psz_aligned = i3d.align_up(info.partition.size, mu)
            part_offsets.append(cur_off)
            part_aligned_sizes.append(psz_aligned)
            if idx < 8:
                struct.pack_into("<II", ncsd_hdr, 0x120 + idx * 8, cur_off // mu, psz_aligned // mu)
                # Partition ID in little-endian u64 inside NCSD table
                ncsd_hdr[0x190 + idx * 8 : 0x198 + idx * 8] = info.partition_id_be[::-1]
            cur_off += psz_aligned

        total_size = cur_off
        struct.pack_into("<I", ncsd_hdr, 0x104, total_size // mu)
        ncsd_hdr[0x108:0x110] = infos[0].partition_id_be[::-1]
        # Partition flags: [0,0,0,0, 1, 1, 0, 0] -> media_unit=0x200
        ncsd_hdr[0x188:0x190] = bytes((0, 0, 0, 0, 1, 1, 0, 0))
        # Card Info Header + Partition 0 NCCH header copy
        struct.pack_into("<I", ncsd_hdr, 0x200, 0xFFFFFFFF)
        ncsd_hdr[0x1200:0x1300] = patched_headers[0][0x100:0x200]

        cci_path.parent.mkdir(parents=True, exist_ok=True)
        with cci_path.open("wb") as dst:
            dst.write(ncsd_hdr)
            for idx, (info, (pri, sec), hdr) in enumerate(zip(infos, part_keys, patched_headers)):
                print(
                    f"Writing Partition[{idx}] ({info.product_code}, {info.partition.size} B, "
                    f"out_off=0x{part_offsets[idx]:X})...",
                    flush=True,
                )
                assert dst.tell() == part_offsets[idx]
                dst.write(hdr)

                # Build sorted encrypted section spans inside [0x200 .. part.size]
                spans: list[tuple[int, int, int, bytes | None]] = []
                if info.exhdr_sz > 0:
                    # ExHeader in NCCH spans 0x800 bytes at +0x200 (0x400 base + 0x400 access desc)
                    spans.append((0x200, 0x800, 1, pri))
                if info.exefs_sz > 0:
                    spans.append((info.exefs_off, info.exefs_sz, 2, pri))
                if info.romfs_sz > 0:
                    spans.append((info.romfs_off, info.romfs_sz, 3, sec))
                spans.sort(key=lambda s: s[0])

                pos = 0x200
                for s_off, s_sz, s_type, s_key in spans:
                    if s_off > pos:
                        _copy_plain_range(src, dst, info.partition.offset + pos, s_off - pos)
                    elif s_off < pos:
                        raise ValueError(f"Overlapping section at +0x{s_off:X} < 0x{pos:X}")
                    _decrypt_section_stream(src, dst, info, s_off, s_type, s_sz, s_key)
                    pos = s_off + s_sz

                if pos < info.partition.size:
                    _copy_plain_range(src, dst, info.partition.offset + pos, info.partition.size - pos)

                rem_pad = part_aligned_sizes[idx] - info.partition.size
                if rem_pad > 0:
                    dst.write(b"\x00" * rem_pad)

    print(f"Done! Wrote decrypted CCI -> {cci_path} ({cci_path.stat().st_size} B)")


def main() -> int:
    ap = argparse.ArgumentParser(description="Convert .cia to decrypted .cci (NCSD)")
    ap.add_argument("cia", type=Path)
    ap.add_argument("cci", type=Path)
    ap.add_argument("--keys", type=Path, default=None)
    args = ap.parse_args()
    convert_cia_to_cci(args.cia, args.cci, args.keys)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
