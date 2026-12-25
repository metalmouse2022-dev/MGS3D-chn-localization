#!/usr/bin/env python3
"""Seed Translation Memory (TM) & concurrently batch-translate MGS3D full-game corpus.

Features:
  - Seeds already-verified Simplified Chinese translations from v0.1/v0.2-alpha:
      * stage/title/scenerio.gcx (TITLE_TRANSLATIONS)
      * stage/v001a/scenerio.gcx (V001A_EXTRA_TRANSLATIONS)
      * movie.dat mv[00] (MOVIE0_TRANSLATIONS)
      * All 7 opening codec calls (work/translations/codec_opening_cn.json)
  - Groups pending items by container & source locality so dialogue context stays together.
  - Translates using GeminiClient (4 concurrent workers, 65 items/batch, automatic fallback
    across gemini-4-hydrogen -> gemini-3.5-flash-lite -> gemini-3.1-flash-lite, max 485/model).
  - Automatically retries any missing IDs in smaller chunks and saves TM atomically after each batch.
"""

from __future__ import annotations

import concurrent.futures
import json
import os
import re
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
try:
    import build_test_patch as btp  # noqa: E402
except ImportError:
    btp = None
import codec_tool as ct  # noqa: E402
import extract_full_corpus as efc  # noqa: E402
import gcx_tool as gt  # noqa: E402
import gemini_translate as gm  # noqa: E402
import inspect_3ds as i3d  # noqa: E402
import movie_sub_tool as mst  # noqa: E402

DECODED_FILE = Path("work/full_loc/decoded_corpus.json")
OCR_MAP_FILE = Path("work/full_loc/kanji_ocr_map.json")
TM_FILE = Path("work/full_loc/translation_memory.json")
PROGRESS_FILE = Path("work/full_loc/translate_progress.json")
GLOSSARY_FILE = Path("work/translations/glossary.json")
OPENING_CN_FILE = Path("work/translations/codec_opening_cn.json")
DEFAULT_CCI = Path("Metal Gear Solid 3D - Snake Eater (Japan).cci")

_G_TAG_RE = re.compile(r"<G:([0-9a-f]{12})>")
_BTN_NORM_RE = re.compile(r"<TAG:8023A07BA31E((?:80[0-9A-F]{2})+)C07D8023>")


def atomic_write_json(path: Path, obj: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")
    for attempt in range(8):
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            if attempt == 7:
                raise
            time.sleep(0.05)


def normalize_seed_cn(text: str) -> str:
    def _repl_btn(m: re.Match[str]) -> str:
        hx = m.group(1)
        digits = "".join(chr(int(hx[i + 2 : i + 4], 16)) for i in range(0, len(hx), 4))
        return f"<BTN:{digits}>"

    out = _BTN_NORM_RE.sub(_repl_btn, text)
    # Match extract_full_corpus normalization for 0x8023 -> '#'
    out = out.replace("<TAG:8023>", "#")
    return out


def decode_bytes_to_canonical(raw: bytes, fon_raw: bytes, lo: int, hi: int, ocr_map: dict[str, str]) -> str:
    dummy_cat: dict[str, str] = {}
    norm, _, _ = efc.normalize_raw_string(raw, fon_raw, lo, hi, dummy_cat)
    return _G_TAG_RE.sub(lambda m: ocr_map.get(m.group(1), m.group(0)), norm)


def seed_verified_translations(
    tm: dict[str, dict],
    ocr_map: dict[str, str],
    valid_cjp: set[str],
) -> int:
    if not DEFAULT_CCI.is_file():
        return 0
    added = 0
    with DEFAULT_CCI.open("rb") as f:
        _, _, parts = i3d.parse_container_partitions(f, DEFAULT_CCI)
        info = i3d.parse_ncch_header(f, parts[0])
        _, files = i3d.parse_romfs_tree(f, info, None)
        fmap = {p: (o, s) for p, o, s in files}

        def rfile(p: str) -> bytes:
            off, sz = fmap[p]
            return i3d.read_section(f, info, info.romfs_off, 3, off, sz, None)

        def reg(jp_key: str, cn_val: str, src: str) -> None:
            nonlocal added
            cn_clean = normalize_seed_cn(cn_val)
            if jp_key in valid_cjp and jp_key not in tm:
                tm[jp_key] = {"cn": cn_clean, "status": "seed_verified", "model": "seed", "source": src}
                added += 1

        # 1. title/scenerio.gcx (covers shared UI/save/difficulty/area names across stages including v001a)
        if btp is not None:
            g_title = gt.parse_gcx(rfile("/stage/title/scenerio.gcx"))
            t_ents = {idx: raw for idx, _, raw in gt.extract_str_entries(g_title)}
            for idx, cn_val in btp.TITLE_TRANSLATIONS.items():
                if idx in t_ents:
                    jp_key = decode_bytes_to_canonical(t_ents[idx], g_title.fon_raw, 0x8C, 0x8F, ocr_map)
                    reg(jp_key, cn_val, "v0.1:title")

            # 2. movie[0]
            _, mv_chunks, _, _ = mst.parse_movie_stream(rfile("/movie.dat"), 0)
            for (ci, li), cn_val in btp.MOVIE0_TRANSLATIONS.items():
                if ci < len(mv_chunks) and li < len(mv_chunks[ci].lines):
                    ch = mv_chunks[ci]
                    jp_key = decode_bytes_to_canonical(ch.lines[li].text_raw, ch.fon_data, 0x90, 0x93, ocr_map)
                    reg(jp_key, cn_val, "v0.1:movie0")

        # 4. Opening 7 codecs
        if OPENING_CN_FILE.is_file():
            cdat = rfile("/codec.dat")
            opening_cn = json.loads(OPENING_CN_FILE.read_text(encoding="utf-8"))
            for meta in ct.OPENING_CODECS:
                cid = meta["id"]
                rec = ct.extract_codec_record(cdat, meta["loc"])
                g_rec = gt.parse_gcx(rec)
                c_ents = {idx: raw for idx, _, raw in gt.extract_str_entries(g_rec)}
                tr_map = (opening_cn.get(cid) or {}).get("translations") or {}
                for k_str, cn_val in tr_map.items():
                    idx = int(k_str)
                    if idx in c_ents:
                        jp_key = decode_bytes_to_canonical(c_ents[idx], g_rec.fon_raw, 0x8C, 0x8F, ocr_map)
                        reg(jp_key, cn_val, f"v0.2:{cid}")
    return added


def sort_key(item: dict) -> tuple[int, str, str]:
    kind_order = {"stage_gcx": 0, "movie_dat": 1, "demo_dat": 2, "vox_dat": 3, "codec_dat": 4}
    k = item["kinds"][0] if item["kinds"] else "codec_dat"
    src = item["sources"][0] if item["sources"] else ""
    return (kind_order.get(k, 9), src, item["cid"])


def main() -> int:
    decoded = json.loads(DECODED_FILE.read_text(encoding="utf-8"))
    ocr_map = json.loads(OCR_MAP_FILE.read_text(encoding="utf-8"))
    glossary_data = json.loads(GLOSSARY_FILE.read_text(encoding="utf-8"))
    glossary_terms: dict[str, str] = glossary_data.get("terms") or {}
    english_kept: list[str] = glossary_data.get("english_kept") or []

    items_all: list[dict] = decoded["items"]
    valid_cjp = {it["jp"] for it in items_all}

    if TM_FILE.is_file():
        tm: dict[str, dict] = json.loads(TM_FILE.read_text(encoding="utf-8"))
    else:
        tm = {}

    seeded = seed_verified_translations(tm, ocr_map, valid_cjp)
    if seeded or not TM_FILE.is_file():
        atomic_write_json(TM_FILE, tm)

    pending = [it for it in items_all if it["jp"] not in tm or not (tm[it["jp"]].get("cn") or "").strip()]
    pending.sort(key=sort_key)

    print(
        f"Total canonical JP={len(items_all):,d} | Seeded/Cached={len(items_all) - len(pending):,d} "
        f"(+{seeded} newly seeded) | Pending={len(pending):,d}",
        flush=True,
    )
    if not pending:
        print("Nothing pending to translate!")
        return 0

    batch_size = 65
    batches = [pending[i : i + batch_size] for i in range(0, len(pending), batch_size)]
    client = gm.GeminiClient(timeout=90, max_per_model=485)
    lock = threading.Lock()
    completed_batches = 0
    total_batches = len(batches)

    def translate_slice(slice_items: list[dict], ctx: str) -> None:
        """Translate a list of items, automatically retrying missing IDs in smaller chunks."""
        payload = [
            {
                "id": it["cid"],
                "ctx": f"{it['kinds'][0]}|{it['sources'][0].split('#')[0]}",
                "jp": it["jp"],
            }
            for it in slice_items
        ]
        by_cid = {it["cid"]: it for it in slice_items}

        for attempt in range(2):
            try:
                res_map, model_used = client.translate_corpus_batch(
                    payload, glossary_terms, english_kept, ctx
                )
            except gm.ApiUnavailableError:
                raise
            except Exception as e:
                print(f"  [WARN] batch ({len(slice_items)} items) attempt {attempt+1} err: {e}", flush=True)
                time.sleep(2.0)
                continue

            missing_items: list[dict] = []
            with lock:
                for it in slice_items:
                    cn = (res_map.get(it["cid"]) or "").strip()
                    if cn:
                        tm[it["jp"]] = {
                            "cn": cn,
                            "status": "api_draft",
                            "model": model_used,
                            "category": it["kinds"][0],
                        }
                    else:
                        missing_items.append(it)
                atomic_write_json(TM_FILE, tm)

            if not missing_items:
                return
            payload = [
                {
                    "id": it["cid"],
                    "ctx": f"{it['kinds'][0]}|{it['sources'][0].split('#')[0]}",
                    "jp": it["jp"],
                }
                for it in missing_items
            ]
            slice_items = missing_items

        # Fallback: split remaining missing items into chunks of 16
        if slice_items:
            for j in range(0, len(slice_items), 16):
                sub = slice_items[j : j + 16]
                sub_payload = [
                    {
                        "id": it["cid"],
                        "ctx": f"{it['kinds'][0]}|{it['sources'][0].split('#')[0]}",
                        "jp": it["jp"],
                    }
                    for it in sub
                ]
                res_map, model_used = client.translate_corpus_batch(
                    sub_payload, glossary_terms, english_kept, ctx + " (retry)"
                )
                with lock:
                    for it in sub:
                        cn = (res_map.get(it["cid"]) or "").strip()
                        if cn:
                            tm[it["jp"]] = {
                                "cn": cn,
                                "status": "api_draft",
                                "model": model_used,
                                "category": it["kinds"][0],
                            }
                    atomic_write_json(TM_FILE, tm)

    def run_batch(b_idx: int, batch: list[dict]) -> tuple[int, int, str]:
        kinds = sorted({k for it in batch for k in it["kinds"]})
        src_hint = batch[0]["sources"][0] if batch[0]["sources"] else ""
        ctx = f"kinds={','.join(kinds)}, sample_src={src_hint}"
        while True:
            try:
                translate_slice(batch, ctx)
                break
            except gm.ApiUnavailableError as e:
                print(f"[PAUSED] {e}; sleeping 300s before probing recovery...", flush=True)
                time.sleep(300)
                with lock:
                    client.consecutive_failures = 0
        with lock:
            done_cnt = sum(1 for it in items_all if it["jp"] in tm and (tm[it["jp"]].get("cn") or "").strip())
            atomic_write_json(
                PROGRESS_FILE,
                {
                    "total_canonical": len(items_all),
                    "translated": done_cnt,
                    "percent": round(100.0 * done_cnt / len(items_all), 2),
                    "api_stats": client.stats,
                    "api_models": client.model_counts,
                },
            )
            return b_idx, done_cnt, ",".join(f"{m}:{c}" for m, c in client.model_counts.items() if c > 0)

    print(f"Dispatching {total_batches} batches (batch_size={batch_size}, workers=4)...", flush=True)
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as ex:
        futs = [ex.submit(run_batch, i, b) for i, b in enumerate(batches, start=1)]
        for fut in concurrent.futures.as_completed(futs):
            b_idx, done_cnt, model_str = fut.result()
            completed_batches += 1
            if completed_batches % 10 == 0 or completed_batches == total_batches:
                print(
                    f"  Progress: {completed_batches:3d}/{total_batches} batches | "
                    f"{done_cnt:,d}/{len(items_all):,d} ({100.0*done_cnt/len(items_all):.1f}%) | models=[{model_str}]",
                    flush=True,
                )

    final_missing = [it["cid"] for it in items_all if it["jp"] not in tm or not (tm[it["jp"]].get("cn") or "").strip()]
    print(f"\n=== BATCH TRANSLATION FINISHED: missing={len(final_missing)} ===", flush=True)
    if final_missing:
        print("Sample missing CIDs:", final_missing[:20], flush=True)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
