# Build and Verification

[简体中文](构建与验证.md) | **English**

## 1. Environment and Dependencies

- **Python**: 3.12 ([`../requirements.txt`](../requirements.txt): `cryptography`, `Pillow`, `numpy`, `capstone`)
- **Environment variables (sensible relative defaults)**:
  - `MGS3D_FONT_DIR`: CJK fonts folder (default `assets/fonts`; expects `HarmonyOS_Sans_SC_{Medium,Regular,Bold,Black}.ttf` and `Fusion-Pixel_{10px,12px}.ttf`)
  - `AZAHAR_AES_KEYS`: User-exported 3DS decryption keys file (default `config/aes_keys.txt`)
  - `AZAHAR_MOD_DIR`: Optional Azahar LayeredFS `romfs/` output path
  - `GEMINI_API_KEY` / `GEMINI_API_KEY_FILE`: Optional Gemini API credentials (comma-separated env var preferred)

## 2. Toolchain Inventory (`tools/`, 20 Scripts)

- **3DS containers & repacking**: `inspect_3ds.py`, `cia_to_cci.py`, `build_cn_cci.py` (`--patch-sub4-buf`: `0x1460 -> 0x2800`), `export_luma_patch.py`.
- **Textures, fonts & parsers**: `darc_bclim.py`, `mgs3_codec.py`, `gcx_tool.py`, `codec_tool.py`, `movie_sub_tool.py`, `probe_mgs_subtitles.py`.
- **Corpus pipeline**: `gemini_translate.py`, `extract_full_corpus.py`, `ocr_global_kanji.py`, `translate_full_corpus.py`, `audit_full_translations.py`.
- **Patch builders & checks**: `build_ui_patch.py`, `build_full_patch.py` (supports `--stages-only`), `build_area_telop_patch.py`, `patch_vox_inplace.py`, `verify_full_patch.py`.

## 3. Full v5 Reproduction Pipeline

```bash
python -m pip install -r requirements.txt

# 1. Decrypt retail JP .cia -> .cci (read-only streaming)
python tools/cia_to_cci.py "Metal Gear Solid 3D - Snake Eater (Japan).cia" "Metal Gear Solid 3D - Snake Eater (Japan).cci"

# 2. Extract 5 containers -> OCR 4,413 glyphs -> translate -> audit/export
python -u tools/extract_full_corpus.py
python -u tools/ocr_global_kanji.py
python -u tools/translate_full_corpus.py
python -u tools/audit_full_translations.py --remediate --export

# 3. Build UI .la2 textures & 5 text containers + 7 offline regression checks
python tools/build_ui_patch.py --out-dir build/layeredfs/000400000007A000/romfs
python tools/build_full_patch.py --out-dir build/layeredfs/000400000007A000/romfs --azahar-dir ""
python tools/verify_full_patch.py

# 4. Repack Chinese .cci with BLZ 0x04 subtitle buffer patch (VA 0x0063B718: 0x1460 -> 0x2800)
python tools/build_cn_cci.py --base-cci "Metal Gear Solid 3D - Snake Eater (Japan).cci" --overlay build/layeredfs/000400000007A000/romfs --out-cci build/MGS3D_CHS_tmp.cci --patch-sub4-buf

# 5. Redraw 61 area-transition cards (88 cache.hpk) & merge into final v5 .cci
python tools/build_area_telop_patch.py --cci build/MGS3D_CHS_tmp.cci --out-dir work/full_loc/telop_stage_out
python tools/build_cn_cci.py --base-cci build/MGS3D_CHS_tmp.cci --overlay work/full_loc/telop_stage_out --out-cci "build/Metal Gear Solid 3D - Snake Eater (CHS)_v5.cci"

# 6. (Optional) Export Luma3DS patch (15 B code.ips + 272 RomFS files)
python tools/export_luma_patch.py --cci "build/Metal Gear Solid 3D - Snake Eater (CHS)_v5.cci" --telop-dir work/full_loc/telop_stage_out --out-dir build/Luma3DS_patch
```

## 4. Verification Record Summary

| Check | Result |
|---|---|
| Corpus audit (local full TM) | `13,092 / 13,092` (100%), `0` missing / kana remnants / placeholders / missing glyphs |
| `v5` IVFC 3-level hash tree | `777,815` 4 KB blocks SHA-256 valid, 917 RomFS paths intact |
| ExeFS `.code` patch | `VA 0x0063B718 = 0x2800` (`10,152 B` buffer; max chunk `7,728 B` across 7,310 `0x04` blocks); 15 B `code.ips` verified 1:1 |
| Codec & movie locators | `7,228` Codec calls 0 missed; `21/21` movie calls valid |
| Area-transition cards (`cache.hpk`) | [`../work/full_loc/telop_patch_report.json`](../work/full_loc/telop_patch_report.json): 156 framing valid, 61/61 textures (88 files / 243 refs) ≤ original size |
| Enemy/generic voices (`vox.dat`) | [`../work/full_loc/vox_inplace_report.json`](../work/full_loc/vox_inplace_report.json): `3,376/3,462` in-place byte-exact (incl. `1,555/1,555` `ENE_*`), 86 expanded tail streams referenced |

## 5. Verification Boundaries

- Original retail `.cia` (`3,122,803,008 B`) is always accessed read-only.
- `v1` passed real 3DS hardware testing (2026-11-28); `v2 → v5` completed full offline verification above and await final hardware spot checks for enemy interrogation/alert voices and the prologue bridge scene.
