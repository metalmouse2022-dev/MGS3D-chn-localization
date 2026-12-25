#!/usr/bin/env python3
"""Full-game Japanese text & global inline 16x16 Kanji bitmap extractor for MGS3D.

Reads directly from decrypted `Metal Gear Solid 3D - Snake Eater (Japan).cci`
(zero temporary RomFS dumps, zero edits to base .cia/.cci) across all 5 containers:
  1. All 169 `/stage/*/scenerio.gcx`
  2. All 2,326 GCX records in `/codec.dat`
  3. `/movie.dat` subtitle streams
  4. `/vox.dat` subtitle streams
  5. `/demo.dat` subtitle streams

Outputs:
  - work/full_loc/extracted_corpus.json  (unique norm_raw strings + global glyph_catalog)
  - work/full_loc/occurrences_index.json (lossless occurrence index for reinjection)
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import struct
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import gcx_tool as gt  # noqa: E402
import inspect_3ds as i3d  # noqa: E402
import mgs3_codec as mc  # noqa: E402

DEFAULT_CCI = Path("Metal Gear Solid 3D - Snake Eater (Japan).cci")
OUT_DIR = Path("work/full_loc")

# Canonicalize button tags encoded as: 80 23  A0 7B  A3 1E  (80 XX)+  C0 7D  80 23
_BTN_RE = re.compile(r"<TAG:8023><TAG:A07B><TAG:A31E>((?:<TAG:80[0-9A-F]{2}>|.)+?)<TAG:C07D><TAG:8023>")
_TAG_ASCII_RE = re.compile(r"<TAG:80([0-9A-F]{2})>")


def atomic_write_json(path: Path, obj: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def normalize_raw_string(
    raw: bytes,
    fon_raw: bytes,
    kanji_lo: int,
    kanji_hi: int,
    glyph_catalog: dict[str, str],
) -> tuple[str, bool, bool]:
    """Decode raw MGS3 bytes into canonical tagged text with <G:hash12>, <BTN:...>, <TAG:XXYY>.
    Returns (norm_text, is_japanese, has_kanji).
    """
    out: list[str] = []
    is_jp = False
    has_kanji = False
    i = 0
    n = len(raw)

    while i < n:
        b0 = raw[i]
        if b0 == 0:
            break
        if b0 < 0x80:
            if b0 == 0x0A:
                out.append("\n")
            elif 0x20 <= b0 <= 0x7E:
                out.append(chr(b0))
            else:
                out.append(f"<0x{b0:02X}>")
            i += 1
            continue

        if i + 1 >= n:
            out.append(f"<TAG:{b0:02X}>")
            break
        b1 = raw[i + 1]

        if b0 == 0x80:
            if b1 == 0x7C:
                out.append("|")
            elif b1 == 0x23:
                out.append("<TAG:8023>")
            elif 0x20 <= b1 <= 0x7E:
                out.append(chr(b1))
            else:
                out.append(f"<TAG:80{b1:02X}>")
        elif b0 in (0x81, 0xC1) and 1 <= b1 <= len(mc.HIRA_81):
            out.append(mc.HIRA_81[b1 - 1])
            is_jp = True
        elif b0 in (0x82, 0xC2) and 1 <= b1 <= len(mc.KATA_84):
            out.append(mc.KATA_84[b1 - 1])
            is_jp = True
        elif (b0, b1) in mc.RESIDENT_PUNCT_DECODE:
            ch = mc.RESIDENT_PUNCT_DECODE[(b0, b1)]
            out.append(ch)
            if ch not in (".",):
                is_jp = True
        elif kanji_lo <= b0 <= kanji_hi and b1 >= 1:
            k_idx = (b0 - kanji_lo) * 255 + b1 - 1
            g = fon_raw[k_idx * 64 : (k_idx + 1) * 64]
            if len(g) == 64:
                h12 = hashlib.sha256(g).hexdigest()[:12]
                if h12 not in glyph_catalog:
                    glyph_catalog[h12] = base64.b64encode(g).decode("ascii")
                out.append(f"<G:{h12}>")
                is_jp = True
                has_kanji = True
            else:
                out.append(f"<BADG:{b0:02X}{b1:02X}>")
        else:
            if b0 in (0x83, 0x84, 0x85, 0xC3):
                is_jp = True
            out.append(f"<TAG:{b0:02X}{b1:02X}>")
        i += 2

    txt = "".join(out)
    # Compact button tags
    def _repl_btn(m: re.Match[str]) -> str:
        inner = m.group(1)
        inner = _TAG_ASCII_RE.sub(lambda mm: chr(int(mm.group(1), 16)), inner)
        if inner.isdigit():
            return f"<BTN:{inner}>"
        return m.group(0)

    txt = _BTN_RE.sub(_repl_btn, txt)
    # Clean remaining ruby/markup border <TAG:8023> if matching #<TAG:A07B>...<TAG:C07D>#
    txt = txt.replace("<TAG:8023>", "#")
    return txt, is_jp, has_kanji


def parse_sub4_exact(chunk: bytes) -> tuple[list[tuple[int, int, int, int, bytes]], bytes] | None:
    ssz = len(chunk)
    if ssz < 0x24:
        return None
    chunk_hdr_u32 = struct.unpack_from("<I", chunk, 0x10)[0]
    p = 0x14
    lines: list[tuple[int, int, int, int, bytes]] = []
    max_k = 0
    fon_data = b""

    while p + 0x10 <= ssz:
        l_start, l_dur, l_w2, l_lt = struct.unpack_from("<IIII", chunk, p)
        if max_k > 0 and l_start == max_k * 64 and p + 4 + l_start <= ssz:
            fon_data = chunk[p + 4 : p + 4 + l_start]
            break
        line_len = l_lt & 0xFFFF
        line_tag = (l_lt >> 16) & 0xFFFF
        if line_len < 0x14 or (line_len % 4) != 0 or p + line_len > ssz or line_tag > 0x20:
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
        lines.append((l_start, l_dur, l_w2, line_tag, chunk[t_start:j]))
        p += line_len
        if p >= ssz - 4 and max_k == 0:
            break

    if not lines:
        return None
    if max_k > 0 and len(fon_data) != max_k * 64:
        if 0x14 + chunk_hdr_u32 + 4 <= ssz:
            fl = struct.unpack_from("<I", chunk, 0x14 + chunk_hdr_u32)[0]
            if fl == max_k * 64 and 0x14 + chunk_hdr_u32 + 4 + fl <= ssz:
                fon_data = chunk[0x14 + chunk_hdr_u32 + 4 : 0x14 + chunk_hdr_u32 + 4 + fl]
    return lines, fon_data


def extract_all(cci_path: Path = DEFAULT_CCI, out_dir: Path = OUT_DIR) -> dict:
    glyph_catalog: dict[str, str] = {}
    unique_map: dict[str, dict] = {}
    norm_to_uid: dict[str, str] = {}
    occurrences: list[dict] = []
    uid_seq = 0

    def register_entry(
        norm_raw: str,
        has_kanji: bool,
        kind: str,
        container: str,
        loc_id: str,
        entry_id: int | str,
    ) -> None:
        nonlocal uid_seq
        if norm_raw in norm_to_uid:
            uid = norm_to_uid[norm_raw]
            rec = unique_map[uid]
            rec["count"] += 1
            if kind not in rec["kinds"]:
                rec["kinds"].append(kind)
            if len(rec["sources"]) < 8:
                src_tag = f"{container}:{loc_id}#{entry_id}"
                if src_tag not in rec["sources"]:
                    rec["sources"].append(src_tag)
        else:
            uid_seq += 1
            uid = f"U{uid_seq:05d}"
            norm_to_uid[norm_raw] = uid
            unique_map[uid] = {
                "uid": uid,
                "norm_raw": norm_raw,
                "has_kanji": has_kanji,
                "count": 1,
                "kinds": [kind],
                "sources": [f"{container}:{loc_id}#{entry_id}"],
            }
        occurrences.append(
            {
                "kind": kind,
                "container": container,
                "loc_id": loc_id,
                "entry_id": entry_id,
                "uid": uid,
            }
        )

    stats: dict[str, dict] = {}

    with cci_path.open("rb") as f:
        _, _, parts = i3d.parse_container_partitions(f, cci_path)
        info = i3d.parse_ncch_header(f, parts[0])
        _, files = i3d.parse_romfs_tree(f, info, None)
        fmap = {p: (o, s) for p, o, s in files}

        def rfile(p: str, start: int = 0, length: int | None = None) -> bytes:
            off, sz = fmap[p]
            ln = (sz - start) if length is None else min(length, sz - start)
            return i3d.read_section(f, info, info.romfs_off, 3, off + start, ln, None)

        # 1. All 169 stage .gcx files
        gcx_paths = sorted(p for p in fmap if p.endswith(".gcx"))
        s_files_nonempty = s_jp = 0
        for p in gcx_paths:
            data = rfile(p)
            p_ff = data.find(b"\xff\xff\xff\xff", 4, 0x2000)
            hb = p_ff + 4
            _, res_off, str_rel, _ = struct.unpack_from("<IIII", data, hb)
            if str_rel == res_off:
                continue
            s_files_nonempty += 1
            g = gt.parse_gcx(data)
            for idx, _, raw in gt.extract_str_entries(g):
                norm, is_jp, hk = normalize_raw_string(raw, g.fon_raw, 0x8C, 0x8F, glyph_catalog)
                if is_jp and norm.strip():
                    s_jp += 1
                    register_entry(norm, hk, "stage_gcx", p, "stage", idx)
        stats["stage_gcx"] = {
            "total_files": len(gcx_paths),
            "nonempty_files": s_files_nonempty,
            "jp_occurrences": s_jp,
        }
        print(f"[1/5 stage_gcx] files={len(gcx_paths)} nonempty={s_files_nonempty} jp={s_jp:,d} unique={len(unique_map):,d} glyphs={len(glyph_catalog):,d}", flush=True)

        # 2. All /codec.dat records
        cdat = rfile("/codec.dat")
        pos = 0
        c_recs = c_nonempty = c_jp = 0
        while pos + 16 <= len(cdat):
            if cdat[pos : pos + 4] == b"\x00\x00\x00\x00" and all(b == 0 for b in cdat[pos:]):
                break
            p_ff = cdat.find(b"\xff\xff\xff\xff", pos + 4, min(len(cdat), pos + 0x2000))
            if p_ff == -1:
                raise ValueError(f"/codec.dat parse error at 0x{pos:X}")
            hb = p_ff + 4
            blk_sz, res_off, str_rel, fon_rel = struct.unpack_from("<IIII", cdat, hb)
            tail_off = hb + blk_sz
            main_off = struct.unpack_from("<I", cdat, tail_off)[0]
            main_sz = struct.unpack_from("<I", cdat, tail_off + 4 + main_off)[0]
            exact_end = tail_off + 8 + main_off + main_sz
            c_recs += 1
            if str_rel > res_off and fon_rel > str_rel:
                c_nonempty += 1
                g = gt.parse_gcx(cdat[pos:exact_end])
                loc_hex = f"0x{pos:07X}"
                for idx, _, raw in gt.extract_str_entries(g):
                    norm, is_jp, hk = normalize_raw_string(raw, g.fon_raw, 0x8C, 0x8F, glyph_catalog)
                    if is_jp and norm.strip():
                        c_jp += 1
                        register_entry(norm, hk, "codec_dat", "/codec.dat", loc_hex, idx)
            pos = (exact_end + 15) & ~15
            while pos + 16 <= len(cdat) and cdat[pos : pos + 4] == b"\x00\x00\x00\x00":
                pos += 16
        stats["codec_dat"] = {
            "total_records": c_recs,
            "nonempty_records": c_nonempty,
            "jp_occurrences": c_jp,
        }
        print(f"[2/5 codec_dat] recs={c_recs} nonempty={c_nonempty} jp={c_jp:,d} unique={len(unique_map):,d} glyphs={len(glyph_catalog):,d}", flush=True)

        # 3-5. Subtitle containers (/movie.dat, /vox.dat, /demo.dat)
        for kind, rom_path in [
            ("movie_dat", "/movie.dat"),
            ("vox_dat", "/vox.dat"),
            ("demo_dat", "/demo.dat"),
        ]:
            _, total_sz = fmap[rom_path]
            seen_sub4_offs: set[int] = set()
            sub4_chunks = 0
            jp_lines = 0

            def handle_sub4(abs_off: int, chunk: bytes) -> None:
                nonlocal sub4_chunks, jp_lines
                if abs_off in seen_sub4_offs:
                    return
                res = parse_sub4_exact(chunk)
                if res is None:
                    return
                seen_sub4_offs.add(abs_off)
                sub4_chunks += 1
                lines, fon = res
                off_hex = f"0x{abs_off:08X}"
                for li, (_, _, _, _, raw) in enumerate(lines):
                    norm, is_jp, hk = normalize_raw_string(raw, fon, 0x90, 0x93, glyph_catalog)
                    if is_jp and norm.strip():
                        jp_lines += 1
                        register_entry(norm, hk, kind, rom_path, off_hex, li)

            # Primary stream walk (supports multi-channel cid e.g. 0x10002 in demo.dat)
            pos = 0
            while pos + 16 <= total_sz:
                cid, csz, w2, w3 = struct.unpack("<IIII", rfile(rom_path, pos, 16))
                cid_lo = cid & 0xFFFF
                if cid == 0x10 and csz in (0x10, 0x20, 0x30, 0x40):
                    pos += csz
                elif cid == 0xF0 and csz == 0x10:
                    pos = ((pos + 0x10) + 0x7FF) & ~0x7FF
                elif cid == 0x04 and 0x20 <= csz <= 0x40000 and pos + csz <= total_sz:
                    handle_sub4(pos, rfile(rom_path, pos, csz))
                    pos += csz
                elif cid_lo in (1, 2, 3, 5, 6, 7, 8, 9, 10, 11, 12, 16) and 0x10 <= csz <= 0x2000000 and pos + csz <= total_sz:
                    pos += csz
                else:
                    nxt = (pos + 0x800) & ~0x7FF
                    pos = nxt if nxt > pos else pos + 0x800

            # Brute-scan safety net for any non-standard stream layout inside the same .dat
            chunk_sz = 32 * 1024 * 1024
            overlap = 0x40000
            rpos = 0
            while rpos < total_sz:
                buf = rfile(rom_path, rpos, min(chunk_sz, total_sz - rpos))
                p = 0
                n = len(buf)
                while p + 0x30 <= n:
                    idx = buf.find(b"\x04\x00\x00\x00", p)
                    if idx == -1 or idx + 0x30 > n:
                        break
                    if (idx & 0xF) == 0:
                        abs_o = rpos + idx
                        if abs_o not in seen_sub4_offs:
                            sid, ssz, w2, w3 = struct.unpack_from("<IIII", buf, idx)
                            if 0x24 <= ssz <= 0x40000 and (ssz & 0xF) == 0 and idx + ssz <= n and w3 == 0:
                                handle_sub4(abs_o, buf[idx : idx + ssz])
                    p = idx + 4
                if rpos + len(buf) >= total_sz:
                    break
                rpos += chunk_sz - overlap

            stats[kind] = {
                "sub4_chunks": sub4_chunks,
                "jp_occurrences": jp_lines,
            }
            print(
                f"[{kind:9s}] sub4={sub4_chunks:,d} jp={jp_lines:,d} unique={len(unique_map):,d} glyphs={len(glyph_catalog):,d}",
                flush=True,
            )

    summary = {
        "total_occurrences": len(occurrences),
        "total_unique_norm": len(unique_map),
        "total_unique_glyphs": len(glyph_catalog),
        "containers": stats,
    }
    atomic_write_json(
        out_dir / "extracted_corpus.json",
        {
            "summary": summary,
            "glyph_catalog": glyph_catalog,
            "unique_strings": list(unique_map.values()),
        },
    )
    atomic_write_json(
        out_dir / "occurrences_index.json",
        {
            "summary": summary,
            "occurrences": occurrences,
        },
    )
    print("\n=== EXTRACTION COMPLETE ===")
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return summary


if __name__ == "__main__":
    extract_all()
