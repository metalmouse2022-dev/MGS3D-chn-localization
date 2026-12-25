#!/usr/bin/env python3
"""Read-only, zero-copy 3DS container (.cia / .3ds / .cci / .cxi / .cfa) inspector.

Supports inspecting container headers, NCCH crypto status, ExHeader, ExeFS, and
RomFS directory trees, as well as stream-extracting individual files without
unpacking the full multi-GB RomFS to SSD.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import struct
import sys
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

DEFAULT_AZAHAR_KEYS = Path(
    os.environ.get("AZAHAR_AES_KEYS", "config/aes_keys.txt")
)

SIG_SIZES = {
    0x010000: (0x200, 0x3C),
    0x010001: (0x100, 0x3C),
    0x010002: (0x3C, 0x40),
    0x010003: (0x200, 0x3C),
    0x010004: (0x100, 0x3C),
    0x010005: (0x3C, 0x40),
}

CRYPTO_METHOD_SLOTS = {
    0x00: "slot0x2CKeyX (Initial / Pre-7.x)",
    0x01: "slot0x25KeyX (7.x)",
    0x0A: "slot0x18KeyX (New3DS 9.3)",
    0x0B: "slot0x1BKeyX (New3DS 9.6)",
}


def align_up(value: int, alignment: int) -> int:
    return (value + alignment - 1) & ~(alignment - 1)


def rol128(val: int, bits: int) -> int:
    mask = (1 << 128) - 1
    bits %= 128
    return ((val << bits) | (val >> (128 - bits))) & mask


def derive_normal_key(key_x_hex: str, key_y_bytes: bytes, generator_hex: str) -> bytes:
    key_x = int(key_x_hex, 16)
    key_y = int.from_bytes(key_y_bytes, "big")
    gen = int(generator_hex, 16)
    normal = rol128((rol128(key_x, 2) ^ key_y) + gen, 87)
    return normal.to_bytes(16, "big")


def load_aes_keys(keys_path: Path | None) -> tuple[dict[str, str], Path | None]:
    candidate: Path | None = None
    if keys_path is not None:
        candidate = keys_path
    elif DEFAULT_AZAHAR_KEYS.is_file():
        candidate = DEFAULT_AZAHAR_KEYS

    if candidate is None or not candidate.is_file():
        return {}, candidate

    keys: dict[str, str] = {}
    for raw_line in candidate.read_text(encoding="utf-8-sig", errors="ignore").splitlines():
        line = raw_line.split("#", 1)[0].split(";", 1)[0].strip()
        if not line or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k_norm = k.strip().lower()
        v_norm = v.strip().replace(" ", "")
        if len(v_norm) == 32:
            try:
                int(v_norm, 16)
            except ValueError:
                continue
            keys[k_norm] = v_norm
    return keys, candidate


@dataclass
class NCCHPartition:
    index: int
    offset: int
    size: int
    cia_content_id: int | None = None
    cia_content_encrypted: bool = False


@dataclass
class NCCHInfo:
    partition: NCCHPartition
    magic: bytes
    product_code: str
    title_id_hex: str
    partition_id_be: bytes
    key_y: bytes
    ncch_version: int
    media_unit: int
    flags: bytes
    no_crypto: bool
    fixed_key: bool
    seed_crypto: bool
    crypto_method: int
    exhdr_off: int
    exhdr_sz: int
    plain_off: int
    plain_sz: int
    logo_off: int
    logo_sz: int
    exefs_off: int
    exefs_sz: int
    romfs_off: int
    romfs_sz: int


def parse_container_partitions(f: BinaryIO, path: Path) -> tuple[str, dict[str, str | int], list[NCCHPartition]]:
    f.seek(0)
    head = f.read(0x200)
    if len(head) >= 0x104 and head[0x100:0x104] == b"NCCH":
        ncch_sz_mu = struct.unpack_from("<I", head, 0x104)[0]
        mu = 0x200 << head[0x18E]
        return (
            "NCCH",
            {"file_size": path.stat().st_size},
            [NCCHPartition(index=0, offset=0, size=ncch_sz_mu * mu)],
        )

    if len(head) >= 0x104 and head[0x100:0x104] == b"NCSD":
        ncsd_sz_mu = struct.unpack_from("<I", head, 0x104)[0]
        media_id = head[0x108:0x110][::-1].hex().upper()
        mu = 0x200 << head[0x18E]
        parts: list[NCCHPartition] = []
        for i in range(8):
            poff_mu, psz_mu = struct.unpack_from("<II", head, 0x120 + i * 8)
            if psz_mu > 0:
                parts.append(NCCHPartition(index=i, offset=poff_mu * mu, size=psz_mu * mu))
        return (
            "NCSD",
            {"file_size": path.stat().st_size, "media_id": media_id, "declared_size": ncsd_sz_mu * mu},
            parts,
        )

    hdr_size, typ, ver, cert_sz, tik_sz, tmd_sz, meta_sz, content_sz = struct.unpack_from("<IHHIIIIQ", head, 0)
    if hdr_size == 0x2020 and tmd_sz >= 0x200:
        off_cert = align_up(hdr_size, 64)
        off_tik = off_cert + align_up(cert_sz, 64)
        off_tmd = off_tik + align_up(tik_sz, 64)
        off_content = off_tmd + align_up(tmd_sz, 64)

        f.seek(off_tmd)
        tmd = f.read(tmd_sz)
        sig_type = struct.unpack_from(">I", tmd, 0)[0]
        ss, sp = SIG_SIZES.get(sig_type, (0x100, 0x3C))
        body = 4 + ss + sp
        title_id = tmd[body + 0x4C : body + 0x54].hex().upper()
        title_ver = struct.unpack_from(">H", tmd, body + 0x9C)[0]
        content_cnt = struct.unpack_from(">H", tmd, body + 0x9E)[0]
        cr_off = body + 0xC4 + 64 * 0x24

        parts = []
        cur_off = off_content
        for i in range(content_cnt):
            cid, cidx, ctype, csize = struct.unpack_from(">IHHQ", tmd, cr_off + i * 0x30)
            parts.append(
                NCCHPartition(
                    index=cidx,
                    offset=cur_off,
                    size=csize,
                    cia_content_id=cid,
                    cia_content_encrypted=bool(ctype & 1),
                )
            )
            cur_off += align_up(csize, 64)

        return (
            "CIA",
            {
                "file_size": path.stat().st_size,
                "title_id": title_id,
                "title_version": title_ver,
                "content_count": content_cnt,
            },
            parts,
        )

    raise ValueError(f"Unsupported or unrecognized 3DS container format: {path}")


def parse_ncch_header(f: BinaryIO, part: NCCHPartition) -> NCCHInfo:
    f.seek(part.offset)
    hdr = f.read(0x200)
    if len(hdr) < 0x200 or hdr[0x100:0x104] != b"NCCH":
        raise ValueError(f"Partition {part.index} at 0x{part.offset:X} is not a valid NCCH")

    key_y = hdr[0x00:0x10]
    partition_id_be = hdr[0x108:0x110][::-1]
    ncch_version = struct.unpack_from("<H", hdr, 0x112)[0]
    title_id_hex = hdr[0x118:0x120][::-1].hex().upper()
    product_code = hdr[0x150:0x160].rstrip(b"\x00").decode("ascii", "replace")
    exhdr_sz = struct.unpack_from("<I", hdr, 0x180)[0]
    flags = hdr[0x188:0x190]
    mu = 0x200 << flags[6]

    plain_off, plain_sz = struct.unpack_from("<II", hdr, 0x190)
    logo_off, logo_sz = struct.unpack_from("<II", hdr, 0x198)
    exefs_off, exefs_sz, _ = struct.unpack_from("<III", hdr, 0x1A0)
    romfs_off, romfs_sz, _ = struct.unpack_from("<III", hdr, 0x1B0)

    return NCCHInfo(
        partition=part,
        magic=hdr[0x100:0x104],
        product_code=product_code,
        title_id_hex=title_id_hex,
        partition_id_be=partition_id_be,
        key_y=key_y,
        ncch_version=ncch_version,
        media_unit=mu,
        flags=flags,
        no_crypto=bool(flags[7] & 0x04),
        fixed_key=bool(flags[7] & 0x01),
        seed_crypto=bool(flags[7] & 0x20),
        crypto_method=flags[3],
        exhdr_off=0x200 if exhdr_sz else 0,
        exhdr_sz=exhdr_sz * 2 if exhdr_sz == 0x400 else exhdr_sz,
        plain_off=plain_off * mu,
        plain_sz=plain_sz * mu,
        logo_off=logo_off * mu,
        logo_sz=logo_sz * mu,
        exefs_off=exefs_off * mu,
        exefs_sz=exefs_sz * mu,
        romfs_off=romfs_off * mu,
        romfs_sz=romfs_sz * mu,
    )


def resolve_section_keys(
    info: NCCHInfo, keys: dict[str, str]
) -> tuple[bytes | None, bytes | None, list[str]]:
    """Return (primary_key, secondary_key, missing_reasons)."""
    if info.no_crypto:
        return None, None, []

    reasons: list[str] = []
    if info.partition.cia_content_encrypted:
        reasons.append("CIA 外层 Content 处于 TitleKey 加密状态（需先解密 CIA 或使用已解密镜像）")
    if info.fixed_key:
        reasons.append("NCCH 启用了 FixedKey (flags[7]&1)，本工具未内置固定密钥")
    if info.seed_crypto:
        reasons.append("NCCH 启用了 SeedCrypto (flags[7]&0x20)，需要额外 SeedDB")
    if reasons:
        return None, None, reasons

    gen = keys.get("generator")
    slot2c = keys.get("slot0x2ckeyx")
    if not gen:
        reasons.append("缺少 aes_keys.txt 中的 generator")
    if not slot2c:
        reasons.append("缺少 aes_keys.txt 中的 slot0x2CKeyX")

    sec_slot_map = {
        0x00: "slot0x2ckeyx",
        0x01: "slot0x25keyx",
        0x0A: "slot0x18keyx",
        0x0B: "slot0x1bkeyx",
    }
    sec_slot_name = sec_slot_map.get(info.crypto_method)
    if sec_slot_name is None:
        reasons.append(f"未知的 NCCH CryptoMethod: 0x{info.crypto_method:02X}")
    elif sec_slot_name not in keys and sec_slot_name != "slot0x2ckeyx":
        reasons.append(f"缺少 aes_keys.txt 中的 {sec_slot_name}")

    if reasons:
        return None, None, reasons

    primary_key = derive_normal_key(slot2c, info.key_y, gen)
    secondary_key = (
        primary_key
        if sec_slot_name == "slot0x2ckeyx"
        else derive_normal_key(keys[sec_slot_name], info.key_y, gen)
    )
    return primary_key, secondary_key, []


def initial_section_counter(info: NCCHInfo, section_rel_base: int, section_type: int) -> int:
    part_hi = int.from_bytes(info.partition_id_be, "big") << 64
    if info.ncch_version == 1:
        return part_hi + section_rel_base
    return part_hi | (section_type << 56)


def read_section(
    f: BinaryIO,
    info: NCCHInfo,
    section_rel_base: int,
    section_type: int,
    offset_in_section: int,
    length: int,
    key: bytes | None,
) -> bytes:
    if length <= 0:
        return b""
    if info.no_crypto:
        f.seek(info.partition.offset + section_rel_base + offset_in_section)
        return f.read(length)
    if key is None:
        raise RuntimeError("Section is encrypted and no key was resolved")

    block_idx = offset_in_section // 16
    block_rem = offset_in_section % 16
    read_len = align_up(block_rem + length, 16)
    counter = initial_section_counter(info, section_rel_base, section_type) + block_idx
    iv = counter.to_bytes(16, "big")

    f.seek(info.partition.offset + section_rel_base + block_idx * 16)
    cipher_bytes = f.read(read_len)
    decryptor = Cipher(algorithms.AES(key), modes.CTR(iv)).decryptor()
    plain = decryptor.update(cipher_bytes) + decryptor.finalize()
    return plain[block_rem : block_rem + length]


def stream_section_to_file(
    f: BinaryIO,
    info: NCCHInfo,
    section_rel_base: int,
    section_type: int,
    offset_in_section: int,
    length: int,
    key: bytes | None,
    out_path: Path,
    chunk_size: int = 1024 * 1024,
) -> str:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    h = hashlib.sha256()
    remaining = length
    cur_off = offset_in_section

    with out_path.open("wb") as out_f:
        if info.no_crypto:
            f.seek(info.partition.offset + section_rel_base + cur_off)
            while remaining > 0:
                buf = f.read(min(chunk_size, remaining))
                if not buf:
                    raise EOFError("Unexpected EOF while reading plaintext section")
                out_f.write(buf)
                h.update(buf)
                remaining -= len(buf)
        else:
            if key is None:
                raise RuntimeError("Section is encrypted and no key was resolved")
            block_idx = cur_off // 16
            block_rem = cur_off % 16
            counter = initial_section_counter(info, section_rel_base, section_type) + block_idx
            iv = counter.to_bytes(16, "big")
            decryptor = Cipher(algorithms.AES(key), modes.CTR(iv)).decryptor()
            f.seek(info.partition.offset + section_rel_base + block_idx * 16)

            first = True
            while remaining > 0:
                need = align_up((block_rem if first else 0) + min(chunk_size, remaining), 16)
                enc_buf = f.read(need)
                if not enc_buf:
                    raise EOFError("Unexpected EOF while decrypting section")
                dec = decryptor.update(enc_buf)
                if first:
                    dec = dec[block_rem:]
                    first = False
                if len(dec) > remaining:
                    dec = dec[:remaining]
                out_f.write(dec)
                h.update(dec)
                remaining -= len(dec)
            tail = decryptor.finalize()
            if tail and remaining > 0:
                piece = tail[:remaining]
                out_f.write(piece)
                h.update(piece)
    return h.hexdigest()


def parse_exefs_entries(f: BinaryIO, info: NCCHInfo, primary_key: bytes | None) -> list[tuple[str, int, int]]:
    if info.exefs_sz == 0:
        return []
    hdr = read_section(f, info, info.exefs_off, 2, 0, 0x200, primary_key)
    entries: list[tuple[str, int, int]] = []
    for i in range(10):
        raw_name = hdr[i * 16 : i * 16 + 8]
        eoff, esz = struct.unpack_from("<II", hdr, i * 16 + 8)
        if any(raw_name):
            name = raw_name.split(b"\x00", 1)[0].decode("ascii", "replace")
            entries.append((name, 0x200 + eoff, esz))
    return entries


def find_romfs_l3_base(f: BinaryIO, info: NCCHInfo, key: bytes | None) -> int:
    ivfc = read_section(f, info, info.romfs_off, 3, 0, 0x60, key)
    if ivfc[:4] != b"IVFC":
        raise ValueError(f"RomFS IVFC magic mismatch: {ivfc[:8]!r}")
    master_hash_sz = struct.unpack_from("<I", ivfc, 0x08)[0]
    _, _, l3_blk = struct.unpack_from("<QQI", ivfc, 0x3C)
    blk_sz = 1 << l3_blk if 8 <= l3_blk <= 20 else 0x1000
    l3_base = align_up(0x5C + master_hash_sz, blk_sz)
    hdr = read_section(f, info, info.romfs_off, 3, l3_base, 0x28, key)
    if struct.unpack_from("<I", hdr, 0)[0] == 0x28:
        return l3_base
    if l3_base != 0x1000:
        hdr_alt = read_section(f, info, info.romfs_off, 3, 0x1000, 0x28, key)
        if struct.unpack_from("<I", hdr_alt, 0)[0] == 0x28:
            return 0x1000
    raise ValueError(f"Invalid RomFS Level 3 header at 0x{l3_base:X}: {hdr[:8]!r}")


def parse_romfs_tree(
    f: BinaryIO, info: NCCHInfo, secondary_key: bytes | None
) -> tuple[list[str], list[tuple[str, int, int]]]:
    if info.romfs_sz == 0:
        return [], []
    l3_base = find_romfs_l3_base(f, info, secondary_key)
    rh = read_section(f, info, info.romfs_off, 3, l3_base, 0x28, secondary_key)
    (
        _hdr_sz,
        _dhash_off,
        _dhash_sz,
        dmeta_off,
        dmeta_sz,
        _fhash_off,
        _fhash_sz,
        fmeta_off,
        fmeta_sz,
        data_off,
    ) = struct.unpack("<10I", rh)

    dmeta = read_section(f, info, info.romfs_off, 3, l3_base + dmeta_off, dmeta_sz, secondary_key)
    fmeta = read_section(f, info, info.romfs_off, 3, l3_base + fmeta_off, fmeta_sz, secondary_key)

    dirs: list[str] = []
    files: list[tuple[str, int, int]] = []
    data_base = l3_base + data_off

    stack: list[tuple[int, str]] = [(0, "")]
    while stack:
        doff, prefix = stack.pop()
        _parent, _sib, child_dir, child_file, _hnext, nlen = struct.unpack_from("<6I", dmeta, doff)
        name = dmeta[doff + 24 : doff + 24 + nlen].decode("utf-16-le", "replace") if nlen else ""
        cur = f"{prefix}/{name}" if name else prefix
        if cur:
            dirs.append(cur)

        fo = child_file
        while fo != 0xFFFFFFFF:
            _fp, fsib, foff, fsz, _fh, fnlen = struct.unpack_from("<IIQQII", fmeta, fo)
            fname = fmeta[fo + 32 : fo + 32 + fnlen].decode("utf-16-le", "replace")
            rel = f"{cur}/{fname}" if cur else f"/{fname}"
            files.append((rel, data_base + foff, fsz))
            fo = fsib

        children: list[int] = []
        co = child_dir
        while co != 0xFFFFFFFF:
            children.append(co)
            _, co, _, _, _, _ = struct.unpack_from("<6I", dmeta, co)
        for co in reversed(children):
            stack.append((co, cur))

    files.sort(key=lambda item: item[0])
    dirs.sort()
    return dirs, files


def cmd_info(args: argparse.Namespace) -> int:
    target = Path(args.path)
    keys, key_src = load_aes_keys(Path(args.keys) if args.keys else None)
    with target.open("rb") as f:
        ctype, meta, parts = parse_container_partitions(f, target)
        print(f"Container: {ctype} | Path: {target}")
        for k, v in meta.items():
            print(f"  {k}: {v}")
        if key_src is not None:
            status = f"loaded {len(keys)} key(s)" if key_src.is_file() else "file not found"
            print(f"  KeysPath: {key_src} ({status})")

        for part in parts:
            info = parse_ncch_header(f, part)
            cm_desc = CRYPTO_METHOD_SLOTS.get(info.crypto_method, f"0x{info.crypto_method:02X}")
            print(
                f"\nPartition[{part.index}] offset=0x{part.offset:X} size={part.size} "
                f"Prod={info.product_code!r} TitleID={info.title_id_hex} NCCHv={info.ncch_version}"
            )
            print(
                f"  Flags={info.flags.hex()} NoCrypto={info.no_crypto} FixedKey={info.fixed_key} "
                f"SeedCrypto={info.seed_crypto} CryptoMethod={cm_desc}"
            )
            print(
                f"  ExHdr=(0x{info.exhdr_off:X},0x{info.exhdr_sz:X}) "
                f"ExeFS=(0x{info.exefs_off:X},0x{info.exefs_sz:X}) "
                f"RomFS=(0x{info.romfs_off:X},0x{info.romfs_sz:X})"
            )

            primary_key, secondary_key, missing = resolve_section_keys(info, keys)
            if missing:
                print("  Readable: NO (需密钥或已解密底本)")
                for reason in missing:
                    print(f"    - {reason}")
                print(
                    f"  Hint: 在 {DEFAULT_AZAHAR_KEYS} 填入 generator 与对应 KeyX，"
                    "或改用已解密的 .cci/.3ds/.cia 即可只读解析。"
                )
                continue

            print("  Readable: YES")
            if info.exhdr_sz:
                exhdr = read_section(f, info, info.exhdr_off, 1, 0, min(0x20, info.exhdr_sz), primary_key)
                app_name = exhdr[:8].rstrip(b"\x00").decode("ascii", "replace")
                print(f"  ExHeader AppName: {app_name!r}")
            if info.exefs_sz:
                exefs_entries = parse_exefs_entries(f, info, primary_key)
                print(f"  ExeFS entries ({len(exefs_entries)}):")
                for name, off, sz in exefs_entries:
                    print(f"    - {name:10s} off=0x{off:X} size={sz}")
            if info.romfs_sz and part.index == 0:
                dirs, files = parse_romfs_tree(f, info, secondary_key)
                total_bytes = sum(sz for _, _, sz in files)
                print(f"  RomFS: {len(dirs)} dirs, {len(files)} files, total payload {total_bytes} bytes")
    return 0


def cmd_tree(args: argparse.Namespace) -> int:
    target = Path(args.path)
    keys, _ = load_aes_keys(Path(args.keys) if args.keys else None)
    with target.open("rb") as f:
        _, _, parts = parse_container_partitions(f, target)
        part = next((p for p in parts if p.index == args.partition), None)
        if part is None:
            raise ValueError(f"Partition {args.partition} not found")
        info = parse_ncch_header(f, part)
        primary_key, secondary_key, missing = resolve_section_keys(info, keys)
        if missing:
            print("Cannot read encrypted partition:", "; ".join(missing), file=sys.stderr)
            return 2

        exefs_entries = parse_exefs_entries(f, info, primary_key)
        dirs, files = parse_romfs_tree(f, info, secondary_key)

        ext_counts: Counter[str] = Counter()
        ext_sizes: Counter[str] = Counter()
        for fpath, _, fsz in files:
            ext = Path(fpath).suffix.lower() or "<noext>"
            ext_counts[ext] += 1
            ext_sizes[ext] += fsz

        print(f"Partition[{part.index}] {info.product_code} ({info.title_id_hex})")
        print(f"ExeFS: {len(exefs_entries)} entries | RomFS: {len(dirs)} dirs, {len(files)} files")
        print("\nTop Extensions:")
        for ext, cnt in ext_counts.most_common(25):
            print(f"  {ext:12s} count={cnt:6d} bytes={ext_sizes[ext]:12d}")

        print(f"\nSample RomFS Files (first {args.limit}):")
        for fpath, _, fsz in files[: args.limit]:
            print(f"  {fpath} ({fsz} bytes)")

        if args.out:
            out_path = Path(args.out)
            out_path.parent.mkdir(parents=True, exist_ok=True)
            manifest = {
                "source": str(target),
                "partition": part.index,
                "product_code": info.product_code,
                "title_id": info.title_id_hex,
                "exefs": [{"name": n, "offset": o, "size": s} for n, o, s in exefs_entries],
                "dirs": dirs,
                "files": [{"path": p, "romfs_offset": o, "size": s} for p, o, s in files],
            }
            out_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
            print(f"\nManifest written: {out_path}")
    return 0


def cmd_extract(args: argparse.Namespace) -> int:
    target = Path(args.path)
    keys, _ = load_aes_keys(Path(args.keys) if args.keys else None)
    with target.open("rb") as f:
        _, _, parts = parse_container_partitions(f, target)
        part = next((p for p in parts if p.index == args.partition), None)
        if part is None:
            raise ValueError(f"Partition {args.partition} not found")
        info = parse_ncch_header(f, part)
        primary_key, secondary_key, missing = resolve_section_keys(info, keys)
        if missing:
            print("Cannot extract from encrypted partition:", "; ".join(missing), file=sys.stderr)
            return 2

        out_path = Path(args.out)
        if args.kind == "exefs":
            entries = parse_exefs_entries(f, info, primary_key)
            match = next((e for e in entries if e[0] == args.member), None)
            if match is None:
                raise FileNotFoundError(f"ExeFS member not found: {args.member}")
            name, off, sz = match
            use_key = primary_key
            if info.crypto_method != 0 and name == ".code":
                use_key = secondary_key
            sha = stream_section_to_file(f, info, info.exefs_off, 2, off, sz, use_key, out_path)
            print(f"Extracted ExeFS:{name} -> {out_path} ({sz} bytes, sha256={sha})")
            return 0

        _, files = parse_romfs_tree(f, info, secondary_key)
        want = args.member if args.member.startswith("/") else f"/{args.member}"
        match = next((item for item in files if item[0] == want), None)
        if match is None:
            raise FileNotFoundError(f"RomFS member not found: {want}")
        fpath, off, sz = match
        sha = stream_section_to_file(f, info, info.romfs_off, 3, off, sz, secondary_key, out_path)
        print(f"Extracted RomFS:{fpath} -> {out_path} ({sz} bytes, sha256={sha})")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Read-only 3DS container inspector")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_info = sub.add_parser("info", help="Inspect container & NCCH encryption status")
    p_info.add_argument("path", help="Path to .cia / .3ds / .cci / .cxi / .cfa")
    p_info.add_argument("--keys", help="Optional path to aes_keys.txt")
    p_info.set_defaults(func=cmd_info)

    p_tree = sub.add_parser("tree", help="List RomFS/ExeFS contents and optional JSON manifest")
    p_tree.add_argument("path", help="Path to 3DS image")
    p_tree.add_argument("--keys", help="Optional path to aes_keys.txt")
    p_tree.add_argument("--partition", type=int, default=0, help="NCCH partition index (default 0)")
    p_tree.add_argument("--limit", type=int, default=100, help="Max sample file paths to print")
    p_tree.add_argument("--out", help="Write full JSON manifest to this path")
    p_tree.set_defaults(func=cmd_tree)

    p_ext = sub.add_parser("extract", help="Stream-extract a single file from ExeFS or RomFS")
    p_ext.add_argument("path", help="Path to 3DS image")
    p_ext.add_argument("--kind", choices=["exefs", "romfs"], required=True)
    p_ext.add_argument("--member", required=True, help="ExeFS entry name or RomFS path")
    p_ext.add_argument("--out", required=True, help="Destination file path")
    p_ext.add_argument("--partition", type=int, default=0, help="NCCH partition index (default 0)")
    p_ext.add_argument("--keys", help="Optional path to aes_keys.txt")
    p_ext.set_defaults(func=cmd_extract)
    return parser


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
