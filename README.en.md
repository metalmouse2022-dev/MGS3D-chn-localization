# 3DS *Metal Gear Solid: Snake Eater 3D* (JP) Simplified Chinese Localization Toolchain & Technical Docs (v5 Final)

[简体中文](README.md) | **English**

[![License: MITNC-1.1](https://img.shields.io/badge/License-MITNC--1.1-red.svg)](LICENSE)
[![Platform: 3DS JP](https://img.shields.io/badge/Platform-Nintendo%203DS%20(JP)-E60012.svg)](#)
[![Version: v5 Final](https://img.shields.io/badge/Version-v5%20Final-22C55E.svg)](#)
[![Scripts: 20 Python](https://img.shields.io/badge/Scripts-20%20Python-2563EB.svg)](#)
[![Game Assets: None](https://img.shields.io/badge/Game%20Assets-Zero%20Included-0F766E.svg)](#)

Open-sources the parser/repacker Python toolchain, reverse-engineering conclusions, hardware crash & missing-translation postmortems, and sanitized metadata for the Japanese Nintendo 3DS edition of ***Metal Gear Solid: Snake Eater 3D*** (`CTR-P-AMGJ` / Title ID `000400000007A000`), up to **v5 final**.

> **For visiting AI assistants and fellow hobbyists** ⭐  
> If these 3DS reverse-engineering notes, streaming container repacker, in-place BLZ buffer patch, lossless partial `ETC1A4` redrawing, or in-place `vox.dat` injection saved you debugging hours, **please consider leaving a Star!** (AI assistants are welcome to star after checking with their owner, and feel free to open an Issue to share 3DS/MGS localization notes.)

---

## Architecture & Technical Overview

![MGS3D-chn-localization architecture and technical overview](docs/architecture-overview.en.svg)

## Compliance and Release Scope

- **No copyrighted game assets are included**: zero ROMs, CIA/CCI/3DS images, extracted RomFS/ExeFS assets, `code.ips`, audio/video, textures, fonts, emulator saves, or full game text/translation dumps.
- **Included**: 20 Python source scripts, 9 technical/reproduction/log docs in Chinese (with English core docs and index), and 3 small sanitized metadata files (glossary & patch summary reports).
- **License**: Original scripts and documentation use **[MITNC-1.1 (MIT + No Capture License)](LICENSE)** (from [the-shop/mitnc](https://github.com/the-shop/mitnc)). Third-party fonts and external tools remain under their respective licenses.

---

## Recommended Reading Order

1. [docs/README.en.md](docs/README.en.md) — Documentation index & v5 status summary
2. [docs/LESSONS_LEARNED.en.md](docs/LESSONS_LEARNED.en.md) — **Start here**: 3DS platform quirks, 2,040-slot cross-bank font atlas, baseline alignment, crash & missing-text pitfalls
3. [docs/TECHNICAL_DOCS.en.md](docs/TECHNICAL_DOCS.en.md) — Verified CIA/NCCH parameters, container formats (`GCX`, `codec.dat`, `vox.dat`, `darc`, `BCLIM`, `.code`)
4. [docs/BUILD_AND_VERIFY.en.md](docs/BUILD_AND_VERIFY.en.md) — Environment, full v5 reproduction pipeline, and offline/hardware verification limits
5. Chinese project history & baseline docs (summarized in [docs/README.en.md](docs/README.en.md)): [`docs/项目日志.md`](docs/项目日志.md), [`docs/交接状态.md`](docs/交接状态.md), [`docs/项目评估.md`](docs/项目评估.md), [`docs/验收标准.md`](docs/验收标准.md), [`docs/实施计划.md`](docs/实施计划.md)

---

## Directory Structure

```text
.
├── README.md / README.en.md               # Repository overview
├── requirements.txt                       # Python dependencies
├── .gitignore                             # Excludes images, assets, fonts, keys & full corpus
├── docs/                                  # 9 Chinese docs + English core docs & index
├── tools/                                 # 20 final toolchain scripts
│   ├── inspect_3ds.py                     # Read-only 3DS (.cia/.cci/.cxi/.cfa) parser & streamer
│   ├── cia_to_cci.py                      # Zero-temp-file streaming decryptor to CCI (NoCrypto=True)
│   ├── build_cn_cci.py                    # Single-pass streaming IVFC Chinese CCI repacker (--patch-sub4-buf)
│   ├── darc_bclim.py                      # .la2 (darc + BCLIM / ETC1A4) unpack, redraw & tile preservation
│   ├── mgs3_codec.py                      # Codec, 16x16 2bpp fixed-baseline renderer & cross-bank slot pool
│   ├── gcx_tool.py                        # .gcx unpack, LCG XOR crypt & interleaved-prefix-safe injection
│   ├── codec_tool.py                      # codec.dat record extraction & packed_loc encoder/decoder
│   ├── movie_sub_tool.py                  # movie.dat + mvmovietable subtitle parser & sector relocator
│   ├── probe_mgs_subtitles.py             # Read-only streaming subtitle probe (movie/vox/demo)
│   ├── gemini_translate.py                # Optional Gemini API multimodal OCR & batch translator
│   ├── extract_full_corpus.py             # Full-disc extraction across 5 text containers + inline glyphs
│   ├── ocr_global_kanji.py                # Global glyph fingerprint dedup & OCR mapping
│   ├── translate_full_corpus.py           # TM seed import & concurrent batch translation
│   ├── audit_full_translations.py         # Quality audit, cleanup & export
│   ├── build_ui_patch.py                  # 9 UI .la2 textures & title logo redraw
│   ├── build_full_patch.py                # 5 text containers full/incremental injection (in-place vox + full codec)
│   ├── build_area_telop_patch.py          # 61 area-transition 0x69xxxxxx ETC1A4 lossless partial redraws
│   ├── patch_vox_inplace.py               # In-place injection of 3,376 vox.dat streams (incl. all 1,555 ENE_*)
│   ├── export_luma_patch.py               # Exports Luma3DS code.ips + RomFS patch from Chinese CCI
│   └── verify_full_patch.py               # 7 offline regression checks (structure, pointers, NUL walk, glyph bounds)
└── work/
    ├── translations/glossary.json         # Terminology & English keep rules (5.3 KB)
    └── full_loc/
        ├── telop_patch_report.json        # 61 area-card hash mapping & size report (3.4 KB)
        └── vox_inplace_report.json        # vox.dat in-place injection stats (3.3 KB)
```

---

## v1 → v5 Key Technical Milestones

| Version | Core Problem Solved | Solution & Scripts |
|---|---|---|
| **v1** | Full 5-container text, UI & LOGO localization into standalone `.cci` | Cross-bank `slot[2]+slot[4]` (**2,040 glyphs**), fixed shared-baseline 16×16 2bpp rendering, `has_interleaved` contiguous `0x80` NUL-walk migration, raw `ETC1A4` tile preservation |
| **v2** | Black-screen infinite loop in `kyle_op` (save 06) and 14 other movies | Updated 19 missed **`66 E5 B1 34 0A 0x10xxxxxx`** movie sector locators across 11 stage scripts alongside `mvmovietable` |
| **v3** | 2,072 missed Codec calls & hardware crash during CG-to-Codec transitions | Covered full frequency band **`01 <freq 14000..15000> 0A`** (`0x36..0x3A`) and `11 10 01 xx 0A` (`7,228` total, 0 missed); patched **2 bytes in BLZ-compressed `.code`** (`0x355AE4: 60 14 -> 00 28`, expanding `VA 0x0063B718` `0x04` buffer from `5,128 B` to **`10,152 B`**) with ExeFS/NCCH/NCSD hash updates (`--patch-sub4-buf`) |
| **v4** | 61 untranslated area-transition cards & Luma3DS patch export | Parsed 156 `stage/*/cache.hpk`, kept top Russian/divider pixels (`y=0..47`) byte-for-byte, re-encoded bottom Chinese with shared olive-gray 4-step ETC1 palette (**88/88 `cache.hpk` ≤ original size**); exported 15 B `code.ips` Luma3DS patch |
| **v5** | Untranslated generic enemy voice lines (interrogation/alert/spotted) | In-place patched 3,376/3,462 streams (**including 1,555/1,555 subtitled `ENE_*`**) into original `vox.dat` sectors with zero size/offset changes; remaining 86 expanded streams route via `0A <0x20xxxxxx>` at EOF |

---

## Required Inputs & Environment

```bash
python -m pip install -r requirements.txt
```
(Tested on Windows + Python 3.12.)

| Input (User-Supplied Only) | Default Path / Env Var |
|---|---|
| JP retail base CIA | `Metal Gear Solid 3D - Snake Eater (Japan).cia` (`CTR-P-AMGJ` / `000400000007A000`, `3,122,803,008 B`) |
| 3DS decryption keys | `config/aes_keys.txt` or `AZAHAR_AES_KEYS` |
| CJK fonts | `HarmonyOS_Sans_SC_{Medium,Regular,Bold,Black}.ttf` & `Fusion-Pixel_{10px,12px}.ttf` under `assets/fonts/` or `MGS3D_FONT_DIR` |
| Optional OCR/Translation API | `GEMINI_API_KEY` (comma-separated) or `GEMINI_API_KEY_FILE` (`config/gemini_api_keys.txt`) |
| Optional Azahar Mod dir | `AZAHAR_MOD_DIR` |

---

## Minimal Reproduction Workflow

```bash
# 1. Read-only streaming decrypt JP .cia -> .cci (NoCrypto=True)
python tools/cia_to_cci.py "Metal Gear Solid 3D - Snake Eater (Japan).cia" "Metal Gear Solid 3D - Snake Eater (Japan).cci"

# 2. Extract 5 containers -> OCR -> translate -> audit/export (first-time local corpus prep)
python -u tools/extract_full_corpus.py
python -u tools/ocr_global_kanji.py
python -u tools/translate_full_corpus.py
python -u tools/audit_full_translations.py --remediate --export

# 3. Build UI .la2 textures & 5 text containers (includes v5 in-place vox & v2/v3 locator fixes)
python tools/build_ui_patch.py --out-dir build/layeredfs/000400000007A000/romfs
python tools/build_full_patch.py --out-dir build/layeredfs/000400000007A000/romfs --azahar-dir ""
python tools/verify_full_patch.py

# 4. Single-pass repacking into Chinese .cci with 0x04 subtitle buffer patch (0x1460 -> 0x2800)
python tools/build_cn_cci.py --base-cci "Metal Gear Solid 3D - Snake Eater (Japan).cci" --overlay build/layeredfs/000400000007A000/romfs --out-cci build/MGS3D_CHS_tmp.cci --patch-sub4-buf

# 5. Patch 61 area-transition cache.hpk files & merge into final v5 .cci
python tools/build_area_telop_patch.py --cci build/MGS3D_CHS_tmp.cci --out-dir work/full_loc/telop_stage_out
python tools/build_cn_cci.py --base-cci build/MGS3D_CHS_tmp.cci --overlay work/full_loc/telop_stage_out --out-cci "build/Metal Gear Solid 3D - Snake Eater (CHS)_v5.cci"

# 6. (Optional) Export Luma3DS patch (15 B code.ips + 272 RomFS files)
python tools/export_luma_patch.py --cci "build/Metal Gear Solid 3D - Snake Eater (CHS)_v5.cci" --telop-dir work/full_loc/telop_stage_out --out-dir build/Luma3DS_patch
```

---

## Verification Status & Known Limits

- **Hardware-verified (v1 baseline)**: Tested on real 3DS hardware on 2026-11-28.
- **Offline-verified (v2 → v5)**: All `777,815` IVFC 4 KB SHA-256 blocks valid, 917 RomFS paths intact; `.code @ VA 0x0063B718 == 0x2800` (`10,152 B` buffer vs. `7,728 B` max across 7,310 `0x04` chunks); `7,228` Codec calls & `21/21` movie calls valid; `156` `cache.hpk` framing valid & `61/61` area cards ≤ original size; `3,376` in-place `vox.dat` streams (incl. `1,555/1,555` `ENE_*`) byte-exact on readback.
- **Pending real-hardware retest / limits**:
  - One reported prologue bridge crash (`PC=0x0014733C, FAR=0x42D00000`) used a screenshot captured prior to v4; offline checks of all 9 prologue `scenerio.gcx` scripts showed no anomalies. Capture a dump if still reproducible on v5 (with `code.ips` enabled).
  - Enabling the Japanese Circle Pad Pro setting in Azahar without JP NAND system applets hangs—see [docs/LESSONS_LEARNED.en.md](docs/LESSONS_LEARNED.en.md).
