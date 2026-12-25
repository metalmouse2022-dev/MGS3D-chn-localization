#!/usr/bin/env python3
"""Full-game Simplified Chinese binary reinjection builder for MGS3D (Japan).

Reinjects all 13,092 proofread Simplified Chinese canonical strings across ALL 5 containers
(all 169 stage GCXs, all 2,326 codec.dat records, movie.dat, vox.dat, demo.dat)
plus preserves the 3 Fusion-Pixel UI .la2 textures into LayeredFS, then mirrors to Azahar
using NTFS hardlinks for multi-hundred-MB containers (saving SSD writes).

Verified against MGS3D .code:
  - GCX local font slot[2] + slot[4] -> native 2,040 glyphs (0x8C01..0x97FF)
  - Subtitle (movie/vox/demo) slot[3] -> native 1,020 glyphs (0x9001..0x93FF)
  - Never modifies base .cia / .cci or launches azahar.exe.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import struct
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import codec_tool as ct  # noqa: E402
import gcx_tool as gt  # noqa: E402
import inspect_3ds as i3d  # noqa: E402
import mgs3_codec as mc  # noqa: E402

DEFAULT_CCI = Path("Metal Gear Solid 3D - Snake Eater (Japan).cci")
FULL_TR_FILE = Path("work/full_loc/full_game_translations.json")
OCC_FILE = Path("work/full_loc/occurrences_index.json")
DEFAULT_OUT = Path("build/layeredfs/000400000007A000/romfs")
DEFAULT_AZAHAR = Path(
    os.environ.get("AZAHAR_MOD_DIR", "build/azahar_mod/000400000007A000/romfs")
)


def parse_sub4_raw(chunk: bytes) -> dict:
    """Losslessly parse a type=4 subtitle subchunk preserving w2, w3, line timing/w2/tag, and extra mid-bytes."""
    ssz = len(chunk)
    sid, orig_sz, w2, w3 = struct.unpack_from("<IIII", chunk, 0)
    assert sid == 4 and orig_sz == ssz
    chunk_hdr_u32 = struct.unpack_from("<I", chunk, 0x10)[0]
    body_end = min(ssz, 0x14 + chunk_hdr_u32)
    p = 0x14
    lines: list[dict] = []
    max_k = 0

    while p + 0x10 <= body_end:
        l_start, l_dur, l_w2, l_lt = struct.unpack_from("<IIII", chunk, p)
        if max_k > 0 and l_start == max_k * 64 and p + 4 + l_start <= ssz:
            break
        line_len = l_lt & 0xFFFF
        line_tag = (l_lt >> 16) & 0xFFFF
        if line_len < 0x14 or (line_len % 4) != 0 or p + line_len > body_end or line_tag > 0x20:
            break
        t_start = p + 0x10
        j = t_start
        while j < p + line_len:
            b0 = chunk[j]
            if b0 == 0:
                break
            if b0 >= 0x80 and j + 1 < p + line_len:
                if 0x90 <= b0 <= 0x93 and chunk[j + 1] >= 1:
                    max_k = max(max_k, (b0 - 0x90) * 255 + chunk[j + 1])
                j += 2
            else:
                j += 1
        lines.append(
            {
                "start": l_start,
                "dur": l_dur,
                "w2": l_w2,
                "tag": line_tag,
                "raw": chunk[t_start:j],
            }
        )
        p += line_len

    lines_end = p
    extra_mid = chunk[lines_end:body_end]
    fon_data = b""
    if max_k > 0:
        if body_end + 4 + max_k * 64 <= ssz and struct.unpack_from("<I", chunk, body_end)[0] == max_k * 64:
            fon_data = chunk[body_end + 4 : body_end + 4 + max_k * 64]
        else:
            found_fl = None
            for probe in range(body_end, ssz - 4, 4):
                if struct.unpack_from("<I", chunk, probe)[0] == max_k * 64 and probe + 4 + max_k * 64 <= ssz:
                    found_fl = probe
                    break
            if found_fl is None:
                raise ValueError(f"Could not locate fon_data (max_k={max_k}) in sub4 chunk (body_end=0x{body_end:X}, ssz=0x{ssz:X})")
            extra_mid = chunk[lines_end:found_fl]
            fon_data = chunk[found_fl + 4 : found_fl + 4 + max_k * 64]

    return {
        "w2": w2,
        "w3": w3,
        "chunk_hdr_u32": chunk_hdr_u32,
        "lines": lines,
        "extra_mid": extra_mid,
        "fon_data": fon_data,
    }


def rebuild_sub4_cn(
    orig_chunk: bytes,
    line_translations: dict[int, str],
    font_size: int = 14,
) -> bytes:
    """Rebuild a 0x04 subtitle chunk replacing only translated line indices with Simplified Chinese."""
    info = parse_sub4_raw(orig_chunk)
    pool = mc.InlineGlyphPool(base_hi=0x90, font_path=mc.HARMONY_MEDIUM, font_size=font_size)
    orig_fon = info["fon_data"]
    old_to_new_g: dict[int, bytes] = {}

    def remap_untouched(raw: bytes) -> bytes:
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
                if 0x90 <= b0 <= 0x93 and b1 >= 1:
                    old_idx = (b0 - 0x90) * 255 + b1
                    if old_idx not in old_to_new_g:
                        g_off = (old_idx - 1) * 64
                        g64 = orig_fon[g_off : g_off + 64]
                        if len(g64) != 64:
                            raise ValueError(f"Original subtitle glyph {old_idx} out of bounds")
                        new_idx = pool.add_raw_glyph(g64)
                        old_to_new_g[old_idx] = pool.index_to_bytes(new_idx)
                    out.extend(old_to_new_g[old_idx])
                else:
                    out.extend((b0, b1))
                i += 2
            else:
                out.append(b0)
                i += 1
        return bytes(out)

    encoded_lines: list[tuple[dict, bytes]] = []
    for li, ln in enumerate(info["lines"]):
        if li in line_translations:
            prepared = mc.prepare_markup_for_encode(line_translations[li], is_subtitle=True)
            new_raw = mc.encode_chinese_text(prepared, pool, ascii_2byte=True)
        else:
            new_raw = remap_untouched(ln["raw"])
        encoded_lines.append((ln, new_raw))

    assert len(pool.glyphs) <= 1020, f"Subtitle chunk exceeded 1020 glyphs ({len(pool.glyphs)})"
    fon_payload = pool.to_bytes()

    body = bytearray()
    body.extend(struct.pack("<I", info["chunk_hdr_u32"]))
    for ln, raw_bytes in encoded_lines:
        raw_nul = len(raw_bytes) + 1
        aligned_len = (raw_nul + 3) & ~3
        rec_size = 0x10 + aligned_len
        body.extend(struct.pack("<IIIHH", ln["start"], ln["dur"], ln["w2"], rec_size, ln["tag"]))
        body.extend(raw_bytes)
        body.append(0)
        body.extend(b"\x00" * (aligned_len - raw_nul))

    if info["extra_mid"]:
        body.extend(info["extra_mid"])
        struct.pack_into("<I", body, 0, len(body) - 4)
        if fon_payload:
            body.extend(struct.pack("<I", len(fon_payload)))
            body.extend(fon_payload)
    elif fon_payload:
        struct.pack_into("<I", body, 0, len(body) - 4)
        body.extend(struct.pack("<I", len(fon_payload)))
        body.extend(fon_payload)
    else:
        if info["fon_data"]:
            struct.pack_into("<I", body, 0, len(body) - 4)

    total = 16 + len(body)
    pad = ((total + 15) & ~15) - total
    body.extend(b"\x00" * pad)
    sub_sz = 16 + len(body)
    return struct.pack("<IIII", 4, sub_sz, info["w2"], info["w3"]) + bytes(body)


def walk_dat_streams(read_fn, total_sz: int):
    """Yield (start_off, aligned_end_off, chunks_list[(cid, off, size)], has_f0) cleanly."""
    pos = 0
    while pos + 16 <= total_sz:
        hdr = read_fn(pos, 16)
        cid, csz, _, _ = struct.unpack("<IIII", hdr)
        if cid == 0x10 and csz in (0x10, 0x20, 0x30, 0x40):
            st_start = pos
            chunks: list[tuple[int, int, int]] = []
            has_f0 = False
            while pos + 16 <= total_sz:
                chdr = read_fn(pos, 16)
                ccid, ccsz, _, _ = struct.unpack("<IIII", chdr)
                cid_lo = ccid & 0xFFFF
                if ccid == 0x10 and ccsz in (0x10, 0x20, 0x30, 0x40):
                    chunks.append((ccid, pos, ccsz))
                    pos += ccsz
                elif ccid == 0xF0 and ccsz == 0x10:
                    chunks.append((ccid, pos, ccsz))
                    pos = ((pos + 0x10) + 0x7FF) & ~0x7FF
                    has_f0 = True
                    break
                elif (cid_lo in (1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 16)) and 0x10 <= ccsz <= 0x2000000 and pos + ccsz <= total_sz:
                    chunks.append((ccid, pos, ccsz))
                    pos += ccsz
                else:
                    pos = (pos + 0x800) & ~0x7FF
                    break
            yield st_start, pos, chunks, has_f0
        else:
            pos = (pos + 0x800) & ~0x7FF


def patch_script_tail_locators(
    tail: bytes,
    *,
    codec_loc_map: dict[int, int] | None = None,
    orig_codec_su: dict[int, int] | None = None,
    demo_sec_map: dict[int, int] | None = None,
    vox_sec_map: dict[int, int] | None = None,
    movie_sec_map: dict[int, int] | None = None,
) -> tuple[bytes, dict[str, int]]:
    """Patch codec.dat, demo.dat (0x10xxxxxx), vox.dat (0x20xxxxxx), and movie.dat (66e5b134 0a 0x10xxxxxx) locators."""
    buf = bytearray(tail)
    n = len(buf)
    counts = {"codec": 0, "demo": 0, "vox": 0, "movie": 0}

    # 1. codec.dat locators:
    #    - 01 <u16_le freq 14000..15000> 0A <u32> (all radio frequencies 140.00..150.00)
    #    - 6D 23 <u32> (direct script codec call)
    #    - 11 10 01 <xx> 0A <u32> (stage s101a/s101b/s101a_0 radio calls)
    if codec_loc_map and orig_codec_su:
        patched_pos: set[int] = set()
        for i in range(n - 5):
            u32_pos = -1
            if buf[i] == 0x0A:
                if i >= 3 and buf[i - 3] == 0x01:
                    freq = struct.unpack_from("<H", buf, i - 2)[0]
                    if 14000 <= freq <= 15000:
                        u32_pos = i + 1
                elif i >= 4 and buf[i - 4 : i - 1] == b"\x11\x10\x01":
                    u32_pos = i + 1
            elif i <= n - 6 and buf[i] == 0x6D and buf[i + 1] == 0x23:
                u32_pos = i + 2

            if u32_pos != -1 and u32_pos not in patched_pos:
                val = struct.unpack_from("<I", buf, u32_pos)[0]
                off24 = val & 0x00FFFFFF
                if off24 in codec_loc_map:
                    su = (val >> 24) & 0xFF
                    if abs(su - orig_codec_su[off24]) <= 2:
                        struct.pack_into("<I", buf, u32_pos, codec_loc_map[off24])
                        patched_pos.add(u32_pos)
                        counts["codec"] += 1

    # 2. demo.dat locators: 0a <u32 (0x10 << 24 | sec)> in verified GCX demo-call context
    if demo_sec_map:
        for i in range(n - 5):
            if buf[i] == 0x0A and buf[i + 4] == 0x10:
                val = struct.unpack_from("<I", buf, i + 1)[0]
                sec = val & 0x00FFFFFF
                if sec > 0 and sec in demo_sec_map:
                    new_sec = demo_sec_map[sec]
                    if new_sec != sec:
                        pre_ok = i >= 3 and buf[i - 3 : i] == b"\x69\x00\x00"
                        post_ok = (i + 9 <= n) and (
                            buf[i + 5 : i + 9] in (b"\x57\x6e\x74\xa3", b"\x55\x4c\x18\x71")
                            or buf[i + 5 : i + 8] == b"\x07\x11\x6d"
                        )
                        if pre_ok or post_ok:
                            struct.pack_into("<I", buf, i + 1, 0x10000000 | new_sec)
                            counts["demo"] += 1

    # 3. vox.dat locators: 0a <u32 (0x20 << 24 | sec)>
    if vox_sec_map:
        for i in range(n - 5):
            if buf[i] == 0x0A and buf[i + 4] == 0x20:
                val = struct.unpack_from("<I", buf, i + 1)[0]
                sec = val & 0x00FFFFFF
                if sec in vox_sec_map:
                    struct.pack_into("<I", buf, i + 1, 0x20000000 | vox_sec_map[sec])
                    counts["vox"] += 1

    # 4. movie.dat locators: 66 e5 b1 34 0a <u32 (0x10 << 24 | sec)>
    if movie_sec_map:
        for i in range(n - 9):
            if buf[i : i + 5] == b"\x66\xe5\xb1\x34\x0a" and buf[i + 8] == 0x10:
                val = struct.unpack_from("<I", buf, i + 5)[0]
                sec = val & 0x00FFFFFF
                if sec in movie_sec_map and movie_sec_map[sec] != sec:
                    struct.pack_into("<I", buf, i + 5, 0x10000000 | movie_sec_map[sec])
                    counts["movie"] += 1

    return bytes(buf), counts


def mirror_to_azahar_hardlink(src_root: Path, dst_root: Path) -> tuple[int, int]:
    """Mirror src_root -> dst_root, using os.link() for files >= 10 MB on the same NTFS volume."""
    if dst_root.exists():
        shutil.rmtree(dst_root)
    copied = 0
    linked = 0
    for src in sorted(p for p in src_root.rglob("*") if p.is_file()):
        rel = src.relative_to(src_root)
        dst = dst_root / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        if src.stat().st_size >= 10 * 1024 * 1024:
            try:
                os.link(src, dst)
                linked += 1
                continue
            except OSError:
                pass
        shutil.copy2(src, dst)
        copied += 1
    return copied, linked


def rebuild_stages_only(
    cci_path: Path,
    out_root: Path,
    azahar_dir: str,
    stage_tr: dict[str, dict[int, str]],
) -> int:
    """SSD-friendly rebuild: update only stage/*.gcx preserving .dat containers and relocated script_tail."""
    man_path = Path("work/full_loc/build_manifest.json")
    manifest = json.loads(man_path.read_text(encoding="utf-8"))
    old_locs = {item["path"]: item.get("locators", {"codec": 0, "demo": 0, "vox": 0}) for item in manifest.get("stages_patched", [])}
    az_root = Path(azahar_dir) if azahar_dir else None

    print("[Stages-Only] Rebuilding modified /stage/*/scenerio.gcx (preserving .dat & script_tail)...", flush=True)
    new_stages_patched = []
    stage_max_glyphs = (0, "")
    rewritten = 0
    synced = 0

    with cci_path.open("rb") as f:
        _, _, parts = i3d.parse_container_partitions(f, cci_path)
        info = i3d.parse_ncch_header(f, parts[0])
        _, files = i3d.parse_romfs_tree(f, info, None)
        fmap = {p: (o, s) for p, o, s in files}
        gcx_paths = sorted(p for p in fmap if p.endswith(".gcx"))

        for sp in gcx_paths:
            dst_p = out_root / sp.lstrip("/")
            if not dst_p.is_file():
                continue
            old_dep_bytes = dst_p.read_bytes()
            g_old = gt.parse_gcx(old_dep_bytes)
            preserved_tail = g_old.script_tail

            off, sz = fmap[sp]
            orig_bytes = i3d.read_section(f, info, info.romfs_off, 3, off, sz, None)
            g = gt.parse_gcx(orig_bytes)

            if sp in stage_tr and len(g.entries) > 0:
                reps = {
                    idx: mc.prepare_markup_for_encode(cn, is_subtitle=False)
                    for idx, cn in stage_tr[sp].items()
                }
                g_pat, pool = gt.patch_gcx_strings(g, reps, font_size=14)
                if len(pool.glyphs) > stage_max_glyphs[0]:
                    stage_max_glyphs = (len(pool.glyphs), sp)
            else:
                g_pat = g

            g_pat = gt.GcxFile(
                prefix=g_pat.prefix,
                blk_sz=g_pat.blk_sz,
                res_off=g_pat.res_off,
                str_rel=g_pat.str_rel,
                fon_rel=g_pat.fon_rel,
                seed=g_pat.seed,
                header_extra=g_pat.header_extra,
                entries=g_pat.entries,
                str_plain=g_pat.str_plain,
                fon_raw=g_pat.fon_raw,
                script_tail=preserved_tail,
            )
            new_gcx = gt.build_gcx(g_pat)
            ct.validate_gcx_record(new_gcx, sp)

            if new_gcx != old_dep_bytes:
                dst_p.write_bytes(new_gcx)
                rewritten += 1
            if az_root is not None:
                az_dst = az_root / sp.lstrip("/")
                az_dst.parent.mkdir(parents=True, exist_ok=True)
                if not az_dst.is_file() or az_dst.read_bytes() != new_gcx:
                    shutil.copy2(dst_p, az_dst)
                    synced += 1

            new_stages_patched.append(
                {
                    "path": sp,
                    "size": len(new_gcx),
                    "locators": old_locs.get(sp, {"codec": 0, "demo": 0, "vox": 0}),
                }
            )

    manifest["stages_patched"] = new_stages_patched
    if "stage_gcx" in manifest.get("stats", {}):
        manifest["stats"]["stage_gcx"]["written"] = len(new_stages_patched)
        manifest["stats"]["stage_gcx"]["max_glyphs"] = stage_max_glyphs
    man_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    print(
        f"  stage GCXs: {len(new_stages_patched)} total, {rewritten} rewritten on build, "
        f"{synced} synced to Azahar, max_glyphs={stage_max_glyphs}",
        flush=True,
    )
    print("=== STAGES-ONLY PATCH REBUILD COMPLETE ===")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="Build full-game MGS3D Simplified Chinese LayeredFS patch")
    ap.add_argument("--cci", default=str(DEFAULT_CCI))
    ap.add_argument("--out-dir", default=str(DEFAULT_OUT))
    ap.add_argument("--azahar-dir", default=str(DEFAULT_AZAHAR))
    ap.add_argument(
        "--stages-only",
        action="store_true",
        help="SSD-friendly rebuild: update only stage/*.gcx preserving existing .dat containers and script_tail locators",
    )
    args = ap.parse_args()

    cci_path = Path(args.cci)
    out_root = Path(args.out_dir)
    out_root.mkdir(parents=True, exist_ok=True)

    full_tr = json.loads(FULL_TR_FILE.read_text(encoding="utf-8"))["translations"]
    occ_list = json.loads(OCC_FILE.read_text(encoding="utf-8"))["occurrences"]

    movie_tr: dict[int, dict[int, str]] = {}  # abs_off -> {line_idx: cn}
    vox_tr: dict[int, dict[int, str]] = {}
    demo_tr: dict[int, dict[int, str]] = {}
    codec_tr: dict[int, dict[int, str]] = {}  # byte_off -> {entry_idx: cn}
    stage_tr: dict[str, dict[int, str]] = {}  # stage_path -> {entry_idx: cn}

    for o in occ_list:
        cn = full_tr[o["uid"]]["cn"]
        kind = o["kind"]
        if kind == "movie_dat":
            movie_tr.setdefault(int(o["loc_id"], 16), {})[int(o["entry_id"])] = cn
        elif kind == "vox_dat":
            vox_tr.setdefault(int(o["loc_id"], 16), {})[int(o["entry_id"])] = cn
        elif kind == "demo_dat":
            demo_tr.setdefault(int(o["loc_id"], 16), {})[int(o["entry_id"])] = cn
        elif kind == "codec_dat":
            codec_tr.setdefault(int(o["loc_id"], 16), {})[int(o["entry_id"])] = cn
        elif kind == "stage_gcx":
            stage_tr.setdefault(o["container"], {})[int(o["entry_id"])] = cn

    if args.stages_only:
        return rebuild_stages_only(cci_path, out_root, args.azahar_dir, stage_tr)

    manifest: dict = {"stages_patched": [], "stats": {}}

    with cci_path.open("rb") as f:
        _, _, parts = i3d.parse_container_partitions(f, cci_path)
        info = i3d.parse_ncch_header(f, parts[0])
        _, files = i3d.parse_romfs_tree(f, info, None)
        fmap = {p: (o, s) for p, o, s in files}

        def rfile(p: str, start: int = 0, length: int | None = None) -> bytes:
            off, sz = fmap[p]
            ln = (sz - start) if length is None else min(length, sz - start)
            return i3d.read_section(f, info, info.romfs_off, 3, off + start, ln, None)

        # Ensure UI pixel patches are in out_root (if user didn't already keep them there)
        ui_needed = [
            "ui/menu/common_j.la2",
            "ui/scene/playdata_j.la2",
            "ui/menu/sv/option_j.la2",
            "ui/scene/result_j.la2",
            "ui/menu/sv/backpack_j.la2",
            "ui/menu/sv/camouflage_j.la2",
            "ui/menu/common.la2",
            "ui/menu/confirmation_window/layout.la2",
            "ui/scene/logo.la2",
        ]
        if any(not (out_root / u).is_file() for u in ui_needed):
            import build_ui_patch as bup  # noqa: E402
            bup.build_ui_patches(out_root, cci_path=cci_path)

        # ------------------------------------------------------------------
        # Stage A: /movie.dat + /movie/mvmovietable
        # ------------------------------------------------------------------
        print("[Stage A] Rebuilding /movie.dat + /movie/mvmovietable...", flush=True)
        _, mdat_sz = fmap["/movie.dat"]
        movie_sec_map: dict[int, int] = {}
        out_mdat = bytearray()
        for st_off, end_off, chunks, _has_f0 in walk_dat_streams(lambda s, l: rfile("/movie.dat", s, l), mdat_sz):
            old_sec = st_off // 0x800
            new_sec = len(out_mdat) // 0x800
            movie_sec_map[old_sec] = new_sec
            for cid, coff, csz in chunks:
                raw_chunk = rfile("/movie.dat", coff, csz)
                if cid == 4 and coff in movie_tr:
                    out_mdat.extend(rebuild_sub4_cn(raw_chunk, movie_tr[coff], font_size=14))
                else:
                    out_mdat.extend(raw_chunk)
            while len(out_mdat) % 0x800 != 0:
                out_mdat.append(0)

        mtbl = bytearray(rfile("/movie/mvmovietable"))
        stride = 44
        for idx in range(len(mtbl) // stride):
            w0 = struct.unpack_from("<I", mtbl, idx * stride)[0]
            if (w0 >> 24) == 0x10:
                sec = w0 & 0x00FFFFFF
                if sec in movie_sec_map:
                    struct.pack_into("<I", mtbl, idx * stride, 0x10000000 | movie_sec_map[sec])
        (out_root / "movie.dat").write_bytes(bytes(out_mdat))
        (out_root / "movie").mkdir(parents=True, exist_ok=True)
        (out_root / "movie/mvmovietable").write_bytes(bytes(mtbl))
        manifest["stats"]["movie_dat"] = {
            "orig_bytes": mdat_sz,
            "new_bytes": len(out_mdat),
            "streams": len(movie_sec_map),
        }
        print(f"  movie.dat: {mdat_sz:,d} -> {len(out_mdat):,d} B ({len(movie_sec_map)} streams)", flush=True)

        # ------------------------------------------------------------------
        # Stage B: /vox.dat + /sound/table/sdvoxtable.txt (In-place when fitting, append when grown)
        # ------------------------------------------------------------------
        print("[Stage B] Building /vox.dat (in-place + append grown) + /sound/table/sdvoxtable.txt...", flush=True)
        _, vdat_sz = fmap["/vox.dat"]
        vox_out_path = out_root / "vox.dat"
        vox_sec_map: dict[int, int] = {}
        orig_vtxt_raw = rfile("/sound/table/sdvoxtable.txt").decode("ascii", "replace")
        orig_lines = orig_vtxt_raw.splitlines()
        orig_secs_sorted = sorted(
            {
                int(ln.split("\t")[0].strip(), 16)
                for ln in orig_lines
                if "\t" in ln and int(ln.split("\t")[0].strip(), 16) != 0xFFFFFFFF
            }
        )
        pad_len = ((vdat_sz + 0x7FF) & ~0x7FF) - vdat_sz
        next_orig_sec = {
            orig_secs_sorted[i]: orig_secs_sorted[i + 1] for i in range(len(orig_secs_sorted) - 1)
        }
        next_orig_sec[orig_secs_sorted[-1]] = (vdat_sz + pad_len) // 0x800

        v_inplace = 0
        v_appended = 0
        with vox_out_path.open("w+b") as vf:
            pos = 0
            while pos < vdat_sz:
                buf = rfile("/vox.dat", pos, min(8 * 1024 * 1024, vdat_sz - pos))
                vf.write(buf)
                pos += len(buf)
            if pad_len:
                vf.write(b"\x00" * pad_len)
            cur_v_off = vdat_sz + pad_len

            for st_off, end_off, chunks, _has_f0 in walk_dat_streams(lambda s, l: rfile("/vox.dat", s, l), vdat_sz):
                if not any(cid == 4 and coff in vox_tr for cid, coff, _ in chunks):
                    continue
                old_sec = st_off // 0x800
                stream_buf = bytearray()
                for cid, coff, csz in chunks:
                    raw_chunk = rfile("/vox.dat", coff, csz)
                    if cid == 4 and coff in vox_tr:
                        stream_buf.extend(rebuild_sub4_cn(raw_chunk, vox_tr[coff], font_size=14))
                    else:
                        stream_buf.extend(raw_chunk)
                while len(stream_buf) % 0x800 != 0:
                    stream_buf.append(0)
                orig_slot_bytes = end_off - st_off
                new_secs = len(stream_buf) // 0x800
                if len(stream_buf) <= orig_slot_bytes and old_sec + new_secs <= next_orig_sec.get(old_sec, (vdat_sz + pad_len) // 0x800):
                    # Write in-place so dynamic lookups (e.g. all 1,555 ENE_* enemy voices) hit Chinese directly!
                    if len(stream_buf) < orig_slot_bytes:
                        stream_buf.extend(b"\x00" * (orig_slot_bytes - len(stream_buf)))
                    vf.seek(st_off)
                    vf.write(stream_buf)
                    v_inplace += 1
                else:
                    vf.seek(cur_v_off)
                    new_sec = cur_v_off // 0x800
                    vox_sec_map[old_sec] = new_sec
                    vf.write(stream_buf)
                    cur_v_off += len(stream_buf)
                    v_appended += 1

        # Update sdvoxtable.txt preserving exact line structure and CRLF endings
        old_sec_meta: dict[int, tuple[str, str]] = {}
        for ln in orig_lines:
            parts_l = ln.split("\t")
            if parts_l:
                try:
                    sec_val = int(parts_l[0].strip(), 16)
                    awb_id = parts_l[1].strip() if len(parts_l) > 1 else "-1"
                    cmt = parts_l[2].strip() if len(parts_l) > 2 else "#"
                    if sec_val not in old_sec_meta:
                        old_sec_meta[sec_val] = (awb_id, cmt)
                except ValueError:
                    pass

        extra_lines: list[str] = []
        for old_sec, new_sec in sorted(vox_sec_map.items(), key=lambda kv: kv[1]):
            awb_id, cmt = old_sec_meta.get(old_sec, ("-1", f"# VOX_{old_sec:08X}"))
            extra_lines.append(f"{new_sec:08X}\t{awb_id}\t{cmt}_CN")

        (out_root / "sound/table").mkdir(parents=True, exist_ok=True)
        (out_root / "sound/table/sdvoxtable.txt").write_bytes(
            ("\r\n".join(orig_lines + extra_lines) + "\r\n").encode("ascii")
        )
        manifest["stats"]["vox_dat"] = {
            "orig_bytes": vdat_sz,
            "new_bytes": cur_v_off,
            "inplace_streams": v_inplace,
            "appended_streams": v_appended,
        }
        print(
            f"  vox.dat: {vdat_sz:,d} -> {cur_v_off:,d} B ({v_inplace} in-place, +{v_appended} appended)",
            flush=True,
        )

        # ------------------------------------------------------------------
        # Stage C: /demo.dat (Single-pass streaming rebuild)
        # ------------------------------------------------------------------
        print("[Stage C] Streaming-rebuilding /demo.dat (140 streams)...", flush=True)
        _, ddat_sz = fmap["/demo.dat"]
        demo_out_path = out_root / "demo.dat"
        demo_sec_map: dict[int, int] = {}
        d_rebuilt = 0

        with demo_out_path.open("wb") as df:
            cur_d_off = 0
            for st_off, end_off, chunks, _has_f0 in walk_dat_streams(lambda s, l: rfile("/demo.dat", s, l), ddat_sz):
                old_sec = st_off // 0x800
                new_sec = cur_d_off // 0x800
                demo_sec_map[old_sec] = new_sec
                has_tr = any(cid == 4 and coff in demo_tr for cid, coff, _ in chunks)
                if not has_tr:
                    # Stream-copy untouched chunk-for-chunk in 4MB slices
                    p_copy = st_off
                    while p_copy < end_off:
                        blk = rfile("/demo.dat", p_copy, min(4 * 1024 * 1024, end_off - p_copy))
                        df.write(blk)
                        p_copy += len(blk)
                    cur_d_off += end_off - st_off
                else:
                    written = 0
                    for cid, coff, csz in chunks:
                        raw_chunk = rfile("/demo.dat", coff, csz)
                        if cid == 4 and coff in demo_tr:
                            rebuilt_c = rebuild_sub4_cn(raw_chunk, demo_tr[coff], font_size=14)
                            df.write(rebuilt_c)
                            written += len(rebuilt_c)
                        else:
                            df.write(raw_chunk)
                            written += len(raw_chunk)
                    pad = ((written + 0x7FF) & ~0x7FF) - written
                    if pad:
                        df.write(b"\x00" * pad)
                    cur_d_off += written + pad
                    d_rebuilt += 1

        assert demo_sec_map.get(0) == 0
        manifest["stats"]["demo_dat"] = {
            "orig_bytes": ddat_sz,
            "new_bytes": cur_d_off,
            "total_streams": len(demo_sec_map),
            "rebuilt_sub4_streams": d_rebuilt,
        }
        print(f"  demo.dat: {ddat_sz:,d} -> {cur_d_off:,d} B ({len(demo_sec_map)} streams, {d_rebuilt} rebuilt)", flush=True)

        # ------------------------------------------------------------------
        # Stage D: /codec.dat (Append-only all translated/vox-referencing records)
        # ------------------------------------------------------------------
        print("[Stage D] Building append-only /codec.dat...", flush=True)
        cdat = rfile("/codec.dat")
        out_cdat = bytearray(cdat)
        while len(out_cdat) % 16 != 0:
            out_cdat.append(0)

        codec_loc_map: dict[int, int] = {}
        orig_codec_su: dict[int, int] = {}
        codec_vox_updated = 0
        codec_rebuilt = 0
        codec_max_glyphs = (0, "")

        pos = 0
        while pos + 16 <= len(cdat):
            if cdat[pos : pos + 4] == b"\x00\x00\x00\x00" and all(b == 0 for b in cdat[pos:]):
                break
            p_ff = cdat.find(b"\xff\xff\xff\xff", pos + 4, min(len(cdat), pos + 0x2000))
            hb = p_ff + 4
            blk_sz, res_off, str_rel, fon_rel = struct.unpack_from("<IIII", cdat, hb)
            tail_off = hb + blk_sz
            main_off = struct.unpack_from("<I", cdat, tail_off)[0]
            main_sz = struct.unpack_from("<I", cdat, tail_off + 4 + main_off)[0]
            exact_end = tail_off + 8 + main_off + main_sz
            rec = cdat[pos:exact_end]

            old_off24 = pos >> 4
            orig_padded = ((exact_end - pos) + 15) & ~15
            orig_codec_su[old_off24] = ((pos & 0x7F0) + orig_padded - 1) // 0x2000

            g = gt.parse_gcx(rec)
            new_tail, v_cnt = patch_script_tail_locators(g.script_tail, vox_sec_map=vox_sec_map)
            codec_vox_updated += v_cnt["vox"]

            has_tr = pos in codec_tr
            if has_tr or v_cnt["vox"] > 0:
                if has_tr:
                    reps = {
                        idx: mc.prepare_markup_for_encode(cn, is_subtitle=False)
                        for idx, cn in codec_tr[pos].items()
                    }
                    g_pat, pool = gt.patch_gcx_strings(g, reps, font_size=14)
                    if len(pool.glyphs) > codec_max_glyphs[0]:
                        codec_max_glyphs = (len(pool.glyphs), f"0x{pos:07X}")
                else:
                    g_pat = g
                g_pat = gt.GcxFile(
                    prefix=g_pat.prefix,
                    blk_sz=g_pat.blk_sz,
                    res_off=g_pat.res_off,
                    str_rel=g_pat.str_rel,
                    fon_rel=g_pat.fon_rel,
                    seed=g_pat.seed,
                    header_extra=g_pat.header_extra,
                    entries=g_pat.entries,
                    str_plain=g_pat.str_plain,
                    fon_raw=g_pat.fon_raw,
                    script_tail=new_tail,
                )
                new_rec = gt.build_gcx(g_pat)
                ct.validate_gcx_record(new_rec, f"codec@0x{pos:07X}")

                new_off = len(out_cdat)
                out_cdat.extend(new_rec)
                while len(out_cdat) % 16 != 0:
                    out_cdat.append(0)
                padded_len = len(out_cdat) - new_off
                new_loc = ct.pack_codec_locator(new_off, padded_len)
                # Immediate slice invariant check
                v_off, v_sec, v_in, v_rd = ct.unpack_codec_locator(new_loc)
                assert v_off == new_off and out_cdat[v_sec : v_sec + v_rd][v_in : v_in + len(new_rec)] == new_rec
                codec_loc_map[old_off24] = new_loc
                codec_rebuilt += 1

            pos = (exact_end + 15) & ~15
            while pos + 16 <= len(cdat) and cdat[pos : pos + 4] == b"\x00\x00\x00\x00":
                pos += 16

        (out_root / "codec.dat").write_bytes(bytes(out_cdat))
        manifest["stats"]["codec_dat"] = {
            "orig_bytes": len(cdat),
            "new_bytes": len(out_cdat),
            "rebuilt_records": codec_rebuilt,
            "vox_refs_updated": codec_vox_updated,
            "max_glyphs": codec_max_glyphs,
        }
        print(
            f"  codec.dat: {len(cdat):,d} -> {len(out_cdat):,d} B "
            f"({codec_rebuilt} records appended, max_glyphs={codec_max_glyphs}, vox_refs={codec_vox_updated})",
            flush=True,
        )

        # ------------------------------------------------------------------
        # Stage E: All 169 /stage/*/scenerio.gcx
        # ------------------------------------------------------------------
        print("[Stage E] Patching all 169 /stage/*/scenerio.gcx files...", flush=True)
        gcx_paths = sorted(p for p in fmap if p.endswith(".gcx"))
        # Remove any stale stage files first so out_root/stage strictly reflects current build
        if (out_root / "stage").exists():
            shutil.rmtree(out_root / "stage")

        tot_loc_counts = {"codec": 0, "demo": 0, "vox": 0, "movie": 0}
        stage_max_glyphs = (0, "")
        stages_written = 0

        for sp in gcx_paths:
            orig_bytes = rfile(sp)
            g = gt.parse_gcx(orig_bytes)
            new_tail, lcnt = patch_script_tail_locators(
                g.script_tail,
                codec_loc_map=codec_loc_map,
                orig_codec_su=orig_codec_su,
                demo_sec_map=demo_sec_map,
                vox_sec_map=vox_sec_map,
                movie_sec_map=movie_sec_map,
            )
            for k in tot_loc_counts:
                tot_loc_counts[k] += lcnt[k]

            has_str = sp in stage_tr and len(g.entries) > 0
            if not has_str and new_tail == g.script_tail:
                continue

            if has_str:
                reps = {
                    idx: mc.prepare_markup_for_encode(cn, is_subtitle=False)
                    for idx, cn in stage_tr[sp].items()
                }
                g_pat, pool = gt.patch_gcx_strings(g, reps, font_size=14)
                if len(pool.glyphs) > stage_max_glyphs[0]:
                    stage_max_glyphs = (len(pool.glyphs), sp)
            else:
                g_pat = g

            g_pat = gt.GcxFile(
                prefix=g_pat.prefix,
                blk_sz=g_pat.blk_sz,
                res_off=g_pat.res_off,
                str_rel=g_pat.str_rel,
                fon_rel=g_pat.fon_rel,
                seed=g_pat.seed,
                header_extra=g_pat.header_extra,
                entries=g_pat.entries,
                str_plain=g_pat.str_plain,
                fon_raw=g_pat.fon_raw,
                script_tail=new_tail,
            )
            new_gcx = gt.build_gcx(g_pat)
            ct.validate_gcx_record(new_gcx, sp)

            dst_p = out_root / sp.lstrip("/")
            dst_p.parent.mkdir(parents=True, exist_ok=True)
            dst_p.write_bytes(new_gcx)
            stages_written += 1
            manifest["stages_patched"].append({"path": sp, "size": len(new_gcx), "locators": lcnt})

        manifest["stats"]["stage_gcx"] = {
            "total_scanned": len(gcx_paths),
            "written": stages_written,
            "max_glyphs": stage_max_glyphs,
            "locators_updated": tot_loc_counts,
        }
        print(
            f"  stage GCXs: {stages_written}/{len(gcx_paths)} written, "
            f"max_glyphs={stage_max_glyphs}, locators={tot_loc_counts}",
            flush=True,
        )

    # Save build manifest
    man_path = Path("work/full_loc/build_manifest.json")
    man_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")

    # ------------------------------------------------------------------
    # Stage F: SSD-friendly mirror to Azahar LayeredFS
    # ------------------------------------------------------------------
    if args.azahar_dir:
        az_root = Path(args.azahar_dir)
        copied, linked = mirror_to_azahar_hardlink(out_root, az_root)
        print(f"[Stage F] Synced to {az_root}: {linked} hardlinked (>=10MB), {copied} copied", flush=True)

    print("=== FULL-GAME PATCH BUILD COMPLETE ===")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
