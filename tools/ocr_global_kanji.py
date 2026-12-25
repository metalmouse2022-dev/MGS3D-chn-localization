#!/usr/bin/env python3
"""Global 16x16 2bpp Kanji bitmap OCR & Unicode secondary deduplication for MGS3D.

1. Seeds known 64-byte Kanji hashes from verified codec_opening_jp.json records.
2. Renders remaining unmapped glyphs into crisp 3x-scaled 15x10 labeled grid PNGs (150 glyphs/sheet).
3. Runs concurrent Gemini Vision OCR (3 workers, atomic checkpoint after each sheet, up to 2 retry rounds).
4. Decodes extracted_corpus.json -> decoded_corpus.json with secondary Unicode deduplication.
"""

from __future__ import annotations

import base64
import concurrent.futures
import hashlib
import json
import os
import re
import sys
import threading
from pathlib import Path
from PIL import Image, ImageDraw

sys.path.insert(0, str(Path(__file__).resolve().parent))
import codec_tool as ct  # noqa: E402
import gcx_tool as gt  # noqa: E402
import gemini_translate as gm  # noqa: E402
import inspect_3ds as i3d  # noqa: E402

CORPUS_FILE = Path("work/full_loc/extracted_corpus.json")
OCR_MAP_FILE = Path("work/full_loc/kanji_ocr_map.json")
DECODED_FILE = Path("work/full_loc/decoded_corpus.json")
SHEETS_DIR = Path("work/full_loc/ocr_sheets")
OPENING_JP_FILE = Path("work/translations/codec_opening_jp.json")
DEFAULT_CCI = Path("Metal Gear Solid 3D - Snake Eater (Japan).cci")

_G_TAG_RE = re.compile(r"<G:([0-9a-f]{12})>")


def atomic_write_json(path: Path, obj: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def seed_from_opening_codecs(ocr_map: dict[str, str], glyph_catalog: dict[str, str]) -> int:
    """Recover exact 64B -> Kanji mappings from verified work/translations/codec_opening_jp.json."""
    if not OPENING_JP_FILE.is_file() or not DEFAULT_CCI.is_file():
        return 0
    opening_jp = json.loads(OPENING_JP_FILE.read_text(encoding="utf-8"))
    with DEFAULT_CCI.open("rb") as f:
        _, _, parts = i3d.parse_container_partitions(f, DEFAULT_CCI)
        info = i3d.parse_ncch_header(f, parts[0])
        _, files = i3d.parse_romfs_tree(f, info, None)
        fmap = {p: (o, s) for p, o, s in files}
        off, sz = fmap["/codec.dat"]
        cdat = i3d.read_section(f, info, info.romfs_off, 3, off, sz, None)

    added = 0
    for meta in ct.OPENING_CODECS:
        cid = meta["id"]
        info_rec = opening_jp.get(cid)
        if not info_rec:
            continue
        kmap: dict[str, str] = info_rec.get("kanji_map") or {}
        orig_rec = ct.extract_codec_record(cdat, meta["loc"])
        g = gt.parse_gcx(orig_rec)
        for k_str, ch in kmap.items():
            k_idx = int(k_str) - 1
            raw64 = g.fon_raw[k_idx * 64 : (k_idx + 1) * 64]
            if len(raw64) == 64 and isinstance(ch, str) and len(ch) >= 1:
                h12 = hashlib.sha256(raw64).hexdigest()[:12]
                if h12 in glyph_catalog and h12 not in ocr_map:
                    ocr_map[h12] = ch[0]
                    added += 1
    return added


def render_grid_sheet(items: list[tuple[str, bytes]], out_png: Path) -> None:
    """Render up to 150 16x16 2bpp bitmaps into a crisp 15x10 labeled PNG."""
    cols = 15
    rows = max(1, (len(items) + cols - 1) // cols)
    scale = 3
    cell_w = 16 * scale + 18  # 66
    cell_h = 16 * scale + 24  # 72
    pad = 10
    w = cols * cell_w + pad * 2
    h = rows * cell_h + pad * 2

    canvas = Image.new("RGB", (w, h), (10, 12, 16))
    draw = ImageDraw.Draw(canvas)
    palette = [(10, 12, 16), (95, 95, 95), (185, 185, 185), (255, 255, 255)]

    for idx, (_h12, raw64) in enumerate(items):
        r, c = divmod(idx, cols)
        x0 = pad + c * cell_w
        y0 = pad + r * cell_h
        draw.rectangle([x0, y0, x0 + cell_w - 4, y0 + cell_h - 4], outline=(55, 62, 74))
        draw.text((x0 + 4, y0 + 2), str(idx + 1), fill=(255, 224, 90))

        im = Image.new("RGB", (16, 16))
        px = im.load()
        for py in range(16):
            for bx in range(4):
                byte = raw64[py * 4 + bx]
                for sub in range(4):
                    px[bx * 4 + sub, py] = palette[(byte >> (6 - sub * 2)) & 3]
        im_big = im.resize((16 * scale, 16 * scale), Image.Resampling.NEAREST)
        canvas.paste(im_big, (x0 + 7, y0 + 18))

    out_png.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(out_png)


def run_ocr(batch_size: int = 150, workers: int = 3) -> None:
    corpus = json.loads(CORPUS_FILE.read_text(encoding="utf-8"))
    glyph_catalog: dict[str, str] = corpus["glyph_catalog"]
    all_hashes = sorted(glyph_catalog.keys())

    if OCR_MAP_FILE.is_file():
        ocr_map: dict[str, str] = json.loads(OCR_MAP_FILE.read_text(encoding="utf-8"))
    else:
        ocr_map = {}

    seeded = seed_from_opening_codecs(ocr_map, glyph_catalog)
    if seeded or not OCR_MAP_FILE.is_file():
        atomic_write_json(OCR_MAP_FILE, ocr_map)
    print(f"Loaded {len(all_hashes)} unique glyphs; seeded {seeded} (total mapped={len(ocr_map)})", flush=True)

    client = gm.GeminiClient(timeout=75)
    lock = threading.Lock()

    for round_idx in range(1, 4):
        missing = [h for h in all_hashes if h not in ocr_map or not ocr_map[h]]
        if not missing:
            print(f"All {len(all_hashes)} glyphs mapped cleanly!", flush=True)
            break

        # On retry round, use slightly smaller batch (100) for cleaner precision
        bs = batch_size if round_idx == 1 else min(90, len(missing))
        batches = [missing[i : i + bs] for i in range(0, len(missing), bs)]
        print(f"Round {round_idx}: OCRing {len(missing)} glyphs in {len(batches)} sheets ({workers} workers)...", flush=True)

        def process_sheet(sheet_num: int, hashes: list[str]) -> tuple[int, int, str]:
            items = [(h, base64.b64decode(glyph_catalog[h])) for h in hashes]
            png_path = SHEETS_DIR / f"r{round_idx}_sheet_{sheet_num:03d}.png"
            render_grid_sheet(items, png_path)
            res, model_used = client.ocr_kanji_sheet_grid(png_path, len(hashes))
            matched = 0
            with lock:
                for pos1, h in enumerate(hashes, start=1):
                    ch = res.get(pos1)
                    if ch:
                        ocr_map[h] = ch
                        matched += 1
                atomic_write_json(OCR_MAP_FILE, ocr_map)
            return sheet_num, matched, model_used

        with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as ex:
            futs = [ex.submit(process_sheet, idx, bh) for idx, bh in enumerate(batches, start=1)]
            for fut in concurrent.futures.as_completed(futs):
                snum, matched, model = fut.result()
                with lock:
                    mapped_now = len(ocr_map)
                print(
                    f"  r{round_idx} sheet {snum:02d}/{len(batches)}: matched={matched}, total={mapped_now}/{len(all_hashes)} ({model})",
                    flush=True,
                )

    still_missing = [h for h in all_hashes if h not in ocr_map or not ocr_map[h]]
    if still_missing:
        raise RuntimeError(f"OCR finished with {len(still_missing)} unmapped glyphs: {still_missing[:10]}")

    # Produce decoded_corpus.json with secondary Unicode deduplication
    canonical_map: dict[str, dict] = {}
    cid_seq = 0
    for rec in corpus["unique_strings"]:
        norm = rec["norm_raw"]
        decoded = _G_TAG_RE.sub(lambda m: ocr_map[m.group(1)], norm)
        assert "<G:" not in decoded, f"Unresolved <G:> in {rec['uid']}"
        if decoded in canonical_map:
            c = canonical_map[decoded]
            c["uids"].append(rec["uid"])
            c["count"] += rec["count"]
            for k in rec["kinds"]:
                if k not in c["kinds"]:
                    c["kinds"].append(k)
            for s in rec["sources"]:
                if len(c["sources"]) < 10 and s not in c["sources"]:
                    c["sources"].append(s)
        else:
            cid_seq += 1
            canonical_map[decoded] = {
                "cid": f"C{cid_seq:05d}",
                "jp": decoded,
                "uids": [rec["uid"]],
                "count": rec["count"],
                "kinds": list(rec["kinds"]),
                "sources": list(rec["sources"]),
            }

    decoded_summary = {
        "total_glyphs_mapped": len(ocr_map),
        "total_unique_norm": len(corpus["unique_strings"]),
        "total_canonical_jp": len(canonical_map),
        "api_stats": client.stats,
        "api_models": client.model_counts,
    }
    atomic_write_json(
        DECODED_FILE,
        {
            "summary": decoded_summary,
            "items": list(canonical_map.values()),
        },
    )
    print("\n=== GLOBAL KANJI OCR & SECONDARY DEDUP COMPLETE ===")
    print(json.dumps(decoded_summary, ensure_ascii=False, indent=2), flush=True)


if __name__ == "__main__":
    run_ocr()
