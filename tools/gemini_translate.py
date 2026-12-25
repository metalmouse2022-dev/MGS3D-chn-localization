#!/usr/bin/env python3
"""Safe Gemini API client for MGS3D Simplified Chinese localization.

Configuration:
  - Reads keys from GEMINI_API_KEY env var (comma-separated) or from GEMINI_API_KEY_FILE
    (default: config/gemini_api_keys.txt).
  - NEVER prints, logs, or persists any API key substring.
  - Model priority: gemini-4-hydrogen -> gemini-3.5-flash-lite -> gemini-3.1-flash-lite
  - Batches entries conservatively (daily 500 req/model limit), tracks consecutive
    failures (raises ApiUnavailableError after 3 consecutive failures).
"""

from __future__ import annotations

import base64
import json
import os
import re
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

DEFAULT_API_FILE = Path(os.environ.get("GEMINI_API_KEY_FILE", "config/gemini_api_keys.txt"))
MODEL_PRIORITY = [
    "gemini-4-hydrogen",
    "gemini-3.5-flash-lite",
    "gemini-3.1-flash-lite",
]


class ApiUnavailableError(RuntimeError):
    """Raised after 3 consecutive API failures across configured keys/models."""


def load_gemini_keys(api_file: Path = DEFAULT_API_FILE) -> list[str]:
    env_raw = os.environ.get("GEMINI_API_KEY", "").strip()
    if env_raw:
        env_keys = [k.strip() for k in env_raw.split(",") if len(k.strip()) >= 20]
        if env_keys:
            return env_keys
    if not api_file.is_file():
        raise FileNotFoundError(
            f"API config file not found: {api_file} (set GEMINI_API_KEY or GEMINI_API_KEY_FILE)"
        )
    keys: list[str] = []
    for raw in api_file.read_text(encoding="utf-8-sig", errors="ignore").splitlines():
        s = raw.strip()
        if not s:
            continue
        # Only accept plausible API keys (no CJK instructions / spaces)
        if any(ord(c) > 0x7E or c.isspace() for c in s):
            continue
        if s.startswith(("AIza", "AQ.")) and len(s) >= 20:
            keys.append(s)
    if not keys:
        raise ValueError(f"No API keys parsed from {api_file}")
    return keys


def _sanitize_err(msg: str, keys: list[str]) -> str:
    out = msg
    for k in keys:
        if k:
            out = out.replace(k, "<REDACTED_KEY>")
            if len(k) > 10:
                out = out.replace(k[:10], "<REDACTED_PREFIX>")
    out = re.sub(r"key=[^&\s\"']+", "key=<REDACTED>", out)
    return out


class GeminiClient:
    def __init__(
        self,
        api_file: Path = DEFAULT_API_FILE,
        timeout: int = 60,
        max_per_model: int = 485,
    ):
        self.keys = load_gemini_keys(api_file)
        # Keep AIza keys first for generativelanguage.googleapis.com ?key=...
        self.aiza_keys = [k for k in self.keys if k.startswith("AIza")] or self.keys
        self.timeout = timeout
        self.max_per_model = max_per_model
        self._lock = threading.Lock()
        self.consecutive_failures = 0
        self.model_counts: dict[str, int] = {m: 0 for m in MODEL_PRIORITY}
        self.stats: dict[str, int] = {"requests": 0, "fallbacks": 0, "successes": 0}

    def _reserve_model_key_pairs(self) -> list[tuple[str, int, str]]:
        with self._lock:
            pairs: list[tuple[str, int, str]] = []
            for m in MODEL_PRIORITY:
                if self.model_counts.get(m, 0) < self.max_per_model:
                    for key_idx, key in enumerate(self.aiza_keys):
                        pairs.append((m, key_idx, key))
            return pairs

    def _record_attempt(self, model: str) -> bool:
        with self._lock:
            if self.model_counts.get(model, 0) >= self.max_per_model:
                return False
            self.model_counts[model] = self.model_counts.get(model, 0) + 1
            self.stats["requests"] += 1
            return True

    def generate_json(self, parts: list[dict], temperature: float = 0.2) -> tuple[dict | list, str]:
        """Call Gemini JSON API following MODEL_PRIORITY and per-model daily cap.
        Returns (parsed_json, model_used). Note: returns dict|list directly if called via legacy wrapper?
        Wait: preserves compatibility by having generate_json return dict|list and generate_json_with_model return tuple.
        """
        parsed, _model = self.generate_json_with_model(parts, temperature=temperature)
        return parsed

    def generate_json_with_model(
        self, parts: list[dict], temperature: float = 0.2
    ) -> tuple[dict | list, str]:
        payload_obj = {
            "contents": [{"role": "user", "parts": parts}],
            "generationConfig": {
                "temperature": temperature,
                "responseMimeType": "application/json",
            },
        }
        body = json.dumps(payload_obj, ensure_ascii=False).encode("utf-8")

        pairs = self._reserve_model_key_pairs()
        if not pairs:
            raise ApiUnavailableError("All configured Gemini models reached daily request cap")

        last_err = "unknown error"
        for model, key_idx, key in pairs:
            if not self._record_attempt(model):
                continue
            url = (
                f"https://generativelanguage.googleapis.com/v1beta/models/"
                f"{model}:generateContent?key={key}"
            )
            req = urllib.request.Request(
                url,
                data=body,
                headers={"Content-Type": "application/json; charset=utf-8"},
                method="POST",
            )
            try:
                with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                    raw_resp = json.loads(resp.read().decode("utf-8"))
                cands = raw_resp.get("candidates") or []
                if not cands:
                    raise ValueError(f"Empty candidates from {model}: {list(raw_resp.keys())}")
                text_parts = [
                    p.get("text", "")
                    for p in (cands[0].get("content", {}).get("parts") or [])
                    if "text" in p
                ]
                raw_text = "".join(text_parts).strip()
                if raw_text.startswith("```"):
                    raw_text = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw_text, flags=re.S)
                parsed = json.loads(raw_text)
                with self._lock:
                    self.consecutive_failures = 0
                    self.stats["successes"] += 1
                return parsed, model
            except urllib.error.HTTPError as e:
                err_body = ""
                try:
                    err_body = e.read().decode("utf-8", "replace")[:240]
                except Exception:
                    pass
                last_err = f"{model} key#{key_idx} HTTP {e.code}: {_sanitize_err(err_body, self.keys)}"
                with self._lock:
                    self.stats["fallbacks"] += 1
                if e.code == 429:
                    time.sleep(1.5)
                    continue
                if e.code in (400, 401, 403, 404, 500, 502, 503, 504):
                    time.sleep(0.8)
                    continue
            except Exception as e:
                last_err = f"{model} key#{key_idx} {type(e).__name__}: {_sanitize_err(str(e), self.keys)}"
                with self._lock:
                    self.stats["fallbacks"] += 1
                time.sleep(0.8)
                continue

        with self._lock:
            self.consecutive_failures += 1
            cf = self.consecutive_failures
        if cf >= 3:
            raise ApiUnavailableError(
                f"Gemini API failed 3 consecutive requests; last error: {last_err}"
            )
        raise RuntimeError(f"Gemini API request failed: {last_err}")

    def ocr_kanji_sheet(self, png_path: Path, count: int) -> dict[int, str]:
        """Use Gemini multimodal API to transcribe labeled [K1..Kn] 16x16 bitmap glyphs."""
        if count == 0:
            return {}
        b64 = base64.b64encode(png_path.read_bytes()).decode("ascii")
        prompt = (
            f"This PNG image shows {count} white 16x16 Japanese Kanji/punctuation bitmap glyphs "
            f"labeled K1 through K{count} in order from left to right, top to bottom.\n"
            f"Carefully read each glyph and return a JSON object mapping EVERY integer key \"1\" to \"{count}\" "
            f"to its exact single Japanese character (standard Unicode kanji or symbol such as ・ or ！？).\n"
            f"Return ONLY valid JSON: {{\"1\": \"...\", ..., \"{count}\": \"...\"}}."
        )
        res = self.generate_json(
            [
                {"text": prompt},
                {"inlineData": {"mimeType": "image/png", "data": b64}},
            ],
            temperature=0.0,
        )
        if not isinstance(res, dict):
            raise ValueError(f"Expected dict JSON from OCR, got {type(res).__name__}")
        out: dict[int, str] = {}
        for i in range(1, count + 1):
            val = res.get(str(i)) or res.get(f"K{i}")
            if isinstance(val, str) and val:
                out[i] = val[0]
        return out

    def translate_batch(
        self,
        items: list[dict[str, str]],
        glossary: dict[str, str],
        context_note: str,
    ) -> dict[str, str]:
        """Batch-translate Japanese MGS3D dialogue lines into Simplified Chinese."""
        prompt = (
            "You are translating Metal Gear Solid 3: Snake Eater 3D (Japanese version) radio dialogue into "
            "natural, accurate Simplified Chinese (简体中文).\n\n"
            "STRICT RULES:\n"
            "1. Keep ALL English words/names/labels UNTRANSLATED as English (e.g., Naked Snake, Snake, Tom, Zero, "
            "Para-Medic, The Boss, CODEC, RADIO, LIFE, CQC, BACKPACK, WEAPON, ITEM, CURE, FOOD, CAMOUFLAGE, 3DS, FOX).\n"
            "2. Preserve ALL placeholders like <BTN:...> and all intentional line breaks (\\n) cleanly, keeping each line "
            "concise enough (~18-22 CJK chars per line, <= 3 lines per entry) for the Nintendo 3DS bottom/codec subtitle box.\n"
            "3. Remove Japanese furigana ruby readings while keeping the translated Chinese meaning (e.g. "
            "'#<A07B>潜入任務、スニーキングミッション<C07D>#' -> '潜入任务（Sneaking Mission）' or '潜入任务'; "
            "'#<A07B>蛇、スネーク<C07D>#' -> 'Snake').\n"
            "4. Use the following glossary consistently:\n"
            + json.dumps(glossary, ensure_ascii=False, indent=2)
            + f"\n\nScene context: {context_note}\n\n"
            "Input items (JSON array of {id, jp}):\n"
            + json.dumps(items, ensure_ascii=False, indent=2)
            + "\n\nReturn ONLY a JSON object mapping each exact 'id' string to its Simplified Chinese string."
        )
        res = self.generate_json([{"text": prompt}], temperature=0.2)
        if isinstance(res, list):
            merged: dict[str, str] = {}
            for elem in res:
                if isinstance(elem, dict):
                    if "id" in elem and any(k in elem for k in ("cn", "zh", "translation", "text")):
                        val = elem.get("cn") or elem.get("zh") or elem.get("translation") or elem.get("text")
                        merged[str(elem["id"])] = str(val)
                    else:
                        for k, v in elem.items():
                            merged[str(k)] = str(v)
            if merged:
                return merged
        if not isinstance(res, dict):
            raise ValueError(f"Expected dict JSON from translate_batch, got {type(res).__name__}")
        return {str(k): str(v) for k, v in res.items()}

    def ocr_kanji_sheet_grid(self, png_path: Path, count: int) -> tuple[dict[int, str], str]:
        """OCR a grid PNG with glyphs labeled 1..count in yellow above each 16x16 white bitmap."""
        if count == 0:
            return {}, "none"
        b64 = base64.b64encode(png_path.read_bytes()).decode("ascii")
        prompt = (
            f"This PNG grid contains {count} white 16x16 Japanese Kanji/punctuation bitmap glyphs "
            f"on a black background, numbered 1 through {count} in yellow labels above each cell, "
            f"ordered left-to-right, top-to-bottom.\n"
            f"Carefully recognize EVERY glyph from 1 to {count} and return a single JSON object "
            f"mapping EVERY string integer key \"1\"..\"{count}\" to its exact SINGLE character "
            f"(Japanese Kanji / full-width symbol / punctuation such as 々, ヶ, ー, ・, ？, ！, Ⅱ, ℃, ※).\n"
            f"Never skip keys and never return multi-character strings. Output ONLY valid JSON."
        )
        res, model_used = self.generate_json_with_model(
            [
                {"text": prompt},
                {"inlineData": {"mimeType": "image/png", "data": b64}},
            ],
            temperature=0.0,
        )
        if isinstance(res, list):
            merged: dict[str, str] = {}
            for elem in res:
                if isinstance(elem, dict):
                    for k, v in elem.items():
                        merged[str(k)] = str(v)
            res = merged
        if not isinstance(res, dict):
            raise ValueError(f"Expected dict JSON from OCR, got {type(res).__name__}")
        out: dict[int, str] = {}
        for i in range(1, count + 1):
            val = res.get(str(i)) or res.get(f"K{i}")
            if isinstance(val, str):
                s = val.strip()
                if len(s) >= 1 and not s.isascii():
                    out[i] = s[0]
                elif len(s) == 1 and s in "!?,.:;+-*/%()[]<>~":
                    out[i] = s
        return out, model_used

    def translate_corpus_batch(
        self,
        items: list[dict[str, str]],
        glossary_terms: dict[str, str],
        english_kept: list[str],
        batch_context: str,
    ) -> tuple[dict[str, str], str]:
        """Batch-translate full-game MGS3D Japanese strings into Simplified Chinese."""
        prompt = (
            "You are translating Metal Gear Solid 3: Snake Eater 3D (Japanese version) into "
            "natural, accurate Simplified Chinese (简体中文).\n\n"
            "STRICT RULES:\n"
            "1. ENGLISH LOCK: Keep ALL English words, names, codenames, acronyms, weapon/item/UI labels "
            "UNTRANSLATED in English (never translate Naked Snake, Snake, Big Boss, The Boss, Ocelot, "
            "EVA, Major Tom -> Tom少校, Major Zero -> Zero少校, Para-Medic, Sigint, The Pain, The Fear, "
            "The End, The Fury, The Sorrow, FOX, CIA, KGB, GRU, OKB-754, OSP, CQC, HALO, LIFE, STAMINA, "
            "CAMO, CAMOUFLAGE, BACKPACK, WEAPON, ITEM, CURE, FOOD, RADIO, CODEC, MAP, OPTION, SAVE, DATA, "
            "CALL, VERY EASY, EASY, NORMAL, HARD, EXTREME, 3DS, IRBM, ICBM, S.R.G., Kerotan, Yoshi, etc.).\n"
            "2. PLACEHOLDERS & TAGS: Preserve EVERY placeholder and tag verbatim with exact spelling: "
            "<BTN:...>, <TAG:...>, %d, %s, %u, %02d, %.2f, newline (\\n), and subtitle break (|).\n"
            "   Only exception: Japanese furigana ruby markup like #<A07B>漢字、かな<C07D># or #<A07B>...<C07D># "
            "MUST be stripped of #<A07B> and <C07D># and turned cleanly into the Simplified Chinese meaning "
            "(or kept English if it refers to Snake/codename).\n"
            "3. SIMPLIFIED CHINESE & VARIANT KANJI: Output standard Simplified Chinese characters only "
            "(convert Japanese-only Kanji variants like 﨑->崎, 澤->泽, 邊->边; leave zero Japanese Hiragana/Katakana).\n"
            "4. LENGTH: Keep lines concise (~18-22 CJK chars per line; similar line breaks as source) for the 3DS screen.\n"
            "5. GLOSSARY (always follow consistently):\n"
            + json.dumps(glossary_terms, ensure_ascii=False, indent=2)
            + f"\n\nBatch context: {batch_context}\n\n"
            "Input items (JSON array of {id, ctx, jp}):\n"
            + json.dumps(items, ensure_ascii=False, indent=2)
            + "\n\nReturn ONLY a single JSON object mapping each exact 'id' string to its Simplified Chinese string."
        )
        res, model_used = self.generate_json_with_model([{"text": prompt}], temperature=0.15)
        if isinstance(res, list):
            merged: dict[str, str] = {}
            for elem in res:
                if isinstance(elem, dict):
                    if "id" in elem and any(k in elem for k in ("cn", "zh", "translation", "text")):
                        val = elem.get("cn") or elem.get("zh") or elem.get("translation") or elem.get("text")
                        merged[str(elem["id"])] = str(val)
                    else:
                        for k, v in elem.items():
                            merged[str(k)] = str(v)
            if merged:
                return merged, model_used
        if not isinstance(res, dict):
            raise ValueError(f"Expected dict JSON from translate_corpus_batch, got {type(res).__name__}")
        return {str(k): str(v) for k, v in res.items()}, model_used
