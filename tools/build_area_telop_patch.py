#!/usr/bin/env python3
"""
Localize all 61 area-transition telop textures (0x69xxxxxx, 512x128 ETC1A4 with 5 mipmaps)
inside stage/*/cache.hpk for Metal Gear Solid: Snake Eater 3D (JP -> CHS).

Design:
- Preserves the 128-byte texture header verbatim.
- Preserves mip 0 rows y=0..47 (Russian Cyrillic title + 1px divider line + shadow)
  bit-for-bit verbatim from the original ETC1A4 bytes (zero quality loss!).
- Replaces ONLY mip 0 rows y=48..71 (Japanese bottom line) with centered Simplified Chinese
  using HarmonyOS_Sans_SC_Medium.ttf matching the original olive-gray (#B6B6A5) + 1px black outline.
- Rebuilds mip levels 1..4 cleanly from the updated 512x128 RGBA image.
- Enforces strict size safety: every rebuilt cache.hpk MUST be <= original cache.hpk size.
"""

from __future__ import annotations

import argparse
import json
import os
import pathlib
import struct
import zlib
from typing import Dict, List, Tuple

import numpy as np
from PIL import Image, ImageDraw, ImageFont

DEFAULT_CCI = pathlib.Path("build/Metal Gear Solid 3D - Snake Eater (CHS)_v3.cci")
DEFAULT_FONT = pathlib.Path(os.environ.get("MGS3D_FONT_DIR", "assets/fonts")) / "HarmonyOS_Sans_SC_Medium.ttf"
DEFAULT_OUT_DIR = pathlib.Path("work/full_loc/telop_stage_out")
DEFAULT_QA_DIR = pathlib.Path("work/qa/telop_probe")

# All 61 unique 0x69xxxxxx area-transition telop hashes across all 156 stage/*/cache.hpk files.
# Chinese names are 100% aligned with work/full_loc/full_game_translations.json (map/save UI).
AREA_TELOP_CN: Dict[int, str] = {
    0x69346BE9: "德雷穆奇\u3000南部",
    0x69346C69: "德雷穆奇\u3000东部",
    0x69346CE9: "德雷穆奇\u3000沼泽",
    0x69346D69: "德雷穆奇\u3000北部",
    0x69346DE9: "多利诺沃德诺",
    0x69346E69: "拉斯维特",
    0x69346EE9: "多利诺沃德诺\u3000河岸",
    0x69347C69: "乔尔尼·普鲁德",
    0x69348BE9: "博尔沙亚·帕斯特\u3000南部",
    0x69348C69: "博尔沙亚·帕斯特\u3000中继基地",
    0x69348CE9: "博尔沙亚·帕斯特\u3000裂缝",
    0x69349BE9: "乔尔纳亚·皮谢拉\u3000支洞",
    0x69349C69: "乔尔纳亚·皮谢拉\u3000主洞",
    0x69349CE9: "乔尔纳亚·皮谢拉\u3000洞口",
    0x6934ABE9: "波尼佐维耶\u3000南部",
    0x6934AC69: "波尼佐维耶\u3000西部",
    0x6934ACE9: "波尼佐维耶\u3000仓库外",
    0x6934AD69: "波尼佐维耶\u3000仓库",
    0x6934ADE9: "斯维亚托戈尔尼\u3000南部",
    0x6934BBE9: "格拉尼尼·戈尔基\u3000南部",
    0x6934BC69: "格拉尼尼·戈尔基\u3000研究设施外",
    0x6934BC6D: "格拉尼尼·戈尔基\u3000研究设施中庭",
    0x6934BDE9: "格拉尼尼·戈尔基\u3000研究设施B1东侧",
    0x6934BE69: "格拉尼尼·戈尔基\u3000研究设施B1西侧",
    0x6934CBE9: "斯维亚托戈尔尼\u3000西部",
    0x6934CC69: "斯维亚托戈尔尼\u3000东部",
    0x6934CCE9: "索克洛维耶诺\u3000南部",
    0x6934CD69: "索克洛维耶诺\u3000西部",
    0x6934CDE9: "索克洛维耶诺\u3000北部",
    0x6934CE69: "克拉斯诺戈里耶\u3000坑道",
    0x6934DBE9: "克拉斯诺戈里耶\u3000山麓",
    0x6934DC69: "克拉斯诺戈里耶\u3000山腰",
    0x6934DCE9: "克拉斯诺戈里耶\u3000山顶",
    0x6934DD69: "克拉斯诺戈里耶\u3000山顶 废墟",
    0x6934DDE9: "克拉斯诺戈里耶\u3000山顶 废墟暗道",
    0x6934EBE9: "格罗兹尼·格勒\u3000地下壕",
    0x6934FBE9: "格罗兹尼·格勒\u3000南西部",
    0x6934FC69: "格罗兹尼·格勒\u3000北西部",
    0x6934FCE9: "格罗兹尼·格勒\u3000北东部",
    0x6934FD69: "格罗兹尼·格勒\u3000南东部",
    0x69366BE9: "格罗兹尼·格勒\u3000兵器厂\u3000东翼",
    0x69367BE9: "格罗兹尼·格勒\u3000兵器厂\u3000西翼天桥",
    0x69367C69: "格罗兹尼·格勒\u3000拘留所",
    0x69367CE9: "格罗兹尼·格勒\u3000下水道",
    0x69368BE9: "格罗兹尼·格勒\u3000兵器厂\u3000主楼",
    0x69368C69: "格罗兹尼·格勒\u3000兵器厂\u3000主楼B1",
    0x6936BBE9: "蒂霍戈尔努伊",
    0x6936BC69: "蒂霍戈尔努伊\u3000地下水道",
    0x6936CBE9: "格罗兹尼·格勒",
    0x6936CC69: "格罗兹尼·格勒\u3000跑道南侧",
    0x6936CCE9: "格罗兹尼·格勒\u3000跑道",
    0x6936DBE9: "格罗兹尼·格勒\u3000铁桥",
    0x6936EBE9: "格罗兹尼·格勒\u3000铁桥北部",
    0x6936EC69: "拉佐列沃\u3000南部",
    0x6936ECE9: "拉佐列沃\u3000北部",
    0x6936FBE9: "扎奥焦里耶\u3000西部",
    0x6936FC69: "扎奥焦里耶\u3000东部",
    0x69386BE9: "罗科沃伊·别列格",
    0x69387BE9: "WIG机舱内",
    0x694A6F52: "格拉尼尼·戈尔基\u3000研究设施1F",
    0x694A6F56: "格拉尼尼·戈尔基\u3000研究设施2F",
}

ETC1_MOD = np.array(
    [
        [2, 8, -2, -8],
        [5, 17, -5, -17],
        [9, 29, -9, -29],
        [13, 42, -13, -42],
        [18, 60, -18, -60],
        [24, 80, -24, -80],
        [33, 106, -33, -106],
        [47, 183, -47, -183],
    ],
    dtype=np.int32,
)

EMPTY_ETC1A4_BLOCK = bytes.fromhex("00000000000000000000ffff00000000")


def decode_etc1a4(data: bytes, w: int, h: int) -> Image.Image:
    out = np.zeros((h, w, 4), dtype=np.uint8)
    pos = 0
    for ty in range(0, h, 8):
        for tx in range(0, w, 8):
            for by, bx in ((0, 0), (0, 4), (4, 0), (4, 4)):
                alpha, color = struct.unpack_from("<QQ", data, pos)
                pos += 16
                if alpha == 0:
                    continue
                diff = (color >> 33) & 1
                flip = (color >> 32) & 1
                t1 = (color >> 37) & 7
                t2 = (color >> 34) & 7
                if diff:
                    r1 = (color >> 59) & 0x1F
                    g1 = (color >> 51) & 0x1F
                    b1 = (color >> 43) & 0x1F
                    dr = (color >> 56) & 7
                    dg = (color >> 48) & 7
                    db = (color >> 40) & 7
                    if dr >= 4:
                        dr -= 8
                    if dg >= 4:
                        dg -= 8
                    if db >= 4:
                        db -= 8
                    r2, g2, b2 = r1 + dr, g1 + dg, b1 + db
                    r1 = (r1 << 3) | (r1 >> 2)
                    g1 = (g1 << 3) | (g1 >> 2)
                    b1 = (b1 << 3) | (b1 >> 2)
                    r2 = (r2 << 3) | (r2 >> 2)
                    g2 = (g2 << 3) | (g2 >> 2)
                    b2 = (b2 << 3) | (b2 >> 2)
                else:
                    r1 = ((color >> 60) & 0xF) * 17
                    g1 = ((color >> 52) & 0xF) * 17
                    b1 = ((color >> 44) & 0xF) * 17
                    r2 = ((color >> 56) & 0xF) * 17
                    g2 = ((color >> 48) & 0xF) * 17
                    b2 = ((color >> 40) & 0xF) * 17
                for x in range(4):
                    for y in range(4):
                        idx = x * 4 + y
                        a = ((alpha >> (idx * 4)) & 0xF) * 17
                        if a == 0:
                            continue
                        sel = (((color >> (16 + idx)) & 1) << 1) | ((color >> idx) & 1)
                        sub = (y >= 2) if flip else (x >= 2)
                        br, bg, bb = (r2, g2, b2) if sub else (r1, g1, b1)
                        mod = int(ETC1_MOD[t2 if sub else t1, sel])
                        out[ty + by + y, tx + bx + x] = (
                            max(0, min(255, br + mod)),
                            max(0, min(255, bg + mod)),
                            max(0, min(255, bb + mod)),
                            a,
                        )
    return Image.fromarray(out, "RGBA")


# Shared olive-gray ETC1 color header (diff=1, flip=0, dr=dg=db=0, base5=(10,10,8) -> RGB(82,82,66),
# modifier table 6 [-106, -33, +33, +106] -> exact 4-level ramp:
#   sel=3 (black outline): (0, 0, 0)
#   sel=2 (dark edge):     (49, 49, 33)
#   sel=0 (mid AA):        (115, 115, 99)
#   sel=1 (olive fill):    (188, 188, 172)  <-- matches original #B6B6A5 (182, 182, 165)!
# Sharing one constant 32-bit ETC1 color header across all text blocks keeps 4-level shading +
# full 4-bit per-pixel alpha while making zlib compress dramatically smaller than the original!
SHARED_OLIVE_HDR = (
    (10 << 59) | (10 << 51) | (8 << 43) | (6 << 37) | (6 << 34) | (1 << 33)
)
SHARED_OLIVE_PALETTE = np.array(
    [
        [115, 115, 99],   # sel 0 (+33)
        [188, 188, 172],  # sel 1 (+106)
        [49, 49, 33],     # sel 2 (-33)
        [0, 0, 0],        # sel 3 (-106)
    ],
    dtype=np.int32,
)


def encode_etc1a4_block(block_rgba: np.ndarray, alpha_cutoff: int = 0) -> bytes:
    """Encode a 4x4 RGBA block into 16-byte 3DS PICA200 ETC1A4 using the shared olive-gray ramp."""
    alpha_ch = block_rgba[:, :, 3].astype(np.int32)
    if alpha_cutoff > 0:
        alpha_ch = np.where(alpha_ch < alpha_cutoff, 0, alpha_ch)
    a4 = np.clip((alpha_ch * 15 + 127) // 255, 0, 15)
    if np.all(a4 == 0):
        return EMPTY_ETC1A4_BLOCK

    alpha_word = 0
    rgb = block_rgba[:, :, :3].astype(np.int32)
    # Pick closest color in SHARED_OLIVE_PALETTE for every pixel (transparent pixels -> sel 3 = black)
    diff = rgb[:, :, None, :] - SHARED_OLIVE_PALETTE[None, None, :, :]
    sels = np.argmin(np.sum(diff * diff, axis=3), axis=2)  # (4, 4)

    cw = SHARED_OLIVE_HDR
    for x in range(4):
        for y in range(4):
            idx = x * 4 + y
            av = int(a4[y, x])
            alpha_word |= av << (idx * 4)
            s = int(sels[y, x]) if av > 0 else 3
            cw |= (s & 1) << idx
            cw |= ((s >> 1) & 1) << (16 + idx)

    return struct.pack("<QQ", alpha_word, cw)


def encode_etc1a4_region(
    rgba: np.ndarray, y_start: int = 0, y_end: int | None = None, alpha_cutoff: int = 0
) -> bytes:
    """Encode rows [y_start, y_end) (multiples of 8) into 3DS ETC1A4."""
    h, w, _ = rgba.shape
    if y_end is None:
        y_end = h
    assert y_start % 8 == 0 and y_end % 8 == 0 and w % 8 == 0
    chunks: List[bytes] = []
    for ty in range(y_start, y_end, 8):
        for tx in range(0, w, 8):
            for by, bx in ((0, 0), (0, 4), (4, 0), (4, 4)):
                blk = rgba[ty + by : ty + by + 4, tx + bx : tx + bx + 4]
                chunks.append(encode_etc1a4_block(blk, alpha_cutoff=alpha_cutoff))
    return b"".join(chunks)


def render_cn_bottom(text: str, font_path: pathlib.Path) -> Image.Image:
    """Render centered Simplified Chinese bottom line on 512x24 canvas (maps to y=48..71)."""
    canvas = Image.new("RGBA", (512, 24), (0, 0, 0, 0))
    draw = ImageDraw.Draw(canvas)
    max_w = 414
    size = 16
    font = ImageFont.truetype(str(font_path), size)
    bbox = draw.textbbox((0, 0), text, font=font, stroke_width=1)
    while (bbox[2] - bbox[0]) > max_w and size > 13:
        size -= 1
        font = ImageFont.truetype(str(font_path), size)
        bbox = draw.textbbox((0, 0), text, font=font, stroke_width=1)

    tw = bbox[2] - bbox[0]
    th = bbox[3] - bbox[1]
    # Active sprite width is 432 -> horizontal center is 216
    x = round(216 - tw / 2 - bbox[0])
    # Original Japanese glyphs span y=51..67 (relative to y=48 => 3..19, center ~11)
    y = round(11 - th / 2 - bbox[1])
    draw.text(
        (x, y),
        text,
        font=font,
        fill=(182, 182, 165, 255),
        stroke_width=1,
        stroke_fill=(0, 0, 0, 220),
    )
    return canvas


def build_localized_telop(orig_dec: bytes, cn_text: str, font_path: pathlib.Path) -> bytes:
    assert len(orig_dec) == 87424
    header = orig_dec[:0x80]
    orig_mip0 = orig_dec[0x80 : 0x80 + 65536]

    # 1. Mip 0: keep y=0..47 (6 tile rows = 24,576 B) bit-exact!
    #    Re-encode ONLY y=48..71 (3 tile rows = 12,288 B), keep y=72..127 (28,672 B) bit-exact!
    cn_strip = render_cn_bottom(cn_text, font_path)
    cn_arr = np.array(cn_strip, dtype=np.uint8)
    new_band = encode_etc1a4_region(cn_arr, 0, 24)
    assert len(new_band) == 3 * (512 // 8) * 64  # 12,288 B
    new_mip0 = orig_mip0[: 6 * 64 * 64] + new_band + orig_mip0[9 * 64 * 64 :]
    assert len(new_mip0) == 65536

    # 2. Mip 1..4 (256x64, 128x32, 64x16, 32x8): rebuild from full composite 512x128 RGBA
    full_img = decode_etc1a4(orig_mip0, 512, 128)
    # Clear rows y=48..71 and paste crisp Chinese strip
    full_arr = np.array(full_img, dtype=np.uint8)
    full_arr[48:72, :, :] = cn_arr
    comp_img = Image.fromarray(full_arr, "RGBA")

    mips = [new_mip0]
    for mw, mh in ((256, 64), (128, 32), (64, 16), (32, 8)):
        sub_img = comp_img.resize((mw, mh), Image.Resampling.BILINEAR)
        mips.append(encode_etc1a4_region(np.array(sub_img, dtype=np.uint8), alpha_cutoff=18))

    out = header + b"".join(mips)
    assert len(out) == 87424, f"Unexpected size {len(out)}"
    return out


def read_cci_romfs_map(f) -> Dict[str, Tuple[int, int]]:
    f.seek(0x120)
    p0 = struct.unpack("<I", f.read(4))[0] * 0x200
    f.seek(p0 + 0x1B0)
    romfs_off = p0 + struct.unpack("<I", f.read(4))[0] * 0x200
    l3_off = romfs_off + 0x1000
    f.seek(l3_off)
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
    ) = struct.unpack("<10I", f.read(0x28))
    f.seek(l3_off + dmeta_off)
    dmeta = f.read(dmeta_sz)
    f.seek(l3_off + fmeta_off)
    fmeta = f.read(fmeta_sz)
    files: Dict[str, Tuple[int, int]] = {}

    def walk(doff: int, prefix: str) -> None:
        _par, _sib, child, fchild, _hn, nlen = struct.unpack_from("<6I", dmeta, doff)
        name = dmeta[doff + 24 : doff + 24 + nlen].decode("utf-16le") if nlen else ""
        cur = f"{prefix}/{name}" if prefix and name else (name or prefix)
        foff = fchild
        while foff != 0xFFFFFFFF:
            _fp, fsib, fdata_off, fdata_sz, _fhn, fnlen = struct.unpack_from("<IIQQII", fmeta, foff)
            fname = fmeta[foff + 32 : foff + 32 + fnlen].decode("utf-16le")
            rel = f"{cur}/{fname}" if cur else fname
            files[rel] = (l3_off + data_off + fdata_off, fdata_sz)
            foff = fsib
        coff = child
        while coff != 0xFFFFFFFF:
            walk(coff, cur)
            coff = struct.unpack_from("<I", dmeta, coff + 4)[0]

    walk(0, "")
    return files


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--cci", type=pathlib.Path, default=DEFAULT_CCI)
    ap.add_argument("--font", type=pathlib.Path, default=DEFAULT_FONT)
    ap.add_argument("--out-dir", type=pathlib.Path, default=DEFAULT_OUT_DIR)
    ap.add_argument("--qa-dir", type=pathlib.Path, default=DEFAULT_QA_DIR)
    args = ap.parse_args()

    assert args.cci.exists(), f"Missing CCI: {args.cci}"
    assert args.font.exists(), f"Missing font: {args.font}"
    args.out_dir.mkdir(parents=True, exist_ok=True)
    args.qa_dir.mkdir(parents=True, exist_ok=True)

    # Pass 1: collect all unique 0x69xxxxxx textures and build localized replacements
    localized_compressed: Dict[int, bytes] = {}
    localized_decoded_for_qa: Dict[int, Image.Image] = {}
    orig_csz_map: Dict[int, int] = {}
    hpk_touched = 0
    entries_replaced = 0
    oversized_entries = []
    oversized_hpks = []

    with args.cci.open("rb") as f:
        files = read_cci_romfs_map(f)
        hpk_paths = sorted(k for k in files if k.endswith("/cache.hpk"))
        print(f"Scanning {len(hpk_paths)} cache.hpk files...")

        for rel in hpk_paths:
            off, sz = files[rel]
            f.seek(off)
            buf = f.read(sz)
            cnt = struct.unpack_from("<I", buf, 0)[0]
            pos = 4
            has_69 = False
            parsed = []
            for _ in range(cnt):
                h, usz, csz = struct.unpack_from("<III", buf, pos)
                pos += 12
                raw_len = usz if csz == 0 else csz
                payload = buf[pos : pos + raw_len]
                pos += raw_len
                if (h >> 24) == 0x69:
                    has_69 = True
                parsed.append((h, usz, csz, payload))
            assert pos == len(buf), f"HPK framing mismatch in {rel}"
            if not has_69:
                continue

            out_parts = [struct.pack("<I", cnt)]
            for h, usz, csz, payload in parsed:
                if (h >> 24) == 0x69:
                    assert h in AREA_TELOP_CN, f"Unmapped 0x69 telop hash: 0x{h:08x} in {rel}"
                    if h not in localized_compressed:
                        orig_dec = zlib.decompress(payload) if csz != 0 else payload
                        new_dec = build_localized_telop(orig_dec, AREA_TELOP_CN[h], args.font)
                        new_comp = zlib.compress(new_dec, 9)
                        localized_compressed[h] = new_comp
                        orig_csz_map[h] = len(payload)
                        if len(new_comp) > len(payload):
                            oversized_entries.append((hex(h), len(payload), len(new_comp)))
                        # Decode back from final packed bytes for visual QA!
                        localized_decoded_for_qa[h] = decode_etc1a4(new_dec[0x80 : 0x80 + 65536], 512, 128).crop(
                            (0, 0, 432, 72)
                        )
                    new_comp = localized_compressed[h]
                    out_parts.append(struct.pack("<III", h, 87424, len(new_comp)))
                    out_parts.append(new_comp)
                    entries_replaced += 1
                else:
                    out_parts.append(struct.pack("<III", h, usz, csz))
                    out_parts.append(payload)

            new_buf = b"".join(out_parts)
            # Note: if a specific cache.hpk grew by a few bytes due to one entry, recompress untouched entries at level 9
            # to guarantee strict new_hpk_size <= orig_hpk_size!
            if len(new_buf) > len(buf):
                recomp_parts = [struct.pack("<I", cnt)]
                for h, usz, csz, payload in parsed:
                    if (h >> 24) == 0x69:
                        nc = localized_compressed[h]
                        recomp_parts.append(struct.pack("<III", h, 87424, len(nc)))
                        recomp_parts.append(nc)
                    elif csz != 0 and payload[:2] in (b"\x78\xda", b"\x78\x9c", b"\x78\x01"):
                        raw_d = zlib.decompress(payload)
                        rc = zlib.compress(raw_d, 9)
                        best = rc if len(rc) < len(payload) else payload
                        recomp_parts.append(struct.pack("<III", h, usz, len(best)))
                        recomp_parts.append(best)
                    else:
                        recomp_parts.append(struct.pack("<III", h, usz, csz))
                        recomp_parts.append(payload)
                new_buf = b"".join(recomp_parts)

            if len(new_buf) > len(buf):
                oversized_hpks.append((rel, len(buf), len(new_buf)))

            dst = args.out_dir / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_bytes(new_buf)
            hpk_touched += 1

    print(f"Done! Unique telops localized: {len(localized_compressed)} / {len(AREA_TELOP_CN)}")
    print(f"Stage cache.hpk files modified: {hpk_touched} (total telop entries replaced: {entries_replaced})")
    print(f"Single-entry size delta > 0: {len(oversized_entries)} {oversized_entries[:5]}")
    print(f"HPK file size > orig: {len(oversized_hpks)} {oversized_hpks[:5]}")
    assert len(localized_compressed) == len(AREA_TELOP_CN)
    assert len(oversized_hpks) == 0, f"Oversized HPKs detected: {oversized_hpks}"

    # Render 2 visual QA sheets decoded back from the actual ETC1A4 bytes!
    items = sorted(localized_decoded_for_qa.items())
    for sheet_idx, chunk in enumerate([items[:32], items[32:]]):
        cols = 2
        rows_n = (len(chunk) + 1) // 2
        cell_w, cell_h = 520, 76
        canvas = Image.new("RGBA", (cols * cell_w, rows_n * cell_h), (12, 12, 12, 255))
        draw = ImageDraw.Draw(canvas)
        for i, (h, im) in enumerate(chunk):
            r, c = i // cols, i % cols
            x0, y0 = c * cell_w, r * cell_h
            bg = Image.new("RGBA", (432, 72), (0, 0, 0, 255))
            bg.alpha_composite(im)
            canvas.paste(bg, (x0 + 84, y0 + 2))
            draw.text((x0 + 4, y0 + 28), f"{h:08x}", fill=(180, 220, 180, 255))
        qa_path = args.qa_dir / f"qa_cn_sheet_{sheet_idx+1}.png"
        canvas.save(qa_path)
        print("Saved QA sheet:", qa_path)

    report = {
        "unique_telops": len(localized_compressed),
        "hpks_modified": hpk_touched,
        "entries_replaced": entries_replaced,
        "oversized_entries": oversized_entries,
        "oversized_hpks": oversized_hpks,
        "mappings": {f"0x{h:08x}": AREA_TELOP_CN[h] for h in sorted(AREA_TELOP_CN)},
    }
    (args.out_dir / "telop_patch_report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )


if __name__ == "__main__":
    main()
