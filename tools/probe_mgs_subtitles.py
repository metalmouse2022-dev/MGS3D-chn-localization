#!/usr/bin/env python3
"""Read-only streaming analyzer for MGS3D subtitle streams (vox.dat / demo.dat / movie.dat)
and codec/table indices without unpacking multi-hundred-MB containers to SSD.
"""

from __future__ import annotations

import argparse
import re
import struct
import sys
from pathlib import Path
from PIL import Image, ImageDraw

sys.path.insert(0, str(Path(__file__).resolve().parent))
import inspect_3ds as m  # noqa: E402


def parse_subtitle_subchunk(chunk: bytes) -> dict | None:
    """Parse a 0x00000004 MGS3 subtitle sub-chunk containing 1..N timed lines and inline 2bpp kanji."""
    if len(chunk) < 0x30:
        return None
    sub_id, sub_sz, w2, w3 = struct.unpack_from("<IIII", chunk, 0)
    if sub_id != 4 or w2 != 0 or w3 != 0 or sub_sz > len(chunk):
        return None

    # At +0x10 there is one 4-byte chunk header field (e.g. start/offset),
    # followed by 1..N line records of [u32 start, u32 dur, u32 0, u16 len, u16 tag, text..., NUL, pad4],
    # followed by [u32 glyph_bytes, ...] when kanji_count > 0.
    pos = 0x14
    lines_info: list[dict] = []
    max_kanji_idx = 0
    while pos + 0x10 <= sub_sz:
        w0, w1, w2_z, w3_lt = struct.unpack_from("<IIII", chunk, pos)
        if max_kanji_idx > 0 and w0 == max_kanji_idx * 64 and pos + 4 + w0 <= sub_sz:
            glyph_bytes = w0
            glyph_start = pos + 4
            if sub_sz - (glyph_start + glyph_bytes) >= 4 and w1 == 0:
                glyph_start += 4
            return {
                "sub_sz": sub_sz,
                "lines": lines_info,
                "kanji_count": max_kanji_idx,
                "glyph_bytes": glyph_bytes,
                "glyph_start": glyph_start,
                "tail_pad": sub_sz - (glyph_start + glyph_bytes),
            }
        line_len = w3_lt & 0xFFFF
        line_tag = (w3_lt >> 16) & 0xFFFF
        if w2_z == 0 and 4 <= line_len <= sub_sz - pos and line_tag in (0, 7):
            text_start = pos + 0x10
            j = text_start
            while j < sub_sz:
                b0 = chunk[j]
                if b0 == 0:
                    break
                if b0 >= 0x80 and j + 1 < sub_sz:
                    if b0 == 0x90:
                        max_kanji_idx = max(max_kanji_idx, chunk[j + 1])
                    j += 2
                else:
                    j += 1
            text_bytes = chunk[text_start:j]
            lines_info.append(
                {
                    "start": w0,
                    "dur": w1,
                    "hdr_len": line_len,
                    "tag": line_tag,
                    "text_hex": text_bytes.hex(),
                }
            )
            pos = ((j + 1) + 3) & ~3
            if pos >= sub_sz - 4 and max_kanji_idx == 0:
                return {
                    "sub_sz": sub_sz,
                    "lines": lines_info,
                    "kanji_count": 0,
                    "glyph_bytes": 0,
                    "glyph_start": pos,
                    "tail_pad": sub_sz - pos,
                }
        else:
            break
    return None


def scan_subtitle_chunks(buf: bytes, label: str, max_hits: int = 20) -> list[dict]:
    hits: list[dict] = []
    pos = 0
    n = len(buf)
    while pos + 0x40 < n and len(hits) < max_hits:
        idx = buf.find(b"\x04\x00\x00\x00", pos)
        if idx == -1 or idx + 0x40 > n:
            break
        if idx % 16 == 0:
            sub_id, sub_sz, w2, w3 = struct.unpack_from("<IIII", buf, idx)
            if sub_id == 4 and 0x40 <= sub_sz <= 0x8000 and w2 == 0 and w3 == 0 and idx + sub_sz <= n:
                parsed = parse_subtitle_subchunk(buf[idx : idx + sub_sz])
                if parsed is not None and parsed["lines"]:
                    parsed["source"] = label
                    parsed["offset"] = idx
                    hits.append(parsed)
                    pos = idx + sub_sz
                    continue
        pos = idx + 4
    return hits


def render_inline_glyphs(glyph_sources: list[tuple[str, bytes]], out_png: Path, width: int = 16, height: int = 16) -> None:
    scale = 3
    cols = 8
    pad = 12
    cell_w = width * scale + 28
    cell_h = height * scale + 28
    total = len(glyph_sources)
    rows = max(1, (total + cols - 1) // cols)
    canvas = Image.new("RGBA", (cols * cell_w + pad * 2, rows * cell_h + pad * 2), (24, 28, 34, 255))
    draw = ImageDraw.Draw(canvas)
    palette = [(20, 22, 26, 255), (105, 112, 125, 255), (185, 192, 205, 255), (255, 255, 255, 255)]

    for i, (label, raw) in enumerate(glyph_sources):
        r, c = i // cols, i % cols
        x0 = pad + c * cell_w
        y0 = pad + r * cell_h
        draw.rectangle([x0, y0, x0 + cell_w - 6, y0 + cell_h - 6], outline=(68, 74, 84, 255))
        draw.text((x0 + 4, y0 + 2), label, fill=(195, 210, 230, 255))
        im = Image.new("RGBA", (width, height))
        px = im.load()
        row_bytes = width // 4
        for py in range(height):
            for bx in range(row_bytes):
                byte = raw[py * row_bytes + bx] if (py * row_bytes + bx) < len(raw) else 0
                for sub in range(4):
                    val = (byte >> (6 - sub * 2)) & 3
                    px[bx * 4 + sub, py] = palette[val]
        im_big = im.resize((width * scale, height * scale), Image.Resampling.NEAREST)
        canvas.alpha_composite(im_big, (x0 + 8, y0 + 18))

    out_png.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(out_png)


def main() -> int:
    ap = argparse.ArgumentParser(description="Stream-probe MGS3D subtitles & inline kanji glyphs")
    ap.add_argument("cia_path", help="Path to MGS3D .cia/.cci")
    ap.add_argument("--out-report", required=True)
    ap.add_argument("--out-glyphs", required=True)
    args = ap.parse_args()

    keys, _ = m.load_aes_keys(None)
    cia = Path(args.cia_path)
    lines: list[str] = []
    glyph_samples: list[tuple[str, bytes]] = []

    with cia.open("rb") as f:
        _, _, parts = m.parse_container_partitions(f, cia)
        info = m.parse_ncch_header(f, parts[0])
        pk, sk, missing = m.resolve_section_keys(info, keys)
        if missing:
            raise RuntimeError(f"Cannot decrypt {cia}: {missing}")
        _, files = m.parse_romfs_tree(f, info, sk)
        fmap = {p: (off, sz) for p, off, sz in files}

        def read_rom(path: str, start: int = 0, length: int | None = None) -> bytes:
            off, sz = fmap[path]
            ln = (sz - start) if length is None else min(length, sz - start)
            return m.read_section(f, info, info.romfs_off, 3, off + start, ln, sk)

        for tbl in ("/sound/table/sddemotable.txt", "/sound/table/sdvoxtable.txt"):
            txt = read_rom(tbl).decode("ascii", "replace")
            rows = [ln.strip() for ln in txt.splitlines() if ln.strip()]
            lines.append(f"=== {tbl} (lines={len(rows)}) ===")
            lines.extend("  " + r for r in rows[:20])

        for path, cap in [("/movie.dat", None), ("/vox.dat", 8 * 1024 * 1024), ("/demo.dat", 12 * 1024 * 1024)]:
            buf = read_rom(path, 0, cap)
            hits = scan_subtitle_chunks(buf, path, max_hits=20)
            lines.append(f"\n=== {path} (scanned {len(buf)} bytes, hits={len(hits)}) ===")
            for idx, h in enumerate(hits):
                lines.append(
                    f"  [{idx:02d}] @0x{h['offset']:X} sub_sz=0x{h['sub_sz']:X} "
                    f"lines={len(h['lines'])} kanji={h['kanji_count']} "
                    f"glyph_bytes={h['glyph_bytes']} glyph_start=+0x{h['glyph_start']:X} tail_pad={h['tail_pad']}"
                )
                for li, ln in enumerate(h["lines"][:4]):
                    lines.append(
                        f"       line[{li}] start={ln['start']} dur={ln['dur']} tag=0x{ln['tag']:X} text={ln['text_hex']}"
                    )
                if h["kanji_count"] > 0 and len(glyph_samples) < 24:
                    g_abs = h["offset"] + h["glyph_start"]
                    for gi in range(min(h["kanji_count"], 24 - len(glyph_samples))):
                        g_raw = buf[g_abs + gi * 64 : g_abs + (gi + 1) * 64]
                        glyph_samples.append((f"{Path(path).stem}#0x{gi+1:02X}", g_raw))

        cd = read_rom("/codec.dat", 0, 256 * 1024)
        offs = [i for i in range(0, len(cd), 16) if cd[i : i + 4] == b"\xed\x73\xe3\x4e"]
        lines.append(f"\n=== /codec.dat first 256KB GCX records ({len(offs)}) ===")
        for idx in range(min(15, len(offs) - 1)):
            rec = cd[offs[idx] : offs[idx + 1]]
            asc = [x.decode("ascii") for x in re.findall(rb"[A-Za-z0-9_ :.@/-]{5,}", rec)]
            lines.append(f"  [{idx:02d}] @0x{offs[idx]:05X} len={len(rec):6d} ascii={asc[:6]}")

    out_report = Path(args.out_report)
    out_report.parent.mkdir(parents=True, exist_ok=True)
    out_report.write_text("\n".join(lines), encoding="utf-8")
    render_inline_glyphs(glyph_samples, Path(args.out_glyphs))
    print(f"Wrote subtitle report -> {out_report} and {len(glyph_samples)} glyph(s) -> {args.out_glyphs}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
