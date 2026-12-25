# Documentation Index

[简体中文](README.md) | **English**

- **Current status**: **v5 Final** (v1 hardware-verified; v2→v5 fixes fully offline-verified) — public repo ships Python tools, docs, and sanitized metadata only (no game ROMs, fonts, full corpus, or patches).
- **Last updated**: `2026-12-20`
- **Repository root**: [../README.en.md](../README.en.md)

## Core English Guides

1. **[LESSONS_LEARNED.en.md](LESSONS_LEARNED.en.md)** ([中文](汉化经验总结.md)) — Full project retrospective: 3DS quirks, 2,040 cross-bank font slots, baseline alignment, `.code` BLZ buffer expansion, `ETC1A4` area cards, and in-place `vox.dat` injection.
2. [TECHNICAL_DOCS.en.md](TECHNICAL_DOCS.en.md) ([中文](技术文档.md)) — Verified CIA/NCCH parameters, container layouts, font/text mechanics, and `.code` reverse-engineering evidence.
3. [BUILD_AND_VERIFY.en.md](BUILD_AND_VERIFY.en.md) ([中文](构建与验证.md)) — Dependencies, environment variables, complete v5 reproduction commands, and verification boundaries.

## Historical Project Logs & Baselines (Chinese)

- [`项目日志.md`](项目日志.md) (Chinese) — Chronological iteration log (17 entries through 2026-12-20 `CHS_v5.cci`, including root-cause analysis of `ENE_*` missing voice lines and prologue crash review).
- [`交接状态.md`](交接状态.md) (Chinese) — v5 handoff status and inventory of public engineering assets.
- [`项目评估.md`](项目评估.md) (Chinese) — Initial project assessment and base ROM fingerprints (`CTR-P-AMGJ` / `000400000007A000`).
- [`验收标准.md`](验收标准.md) (Chinese) — Locked acceptance rules (Simplified Chinese, Azahar LayeredFS layout, JP-only translation scope).
- [`实施计划.md`](实施计划.md) (Chinese) — Original phased milestone plan (Phase 0 through completion).

## Key Tool Entrypoints

- [`../tools/inspect_3ds.py`](../tools/inspect_3ds.py) · [`../tools/cia_to_cci.py`](../tools/cia_to_cci.py) · [`../tools/build_cn_cci.py`](../tools/build_cn_cci.py) — Read-only inspection, streaming decrypt to CCI, single-pass IVFC repacker (`--patch-sub4-buf`).
- [`../tools/darc_bclim.py`](../tools/darc_bclim.py) · [`../tools/build_ui_patch.py`](../tools/build_ui_patch.py) · [`../tools/build_area_telop_patch.py`](../tools/build_area_telop_patch.py) — `.la2` UI/LOGO redraw & 61 `cache.hpk` `ETC1A4` area-transition cards.
- [`../tools/build_full_patch.py`](../tools/build_full_patch.py) · [`../tools/patch_vox_inplace.py`](../tools/patch_vox_inplace.py) · [`../tools/verify_full_patch.py`](../tools/verify_full_patch.py) — 5-container injection (in-place `vox.dat` + full-band `codec.dat`) and 7 offline regression checks.
- [`../tools/export_luma_patch.py`](../tools/export_luma_patch.py) — Exports Luma3DS `code.ips` (15 B) + RomFS patch pack.
