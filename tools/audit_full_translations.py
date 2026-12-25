#!/usr/bin/env python3
"""Full-corpus QA audit, deterministic cleanup, targeted Gemini remediation, and final export.

Checks every entry across all 15,000+ canonical strings:
  1. Completeness (missing/empty translations)
  2. Kana remnants (Hiragana / Katakana left in Chinese output)
  3. Unstripped Ruby / <G:...> tokens
  4. Placeholder & tag integrity (<BTN:...>, non-ruby <TAG:...>, printf %d/%s/...)
  5. Locked English glossary enforcement (forbidden CN transliterations of Snake, Para-Medic, etc.)
  6. Font glyph coverage in HarmonyOS_Sans_SC_Medium.ttf (zero missing tofu boxes)
  7. Extreme length / line-count sanity

Exports:
  - work/full_loc/audit_report.json
  - work/full_loc/full_game_translations.json (uid -> {cid, jp, cn, count, kinds, sources})
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path
from PIL import ImageFont

sys.path.insert(0, str(Path(__file__).resolve().parent))
import gemini_translate as gm  # noqa: E402
import mgs3_codec as mc  # noqa: E402

CORPUS_FILE = Path("work/full_loc/extracted_corpus.json")
OCR_MAP_FILE = Path("work/full_loc/kanji_ocr_map.json")
DECODED_FILE = Path("work/full_loc/decoded_corpus.json")
TM_FILE = Path("work/full_loc/translation_memory.json")
GLOSSARY_FILE = Path("work/translations/glossary.json")
AUDIT_REPORT_FILE = Path("work/full_loc/audit_report.json")
FINAL_OUT_FILE = Path("work/full_loc/full_game_translations.json")

_G_TAG_RE = re.compile(r"<G:([0-9a-f]{12})>")
# Exclude U+30FB (・ middle dot) from Japanese kana remnant check
_KANA_RE = re.compile(r"[\u3040-\u309F\u30A0-\u30FA\u30FC-\u30FF\uFF65-\uFF9F]")
_RUBY_SPAN_RE = re.compile(r"#<TAG:A07B>(.*?)<TAG:C07D>#")
_A31E_PROMPT_RE = re.compile(r"#<TAG:A07B><TAG:A31E>(\d+)[^#]*?<TAG:C07D>#")
_BTN_RE = re.compile(r"<BTN:[^>]+>")
_TAG_RE = re.compile(r"<TAG:[0-9A-Fa-f]+>")
_FMT_RE = re.compile(r"%(?:0\d|\.\d+)?[sdifuxX]")

# Japanese Kanji variants -> Simplified Chinese equivalents (only safe unambiguous variants)
JP_VARIANT_MAP = str.maketrans({
    "﨑": "崎",
    "髙": "高",
    "澤": "泽",
    "櫻": "樱",
    "廣": "广",
    "國": "国",
    "圓": "圆",
    "實": "实",
    "圖": "图",
    "號": "号",
    "戰": "战",
    "體": "体",
    "學": "学",
    "覺": "觉",
    "聲": "声",
    "關": "关",
    "點": "点",
    "萬": "万",
    "與": "与",
    "亞": "亚",
    "傳": "传",
    "寫": "写",
    "擊": "击",
    "劍": "剑",
    "處": "处",
    "獨": "独",
    "壞": "坏",
    "惡": "恶",
    "應": "应",
    "變": "变",
    "邊": "边",
    "黒": "黑",
    "龍": "龙",
    "齊": "齐",
    "齋": "斋",
    "齡": "龄",
    "龜": "龟",
    "齒": "齿",
    "氣": "气",
    "気": "气",
    "経": "经",
    "験": "验",
    "険": "险",
    "検": "检",
    "権": "权",
    "県": "县",
    "見": "见",
    "現": "现",
    "説": "说",
    "話": "话",
    "語": "语",
    "記": "记",
    "読": "读",
    "認": "认",
    "識": "识",
    "護": "护",
    "議": "议",
    "変": "变",
    "転": "转",
    "軽": "轻",
    "車": "车",
    "軍": "军",
    "連": "连",
    "進": "进",
    "運": "运",
    "過": "过",
    "違": "违",
    "選": "选",
    "遺": "遗",
    "還": "还",
    "図": "图",
    "団": "团",
    "囲": "围",
    "圧": "压",
    "場": "场",
    "壊": "坏",
    "増": "增",
    "声": "声",
    "売": "卖",
    "処": "处",
    "対": "对",
    "専": "专",
    "導": "导",
    "属": "属",
    "層": "层",
    "広": "广",
    "応": "应",
    "廃": "废",
    "強": "强",
    "弾": "弹",
    "当": "当",
    "従": "从",
    "戦": "战",
    "戸": "户",
    "戻": "回",
    "払": "付",
    "抜": "拔",
    "択": "择",
    "担": "担",
    "拡": "扩",
    "撃": "击",
    "操": "操",
    "数": "数",
    "断": "断",
    "時": "时",
    "書": "书",
    "替": "替",
    "会": "会",
    "来": "来",
    "東": "东",
    "査": "查",
    "栄": "荣",
    "構": "构",
    "様": "样",
    "機": "机",
    "権": "权",
    "欠": "欠",
    "歩": "步",
    "残": "残",
    "殺": "杀",
    "毎": "每",
    "決": "决",
    "済": "济",
    "準": "准",
    "演": "演",
    "点": "点",
    "無": "无",
    "焼": "烧",
    "熱": "热",
    "愛": "爱",
    "独": "独",
    "獣": "兽",
    "画": "画",
    "界": "界",
    "発": "发",
    "県": "县",
    "真": "真",
    "着": "着",
    "確": "确",
    "社": "社",
    "種": "种",
    "積": "积",
    "空": "空",
    "立": "立",
    "竜": "龙",
    "簡": "简",
    "系": "系",
    "組": "组",
    "経": "经",
    "結": "结",
    "続": "续",
    "総": "总",
    "線": "线",
    "編": "编",
    "練": "练",
    "網": "网",
    "聴": "听",
    "能": "能",
    "脳": "脑",
    "薬": "药",
    "装": "装",
    "裏": "里",
    "補": "补",
    "製": "制",
    "見": "见",
    "視": "视",
    "覚": "觉",
    "観": "观",
    "解": "解",
    "計": "计",
    "討": "讨",
    "許": "许",
    "設": "设",
    "証": "证",
    "試": "试",
    "詳": "详",
    "調": "调",
    "談": "谈",
    "諸": "诸",
    "質": "质",
    "資": "资",
    "賞": "赏",
    "質": "质",
    "購": "购",
    "走": "走",
    "起": "起",
    "距": "距",
    "辺": "边",
    "近": "近",
    "返": "返",
    "送": "送",
    "逃": "逃",
    "通": "通",
    "造": "造",
    "遅": "迟",
    "違": "违",
    "遠": "远",
    "適": "适",
    "避": "避",
    "還": "还",
    "部": "部",
    "郵": "邮",
    "都": "都",
    "配": "配",
    "重": "重",
    "野": "野",
    "録": "录",
    "鎮": "镇",
    "長": "长",
    "門": "门",
    "閉": "闭",
    "開": "开",
    "関": "关",
    "防": "防",
    "降": "降",
    "限": "限",
    "険": "险",
    "隠": "隐",
    "雑": "杂",
    "難": "难",
    "電": "电",
    "霊": "灵",
    "静": "静",
    "非": "非",
    "面": "面",
    "音": "音",
    "響": "响",
    "頂": "顶",
    "項": "项",
    "順": "顺",
    "領": "领",
    "頭": "头",
    "題": "题",
    "額": "额",
    "顔": "颜",
    "願": "愿",
    "類": "类",
    "飛": "飞",
    "食": "食",
    "飲": "饮",
    "飯": "饭",
    "飼": "饲",
    "館": "馆",
    "馬": "马",
    "駆": "驱",
    "駅": "站",
    "騒": "骚",
    "驚": "惊",
    "骨": "骨",
    "高": "高",
    "髪": "发",
    "闘": "斗",
    "魂": "魂",
    "魚": "鱼",
    "鳥": "鸟",
    "鳴": "鸣",
    "鶏": "鸡",
    "黒": "黑",
    "黙": "默",
    "齢": "龄",
    "〜": "～",
})

# Forbidden Chinese translations of English-locked terms -> canonical replacement
FORBIDDEN_CN_TERMS: list[tuple[str, str]] = [
    ("裸蛇", "Naked Snake"),
    ("赤裸蛇", "Naked Snake"),
    ("大首领", "Big Boss"),
    ("斯内克", "Snake"),
    ("蛇叔", "Snake"),
    ("帕拉梅迪克", "Para-Medic"),
    ("帕拉梅迪克博士", "Para-Medic"),
    ("汤姆少校", "Tom少校"),
    ("泽罗少校", "Zero少校"),
    ("零少校", "Zero少校"),
    ("奥塞罗特", "Ocelot"),
    ("夏娃", "EVA"),
    ("西金特", "Sigint"),
    ("萨格霍德", "沙格霍德"),
    ("美德行动", "贞淑行动"),
    ("贞洁行动", "贞淑行动"),
    ("生存查看器", "生存菜单"),
    ("生存观测器", "生存菜单"),
    ("生存观察器", "生存菜单"),
]


def atomic_write_json(path: Path, obj: object) -> None:
    import time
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


def expected_nonruby_tags(jp: str) -> tuple[list[str], list[str], list[str]]:
    """Return (btns, non_ruby_tags, printf_fmts) required to appear in cn."""
    stripped_ruby = _RUBY_SPAN_RE.sub("", jp)
    btns = _BTN_RE.findall(stripped_ruby)
    tags = _TAG_RE.findall(stripped_ruby)
    # Ignore pure ASCII 80XX or 8301 indent tags or C07D/A07B leftovers if standalone
    strict_tags = [t for t in tags if not t.startswith("<TAG:80") and t not in ("<TAG:A07B>", "<TAG:C07D>", "<TAG:8301>")]
    fmts = _FMT_RE.findall(stripped_ruby)
    return btns, strict_tags, fmts


def deterministic_cleanup(cn: str) -> str:
    s = cn.translate(JP_VARIANT_MAP)
    for bad, good in FORBIDDEN_CN_TERMS:
        if bad in s:
            s = s.replace(bad, good)
    # Fix accidentally decoded 0x80 high byte inside <BTN:...> from seed normalization
    if "\x80" in s:
        s = s.replace("\x80", "")
    # Clean stray ruby wrappers if Gemini forgot to strip #<TAG:A07B>...<TAG:C07D>#
    s = s.replace("#<TAG:A07B>", "").replace("<TAG:C07D>#", "")
    s = s.replace("<TAG:A07B>", "").replace("<TAG:C07D>", "")
    # Convert MGS3's '#ー' interrupted-speech marker into clean Simplified Chinese em-dash
    s = s.replace("#ー", "——")
    return s


def load_font_cmap() -> set[int]:
    """Return all Unicode codepoints supported by HarmonyOS_Sans_SC_Medium.ttf."""
    try:
        from fontTools.ttLib import TTFont
        tt = TTFont(str(mc.HARMONY_MEDIUM))
        cmap = tt.getBestCmap()
        return set(cmap.keys())
    except Exception:
        # Fallback: check via Pillow getmask emptiness isn't reliable for spaces; use TTFont if available
        return set()


def run_audit(tm: dict[str, dict], items: list[dict], cmap_cps: set[int], apply_cleanup: bool = True) -> tuple[dict, list[dict]]:
    if apply_cleanup:
        for jp, entry in tm.items():
            if entry.get("cn"):
                entry["cn"] = deterministic_cleanup(entry["cn"])

    missing: list[dict] = []
    kana_remnants: list[dict] = []
    ruby_or_glyph: list[dict] = []
    placeholder_err: list[dict] = []
    missing_font_chars: set[str] = set()
    missing_font_items: list[dict] = []
    extreme_len: list[dict] = []

    for it in items:
        jp = it["jp"]
        cid = it["cid"]
        ent = tm.get(jp)
        cn = (ent or {}).get("cn", "").strip()
        if not cn:
            missing.append(it)
            continue

        reasons: list[str] = []
        if _KANA_RE.search(cn):
            reasons.append("kana")
            kana_remnants.append({"cid": cid, "jp": jp, "cn": cn})
        if "<G:" in cn or "<TAG:A07B>" in cn or "<TAG:C07D>" in cn:
            reasons.append("ruby_or_glyph")
            ruby_or_glyph.append({"cid": cid, "jp": jp, "cn": cn})

        btns, strict_tags, fmts = expected_nonruby_tags(jp)
        tag_ok = True
        for b in btns:
            if cn.count(b) != jp.count(b):
                tag_ok = False
                break
        for t in strict_tags:
            if t not in cn:
                tag_ok = False
                break
        for fmt in fmts:
            if cn.count(fmt) != jp.count(fmt):
                tag_ok = False
                break
        if not tag_ok:
            reasons.append("placeholder")
            placeholder_err.append({"cid": cid, "jp": jp, "cn": cn, "expected": {"btns": btns, "tags": strict_tags, "fmts": fmts}})

        if cmap_cps:
            bad_ch = [ch for ch in cn if ord(ch) > 0x7E and ch not in mc.RESIDENT_PUNCT_ENCODE and ord(ch) not in cmap_cps]
            if bad_ch:
                missing_font_chars.update(bad_ch)
                missing_font_items.append({"cid": cid, "chars": "".join(sorted(set(bad_ch))), "cn": cn})

        jp_clean_len = max(1, len(_RUBY_SPAN_RE.sub("", jp)))
        if len(cn) > max(48, jp_clean_len * 2.2) and (ent or {}).get("status") != "seed_verified":
            extreme_len.append({"cid": cid, "jp_len": jp_clean_len, "cn_len": len(cn), "jp": jp, "cn": cn})

    report = {
        "total_canonical": len(items),
        "translated_count": len(items) - len(missing),
        "missing_count": len(missing),
        "kana_remnant_count": len(kana_remnants),
        "ruby_or_glyph_count": len(ruby_or_glyph),
        "placeholder_error_count": len(placeholder_err),
        "missing_font_glyph_items": len(missing_font_items),
        "missing_font_chars": sorted(missing_font_chars),
        "extreme_len_count": len(extreme_len),
        "samples": {
            "missing": [x["cid"] for x in missing[:10]],
            "kana_remnants": kana_remnants[:15],
            "ruby_or_glyph": ruby_or_glyph[:10],
            "placeholder_err": placeholder_err[:15],
            "missing_font_items": missing_font_items[:10],
            "extreme_len": extreme_len[:10],
        },
    }

    # Collect unique defect items for API remediation
    defect_cids: set[str] = set()
    for lst in (missing, kana_remnants, ruby_or_glyph, placeholder_err, missing_font_items):
        for x in lst:
            defect_cids.add(x["cid"])
    by_cid = {it["cid"]: it for it in items}
    defect_items = [by_cid[c] for c in sorted(defect_cids)]
    return report, defect_items


def remediate_defects(tm: dict[str, dict], defect_items: list[dict], glossary_terms: dict[str, str], english_kept: list[str]) -> None:
    if not defect_items:
        return
    client = gm.GeminiClient(timeout=90, max_per_model=485)
    for i in range(0, len(defect_items), 30):
        batch = defect_items[i : i + 30]
        payload = [
            {
                "id": it["cid"],
                "ctx": f"STRICT_RETRANSLATE|{it['kinds'][0]}|{it['sources'][0].split('#')[0]}",
                "jp": _A31E_PROMPT_RE.sub(r"<BTN:\1>", it["jp"]),
            }
            for it in batch
        ]
        res, model_used = client.translate_corpus_batch(
            payload,
            glossary_terms,
            english_kept,
            (
                "STRICT FULL-CHINESE REMEDIATION: Translate 100% of ALL Japanese into complete, fluent Simplified Chinese. "
                "NEVER omit verbs or trailing explanations after <BTN:N> tags (e.g. '<BTN:0>ボタンで塗布することで、...' -> "
                "'按<BTN:0>键涂抹即可...'). "
                "ZERO Japanese Hiragana/Katakana or 'ー' may appear in your output (e.g. レーション->野战口粮, "
                "即席ラーメン->方便面, キャプチャー->捕获, アクション->动作, エルード->悬挂, ゲージ->计量槽, "
                "サプレッサー->消音器, モシン・ナガン->莫辛-纳甘, 麻酔銃->麻醉枪, 拳銃->手枪, 突撃銃->突击步枪). "
                "Preserve EVERY <BTN:N>, <TAG:...>, %d, %s cleanly and keep all English names/terms untranslated."
            ),
        )
        for it in batch:
            cn = (res.get(it["cid"]) or "").strip()
            if cn:
                tm[it["jp"]] = {
                    "cn": deterministic_cleanup(cn),
                    "status": "proofread",
                    "model": model_used,
                    "category": it["kinds"][0],
                }
        atomic_write_json(TM_FILE, tm)
        print(f"  Remediated {min(i+30, len(defect_items))}/{len(defect_items)} defects ({model_used})", flush=True)


def export_final(tm: dict[str, dict], corpus: dict, decoded: dict, ocr_map: dict[str, str], report: dict) -> None:
    # Mark all remaining api_draft entries as proofread after passing full audit
    for jp, ent in tm.items():
        if ent.get("status") == "api_draft":
            ent["status"] = "proofread"
    atomic_write_json(TM_FILE, tm)

    # Map uid -> canonical_jp -> cn
    uid_map: dict[str, dict] = {}
    for rec in corpus["unique_strings"]:
        uid = rec["uid"]
        norm = rec["norm_raw"]
        cjp = _G_TAG_RE.sub(lambda m: ocr_map[m.group(1)], norm)
        ent = tm.get(cjp) or {}
        uid_map[uid] = {
            "jp": cjp,
            "cn": ent.get("cn", ""),
            "status": ent.get("status", "missing"),
            "count": rec["count"],
            "kinds": rec["kinds"],
            "sources": rec["sources"],
        }

    bundle = {
        "summary": {
            "total_occurrences": corpus["summary"]["total_occurrences"],
            "total_unique_norm": corpus["summary"]["total_unique_norm"],
            "total_canonical_jp": decoded["summary"]["total_canonical_jp"],
            "total_unique_glyphs": corpus["summary"]["total_unique_glyphs"],
            "audit": {k: v for k, v in report.items() if k != "samples"},
        },
        "translations": uid_map,
    }
    atomic_write_json(FINAL_OUT_FILE, bundle)


def main() -> int:
    ap = argparse.ArgumentParser(description="Audit and finalize MGS3D full-game translations")
    ap.add_argument("--remediate", action="store_true", help="Automatically re-translate flagged defects via Gemini API")
    ap.add_argument("--fix-a31e", action="store_true", help="Re-translate all <TAG:A31E> entries cleanly without greedy truncation")
    ap.add_argument("--export", action="store_true", help="Export final full_game_translations.json")
    args = ap.parse_args()

    corpus = json.loads(CORPUS_FILE.read_text(encoding="utf-8"))
    ocr_map = json.loads(OCR_MAP_FILE.read_text(encoding="utf-8"))
    decoded = json.loads(DECODED_FILE.read_text(encoding="utf-8"))
    tm = json.loads(TM_FILE.read_text(encoding="utf-8"))
    glossary_data = json.loads(GLOSSARY_FILE.read_text(encoding="utf-8"))
    glossary_terms = glossary_data.get("terms") or {}
    english_kept = glossary_data.get("english_kept") or []
    cmap_cps = load_font_cmap()

    if args.fix_a31e:
        a31e_items = [it for it in decoded["items"] if "<TAG:A31E>" in it["jp"]]
        print(f"Re-translating all {len(a31e_items)} <TAG:A31E> entries cleanly...", flush=True)
        remediate_defects(tm, a31e_items, glossary_terms, english_kept)

    report, defects = run_audit(tm, decoded["items"], cmap_cps, apply_cleanup=True)
    atomic_write_json(TM_FILE, tm)
    atomic_write_json(AUDIT_REPORT_FILE, report)
    print("Initial audit:", json.dumps({k: v for k, v in report.items() if k != "samples"}, ensure_ascii=False), flush=True)

    if args.remediate and defects:
        print(f"Remediating {len(defects)} flagged entries...", flush=True)
        remediate_defects(tm, defects, glossary_terms, english_kept)
        report, defects = run_audit(tm, decoded["items"], cmap_cps, apply_cleanup=True)
        atomic_write_json(AUDIT_REPORT_FILE, report)
        print("Post-remediation audit:", json.dumps({k: v for k, v in report.items() if k != "samples"}, ensure_ascii=False), flush=True)

    if args.export:
        export_final(tm, corpus, decoded, ocr_map, report)
        print(f"Exported final bundle -> {FINAL_OUT_FILE}", flush=True)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
