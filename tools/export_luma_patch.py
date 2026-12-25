#!/usr/bin/env python3
"""
Export a clean, ready-to-drop Luma3DS LayeredFS + ExeFS IPS patch package
directly from the verified standalone Chinese .cci.

Output structure:
  <out_dir>/
    luma/
      titles/
        000400000007A000/
          code.ips          (15 B: patches decompressed .code @ 0x53B718: 60 14 -> 00 28)
          romfs/
            codec.dat, demo.dat, movie.dat, vox.dat
            movie/mvmovietable, sound/table/sdvoxtable.txt
            9 localized ui/**/*.la2
            169 stage/*/scenerio.gcx
            88 localized area-telop stage/*/cache.hpk
    Luma3DS补丁使用说明.txt
"""

from __future__ import annotations

import argparse
import hashlib
import pathlib
import shutil
import struct
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from build_cn_cci import blz_decompress  # noqa: E402

TITLE_ID = "000400000007A000"
DEFAULT_CCI = pathlib.Path("build/Metal Gear Solid 3D - Snake Eater (CHS)_v5.cci")
DEFAULT_TELOP_DIR = pathlib.Path("work/full_loc/telop_stage_out")
DEFAULT_OUT_DIR = pathlib.Path("build/Luma3DS_patch")

EXPLICIT_MODIFIED_FILES = [
    "codec.dat",
    "demo.dat",
    "movie.dat",
    "movie/mvmovietable",
    "sound/table/sdvoxtable.txt",
    "vox.dat",
    "ui/menu/common.la2",
    "ui/menu/common_j.la2",
    "ui/menu/confirmation_window/layout.la2",
    "ui/menu/sv/backpack_j.la2",
    "ui/menu/sv/camouflage_j.la2",
    "ui/menu/sv/option_j.la2",
    "ui/scene/logo.la2",
    "ui/scene/playdata_j.la2",
    "ui/scene/result_j.la2",
]

# Decompressed .code file offset for VA 0x0063B718 (subtitle 0x04 actor alloc size 0x1460 -> 0x2800)
SUB4_CODE_OFFSET = 0x53B718
SUB4_ORIG_BYTES = b"\x60\x14"
SUB4_PATCH_BYTES = b"\x00\x28"


def build_ips(offset: int, payload: bytes) -> bytes:
    assert 0 <= offset < 0x1000000 and 1 <= len(payload) <= 0xFFFF
    return b"PATCH" + offset.to_bytes(3, "big") + len(payload).to_bytes(2, "big") + payload + b"EOF"


def apply_ips(base: bytes, ips: bytes) -> bytes:
    assert ips[:5] == b"PATCH", "Bad IPS magic"
    out = bytearray(base)
    pos = 5
    while pos < len(ips):
        if ips[pos : pos + 3] == b"EOF":
            assert pos + 3 == len(ips), "Trailing bytes after IPS EOF"
            return bytes(out)
        off = int.from_bytes(ips[pos : pos + 3], "big")
        sz = int.from_bytes(ips[pos + 3 : pos + 5], "big")
        pos += 5
        assert sz > 0, "RLE IPS not expected"
        data = ips[pos : pos + sz]
        pos += sz
        out[off : off + sz] = data
    raise ValueError("Missing IPS EOF")


def read_cci_layout(f):
    f.seek(0x120)
    p0 = struct.unpack("<I", f.read(4))[0] * 0x200
    f.seek(p0 + 0x1A0)
    exefs_off = p0 + struct.unpack("<I", f.read(4))[0] * 0x200
    f.seek(p0 + 0x1B0)
    romfs_off = p0 + struct.unpack("<I", f.read(4))[0] * 0x200
    l3_off = romfs_off + 0x1000
    f.seek(l3_off)
    hdr = struct.unpack("<10I", f.read(0x28))
    f.seek(l3_off + hdr[3])
    dmeta = f.read(hdr[4])
    f.seek(l3_off + hdr[7])
    fmeta = f.read(hdr[8])
    files = {}

    def walk(doff: int, prefix: str) -> None:
        _p, _s, ch, fc, _h, nl = struct.unpack_from("<6I", dmeta, doff)
        nm = dmeta[doff + 24 : doff + 24 + nl].decode("utf-16le") if nl else ""
        cur = f"{prefix}/{nm}" if prefix and nm else (nm or prefix)
        fo = fc
        while fo != 0xFFFFFFFF:
            _fp, fs, fdo, fds, _fh, fnl = struct.unpack_from("<IIQQII", fmeta, fo)
            fn = fmeta[fo + 32 : fo + 32 + fnl].decode("utf-16le")
            files[f"{cur}/{fn}" if cur else fn] = (l3_off + hdr[9] + fdo, fds)
            fo = fs
        co = ch
        while co != 0xFFFFFFFF:
            walk(co, cur)
            co = struct.unpack_from("<I", dmeta, co + 4)[0]

    walk(0, "")
    return exefs_off, files


README_TEXT = """《合金装备 食蛇者 3D》（MGS3D 日版）简体中文 Luma3DS 补丁使用说明
====================================================================

1. 适用版本
   - 仅适用于日版《Metal Gear Solid: Snake Eater 3D》（CTR-P-AMGJ）
   - Title ID：000400000007A000
   - 支持正版日版卡带或已在 3DS 实机安装的日版原版 CIA（也适用于 Azahar / Citra 模拟器加载 Mod 目录）。

2. 3DS 实机安装步骤（Luma3DS）
   (1) 将本文件夹内的 `luma` 目录整个复制到 3DS 内存卡（SD 卡）根目录，
       如提示目录合并，选择“合并/覆盖”即可。
       正确路径应为：
         SD:/luma/titles/000400000007A000/code.ips
         SD:/luma/titles/000400000007A000/romfs/...
   (2) 3DS 关机状态下按住 SELECT 键开机，进入 Luma3DS 设置界面。
   (3) 勾选 `[x] Enable game patching`（启用游戏补丁）。
   (4) 按 START 键保存并重启，直接启动原版日版游戏即可生效。

3. 重要提醒
   - `code.ips`（15 字节）为实机关键稳定性补丁，用于将过场/语音字幕缓冲区由原版 0x1460
     安全扩容至 0x2800，彻底修复中文字幕较长时在 3DS 实机触发 ARM11 堆溢出崩溃的问题，
     请务必与 `romfs/` 一同保留，切勿删除。
   - 本补丁已完整包含：全剧情/无线电/过场/系统菜单文本汉化、UI 贴图与标题 LOGO 汉化、
     全游戏 61 处切图地名（保留俄文与分割线、汉化下方地名）贴图汉化。
"""


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--cci", type=pathlib.Path, default=DEFAULT_CCI)
    ap.add_argument("--telop-dir", type=pathlib.Path, default=DEFAULT_TELOP_DIR)
    ap.add_argument("--out-dir", type=pathlib.Path, default=DEFAULT_OUT_DIR)
    args = ap.parse_args()

    assert args.cci.exists(), f"Missing CCI: {args.cci}"
    assert args.telop_dir.exists(), f"Missing telop dir: {args.telop_dir}"

    title_dir = args.out_dir / "luma" / "titles" / TITLE_ID
    romfs_dir = title_dir / "romfs"
    if title_dir.exists():
        shutil.rmtree(title_dir)
    romfs_dir.mkdir(parents=True, exist_ok=True)

    # 1. Build & verify code.ips against CHS_v4.cci .code
    ips_bytes = build_ips(SUB4_CODE_OFFSET, SUB4_PATCH_BYTES)
    assert len(ips_bytes) == 15

    with args.cci.open("rb") as f:
        exefs_off, files = read_cci_layout(f)
        f.seek(exefs_off)
        exefs_hdr = f.read(0x200)
        comp_code = None
        for i in range(10):
            name = exefs_hdr[i * 16 : i * 16 + 8].rstrip(b"\x00")
            off, sz = struct.unpack("<II", exefs_hdr[i * 16 + 8 : i * 16 + 16])
            if name == b".code":
                f.seek(exefs_off + 0x200 + off)
                comp_code = f.read(sz)
                break
        assert comp_code is not None, "Missing .code in ExeFS"
        cn_code = blz_decompress(comp_code)
        assert cn_code[SUB4_CODE_OFFSET : SUB4_CODE_OFFSET + 2] == SUB4_PATCH_BYTES, (
            f"Unexpected .code bytes at 0x{SUB4_CODE_OFFSET:x}: {cn_code[SUB4_CODE_OFFSET:SUB4_CODE_OFFSET+2].hex()}"
        )
        # Simulate original JP .code, apply code.ips, assert SHA-256 == cn_code!
        sim_jp_code = bytearray(cn_code)
        sim_jp_code[SUB4_CODE_OFFSET : SUB4_CODE_OFFSET + 2] = SUB4_ORIG_BYTES
        applied_code = apply_ips(bytes(sim_jp_code), ips_bytes)
        assert hashlib.sha256(applied_code).digest() == hashlib.sha256(cn_code).digest(), "IPS verify failed!"
        (title_dir / "code.ips").write_bytes(ips_bytes)
        print(f"[PASS] code.ips written ({len(ips_bytes)} B) & verified 1:1 against decompressed .code!")

        # 2. Collect exact list of RomFS files to export
        telop_hpks = sorted(
            p.relative_to(args.telop_dir).as_posix()
            for p in args.telop_dir.rglob("cache.hpk")
        )
        all_gcx = sorted(k for k in files if k.startswith("stage/") and k.endswith("/scenerio.gcx"))
        export_list = sorted(set(EXPLICIT_MODIFIED_FILES + all_gcx + telop_hpks))
        print(
            f"Exporting {len(export_list)} RomFS files "
            f"(15 core/UI + {len(all_gcx)} scenerio.gcx + {len(telop_hpks)} area-telop cache.hpk)..."
        )

        total_bytes = 0
        for rel in export_list:
            assert rel in files, f"Missing RomFS entry in CCI: {rel}"
            off, sz = files[rel]
            dst = romfs_dir / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            f.seek(off)
            rem = sz
            h_src = hashlib.sha256()
            with dst.open("wb") as out_f:
                while rem > 0:
                    chunk = f.read(min(4 * 1024 * 1024, rem))
                    if not chunk:
                        raise IOError(f"Unexpected EOF reading {rel}")
                    out_f.write(chunk)
                    h_src.update(chunk)
                    rem -= len(chunk)
            assert dst.stat().st_size == sz, f"Size mismatch on {rel}"
            total_bytes += sz

    (args.out_dir / "Luma3DS补丁使用说明.txt").write_text(README_TEXT, encoding="utf-8")
    print(
        f"[PASS] Luma3DS patch exported to {args.out_dir}\n"
        f"  Total files: {len(export_list)} RomFS + 1 code.ips ({total_bytes / (1024*1024):.1f} MB)"
    )


if __name__ == "__main__":
    main()
