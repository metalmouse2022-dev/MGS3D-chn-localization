#!/usr/bin/env python3
"""MGS3D Japanese/Chinese text codec and 16x16 2bpp glyph renderer.

Font policy (per project rules):
- Render height <= 12px: Fusion-Pixel (12px / 10px)
- Render height > 12px (including 16x16 2bpp inline glyphs): HarmonyOS_Sans_SC_Medium.ttf
"""

from __future__ import annotations

import os
import re
import struct
from pathlib import Path
from PIL import Image, ImageDraw, ImageFont

FONT_DIR = Path(os.environ.get("MGS3D_FONT_DIR", "assets/fonts"))
PIXEL_FONT_12 = FONT_DIR / "Fusion-Pixel_12px.ttf"
PIXEL_FONT_10 = FONT_DIR / "Fusion-Pixel_10px.ttf"
HARMONY_MEDIUM = FONT_DIR / "HarmonyOS_Sans_SC_Medium.ttf"
HARMONY_REGULAR = FONT_DIR / "HarmonyOS_Sans_SC_Regular.ttf"
HARMONY_BOLD = FONT_DIR / "HarmonyOS_Sans_SC_Bold.ttf"

# Verified MGS3D resident Kana tables (skips obsolete ゐ/ゑ and ヰ/ヱ)
HIRA_81 = "ぁあぃいぅうぇえぉおかがきぎくぐけげこごさざしじすずせぜそぞただちぢっつづてでとどなにぬねのはばぱひびぴふぶぷへべぺほぼぽまみむめもゃやゅゆょよらりるれろゎわをん"
KATA_84 = "ァアィイゥウェエォオカガキギクグケゲコゴサザシジスズセゼソゾタダチヂッツヅテデトドナニヌネノハバパヒビピフブプヘベペホボポマミムメモャヤュユョヨラリルレロヮワヲンヴヵヶ"

RESIDENT_PUNCT_DECODE: dict[tuple[int, int], str] = {
    (0x83, 0x01): "　",
    (0x83, 0x02): "・",
    (0x83, 0x04): "、",
    (0x83, 0x05): "。",
    (0x83, 0x0A): "「",
    (0x83, 0x0B): "」",
    (0x83, 0x12): "ー",
    (0x83, 0x14): "？",
    (0x83, 0x15): "！",
    (0x83, 0x17): "（",
    (0x83, 0x18): "）",
    (0xA3, 0x17): "「",
    (0xA3, 0x1B): "【",
    (0xC3, 0x06): "！",
    (0xC3, 0x07): "…",
    (0xC3, 0x08): "、",
    (0xC3, 0x09): "。",
    (0xC3, 0x0B): "」",
    (0xC3, 0x0F): "】",
    (0xC0, 0x2E): ".",
}

RESIDENT_PUNCT_ENCODE: dict[str, bytes] = {
    "　": b"\x83\x01",
    "・": b"\x83\x02",
    "ー": b"\x83\x12",
    # "？" intentionally omitted so Chinese full-width '？' renders as HarmonyOS glyph
    "！": b"\xc3\x06",
    "…": b"\xc3\x07",
    "、": b"\xc3\x08",
    "。": b"\xc3\x09",
    "「": b"\xa3\x17",
    "」": b"\xc3\x0b",
    "【": b"\xa3\x1b",
    "】": b"\xc3\x0f",
}

_FONT_CACHE: dict[tuple[str, int], ImageFont.FreeTypeFont] = {}


def get_font(path: Path, size: int) -> ImageFont.FreeTypeFont:
    key = (str(path), size)
    if key not in _FONT_CACHE:
        _FONT_CACHE[key] = ImageFont.truetype(str(path), size)
    return _FONT_CACHE[key]


def decode_mgs3_bytes(raw: bytes, base_hi: int = 0x8C) -> str:
    """Decode MGS3D byte string into readable Japanese/ASCII + [K#] / <XXYY> markers."""
    out: list[str] = []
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
            out.append(f"<{b0:02X}>")
            break
        b1 = raw[i + 1]
        if b0 == 0x80:
            if b1 == 0x7C:
                out.append("|")
            elif 0x20 <= b1 <= 0x7E:
                out.append(chr(b1))
            else:
                out.append(f"<80{b1:02X}>")
        elif b0 in (0x81, 0xC1) and 1 <= b1 <= len(HIRA_81):
            out.append(HIRA_81[b1 - 1])
        elif b0 in (0x82, 0xC2) and 1 <= b1 <= len(KATA_84):
            out.append(KATA_84[b1 - 1])
        elif (b0, b1) in RESIDENT_PUNCT_DECODE:
            out.append(RESIDENT_PUNCT_DECODE[(b0, b1)])
        elif base_hi <= b0 <= base_hi + 3 and b1 >= 1:
            k_idx = (b0 - base_hi) * 255 + b1
            out.append(f"[K{k_idx}]")
        elif base_hi == 0x8C and 0x94 <= b0 <= 0x97 and b1 >= 1:
            k_idx = 1020 + (b0 - 0x94) * 255 + b1
            out.append(f"[K{k_idx}]")
        else:
            out.append(f"<{b0:02X}{b1:02X}>")
        i += 2
    return "".join(out)


def render_16x16_2bpp_char(ch: str, font_path: Path = HARMONY_MEDIUM, size: int = 14) -> bytes:
    """Render a single 16x16 2bpp glyph using HarmonyOS Sans SC (>12px rule) on a fixed shared baseline."""
    font = get_font(font_path, size)
    adv = font.getlength(ch)
    ox = int(round((16.0 - adv) / 2.0))
    tmp = Image.new("L", (24, 24), 0)
    draw = ImageDraw.Draw(tmp)
    draw.text((4 + ox, 4), ch, fill=255, font=font)
    bb = tmp.getbbox()
    if bb is None:
        canvas = Image.new("L", (16, 16), 0)
    else:
        x0, y0, x1, y1 = bb[0] - 4, bb[1] - 4, bb[2] - 4, bb[3] - 4
        if 0 <= x0 and x1 <= 16 and 0 <= y0 and y1 <= 16:
            canvas = tmp.crop((4, 4, 20, 20))
        else:
            # Rare fallback clamp only if an unseen glyph overflows 16x16
            crop = tmp.crop(bb)
            cw, ch_h = crop.size
            if cw > 16 or ch_h > 16:
                crop = crop.resize((min(16, cw), min(16, ch_h)), Image.Resampling.LANCZOS)
                cw, ch_h = crop.size
            dx = max(0, min(16 - cw, x0))
            dy = max(0, min(16 - ch_h, y0))
            canvas = Image.new("L", (16, 16), 0)
            canvas.paste(crop, (dx, dy))

    px = canvas.load()
    out = bytearray(64)
    for y in range(16):
        for bx in range(4):
            byte_val = 0
            for sub in range(4):
                v = px[bx * 4 + sub, y]
                q = 0 if v < 48 else 1 if v < 116 else 2 if v < 184 else 3
                byte_val |= q << (6 - sub * 2)
            out[y * 4 + bx] = byte_val
    return bytes(out)


class InlineGlyphPool:
    """Assigns sequential 2-byte inline kanji codes (skipping lo == 0x00) and builds 64B/glyph FON data."""

    def __init__(
        self,
        base_hi: int = 0x8C,
        font_path: Path = HARMONY_MEDIUM,
        font_size: int = 14,
        initial_glyphs: list[bytes] | None = None,
        reclaim_slots: list[int] | None = None,
    ):
        self.base_hi = base_hi
        self.font_path = font_path
        self.font_size = font_size
        self.char_to_index: dict[str, int] = {}
        self.glyphs: list[bytes] = list(initial_glyphs) if initial_glyphs else []  # 1-based index i at glyphs[i-1]
        self._reclaim_slots: list[int] = list(reclaim_slots) if reclaim_slots else []

    def add_raw_glyph(self, glyph_64: bytes) -> int:
        assert len(glyph_64) == 64
        self.glyphs.append(glyph_64)
        return len(self.glyphs)

    def get_index(self, ch: str) -> int:
        if ch in self.char_to_index:
            return self.char_to_index[ch]
        raw = render_16x16_2bpp_char(ch, self.font_path, self.font_size)
        if self._reclaim_slots:
            idx = self._reclaim_slots.pop(0)
            self.glyphs[idx - 1] = raw
        else:
            self.glyphs.append(raw)
            idx = len(self.glyphs)
        self.char_to_index[ch] = idx
        return idx

    def index_to_bytes(self, idx: int) -> bytes:
        # Verified in MGS3D .code @0x0010A894..0x0010A8A8 & @0x0015E63C:
        # - GCX (base_hi == 0x8C) maps slot 2 (0x8C..0x8F, 1..1020) and slot 4 (0x94..0x97, 1021..2040).
        # - Subtitles (base_hi == 0x90) map slot 3 (0x90..0x93, 1..1020).
        if self.base_hi == 0x8C:
            if not 1 <= idx <= 2040:
                raise ValueError(f"GCX glyph index out of native range (1..2040): {idx}")
            bank, within = divmod(idx - 1, 1020)
            page, low = divmod(within, 255)
            return (0x8C00 + bank * 0x800 + page * 256 + low + 1).to_bytes(2, "big")
        if not 1 <= idx <= 1020:
            raise ValueError(f"Subtitle glyph index out of native range (1..1020): {idx}")
        idx0 = idx - 1
        hi = self.base_hi + (idx0 // 255)
        lo = (idx0 % 255) + 1
        return bytes((hi, lo))

    def get_code(self, ch: str) -> bytes:
        return self.index_to_bytes(self.get_index(ch))

    def to_bytes(self) -> bytes:
        return b"".join(self.glyphs)


_BTN_PLACEHOLDER_RE = re.compile(r"<BTN:([0-9A-Za-z]+)>")
_FREQ_DOT_RE = re.compile(r"\b(14\d)\.(\d{2})\b")


def prepare_markup_for_encode(text: str, *, is_subtitle: bool = False) -> str:
    """Convert canonical TM placeholders (<BTN:N>, 140.85, subtitle '\\n') into MGS3 encoder tags."""
    def _repl_btn(m: re.Match[str]) -> str:
        hx = "".join(f"80{ord(c):02X}" for c in m.group(1))
        return f"<TAG:8023A07BA31E{hx}C07D8023>"

    out = _BTN_PLACEHOLDER_RE.sub(_repl_btn, text)
    out = _FREQ_DOT_RE.sub(r"\1<TAG:C02E>\2", out)
    if is_subtitle:
        out = out.replace("\n", "|")
    return out


def encode_chinese_text(
    text: str,
    pool: InlineGlyphPool,
    *,
    ascii_2byte: bool = False,
    use_resident_punct: bool = True,
) -> bytes:
    """Encode Simplified Chinese text (preserving ASCII & embedded control tokens like '\\n', '%d', '#{...}#').

    Note: Control sequences written literally as <TAG:XXYY> are emitted as raw hex bytes XXYY,
    and <B:XX> as single byte XX, allowing exact round-trip preservation of GCX color/ruby tags!
    """
    out = bytearray()
    i = 0
    n = len(text)
    while i < n:
        if text.startswith("<TAG:", i):
            end = text.find(">", i)
            if end != -1:
                out.extend(bytes.fromhex(text[i + 5 : end]))
                i = end + 1
                continue
        if text.startswith("<B:", i):
            end = text.find(">", i)
            if end != -1:
                out.append(int(text[i + 3 : end], 16))
                i = end + 1
                continue

        ch = text[i]
        if ch == "\n":
            out.append(0x0A)
        elif ch == "|" and ascii_2byte:
            out.extend(b"\x80\x7c")
        elif ch == " " and ascii_2byte:
            out.append(0x20)
        elif ord(ch) < 0x80:
            if ascii_2byte and ch != "%":
                out.extend((0x80, ord(ch)))
            else:
                out.append(ord(ch))
        elif use_resident_punct and ch in RESIDENT_PUNCT_ENCODE:
            out.extend(RESIDENT_PUNCT_ENCODE[ch])
        else:
            out.extend(pool.get_code(ch))
        i += 1
    return bytes(out)


def render_kanji_sheet(fon_data: bytes, labels: list[str] | None, out_png: Path, cols: int = 12) -> None:
    """Render 64-byte 16x16 2bpp glyphs from raw FON bytes (without 4B header) into a labeled PNG."""
    count = len(fon_data) // 64
    scale = 3
    pad = 10
    cell_w = 16 * scale + 24
    cell_h = 16 * scale + 24
    rows = max(1, (count + cols - 1) // cols)
    canvas = Image.new("RGBA", (cols * cell_w + pad * 2, rows * cell_h + pad * 2), (24, 28, 34, 255))
    draw = ImageDraw.Draw(canvas)
    palette = [(20, 22, 26, 255), (105, 112, 125, 255), (185, 192, 205, 255), (255, 255, 255, 255)]

    for i in range(count):
        raw = fon_data[i * 64 : (i + 1) * 64]
        r, c = i // cols, i % cols
        x0, y0 = pad + c * cell_w, pad + r * cell_h
        draw.rectangle([x0, y0, x0 + cell_w - 6, y0 + cell_h - 6], outline=(62, 68, 78, 255))
        lbl = labels[i] if labels and i < len(labels) else f"K{i+1}"
        draw.text((x0 + 4, y0 + 2), lbl, fill=(195, 210, 230, 255))
        im = Image.new("RGBA", (16, 16))
        px = im.load()
        for py in range(16):
            for bx in range(4):
                byte = raw[py * 4 + bx]
                for sub in range(4):
                    px[bx * 4 + sub, py] = palette[(byte >> (6 - sub * 2)) & 3]
        canvas.alpha_composite(im.resize((16 * scale, 16 * scale), Image.Resampling.NEAREST), (x0 + 6, y0 + 18))

    out_png.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(out_png)


def render_encoded_lines_preview(
    entries: list[tuple[str, bytes]],
    fon_data: bytes,
    base_hi: int,
    out_png: Path,
    max_items: int = 36,
) -> None:
    """Render encoded byte strings using actual 16x16 2bpp FON glyphs + ASCII so QA checks real output."""
    items = entries[:max_items]
    line_h = 24
    width = 960
    height = max(120, len(items) * line_h + 24)
    canvas = Image.new("RGBA", (width, height), (22, 25, 30, 255))
    draw = ImageDraw.Draw(canvas)
    palette = [(0, 0, 0, 0), (110, 118, 130, 255), (190, 198, 212, 255), (255, 255, 255, 255)]
    asc_font = get_font(HARMONY_MEDIUM, 13)

    for row_idx, (tag, raw) in enumerate(items):
        y = 12 + row_idx * line_h
        draw.text((10, y + 2), f"{tag:14s}", fill=(140, 175, 215, 255))
        x = 130
        i = 0
        while i < len(raw) and x < width - 20:
            b0 = raw[i]
            if b0 == 0:
                break
            if b0 < 0x80:
                if b0 == 0x0A:
                    draw.text((x, y + 1), "↵", fill=(120, 200, 140, 255), font=asc_font)
                    x += 14
                elif 0x20 <= b0 <= 0x7E:
                    ch = chr(b0)
                    draw.text((x, y + 1), ch, fill=(245, 245, 245, 255), font=asc_font)
                    x += max(7, int(asc_font.getlength(ch)) + 1)
                i += 1
            elif i + 1 < len(raw):
                b1 = raw[i + 1]
                if b0 == 0x80:
                    ch = "|" if b1 == 0x7C else (chr(b1) if 0x20 <= b1 <= 0x7E else "?")
                    clr = (120, 200, 140, 255) if b1 == 0x7C else (245, 245, 245, 255)
                    draw.text((x, y + 1), ch, fill=clr, font=asc_font)
                    x += max(7, int(asc_font.getlength(ch)) + 1)
                elif (b0, b1) in RESIDENT_PUNCT_DECODE:
                    ch = RESIDENT_PUNCT_DECODE[(b0, b1)]
                    draw.text((x, y + 1), ch, fill=(255, 230, 160, 255), font=asc_font)
                    x += 16
                elif base_hi <= b0 <= base_hi + 3 and b1 >= 1:
                    k_idx = (b0 - base_hi) * 255 + b1 - 1
                    g_off = k_idx * 64
                    if g_off + 64 <= len(fon_data):
                        im = Image.new("RGBA", (16, 16))
                        px = im.load()
                        for py in range(16):
                            for bx in range(4):
                                byte = fon_data[g_off + py * 4 + bx]
                                for sub in range(4):
                                    px[bx * 4 + sub, py] = palette[(byte >> (6 - sub * 2)) & 3]
                        canvas.alpha_composite(im, (x, y))
                    else:
                        draw.rectangle([x, y, x + 15, y + 15], fill=(220, 40, 40, 255))
                    x += 16
                elif base_hi == 0x8C and 0x94 <= b0 <= 0x97 and b1 >= 1:
                    k_idx = 1020 + (b0 - 0x94) * 255 + b1 - 1
                    g_off = k_idx * 64
                    if g_off + 64 <= len(fon_data):
                        im = Image.new("RGBA", (16, 16))
                        px = im.load()
                        for py in range(16):
                            for bx in range(4):
                                byte = fon_data[g_off + py * 4 + bx]
                                for sub in range(4):
                                    px[bx * 4 + sub, py] = palette[(byte >> (6 - sub * 2)) & 3]
                        canvas.alpha_composite(im, (x, y))
                    else:
                        draw.rectangle([x, y, x + 15, y + 15], fill=(220, 40, 40, 255))
                    x += 16
                else:
                    draw.text((x, y + 1), "□", fill=(220, 120, 120, 255))
                    x += 14
                i += 2
            else:
                break

    out_png.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(out_png)
