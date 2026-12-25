# *Metal Gear Solid: Snake Eater 3D* (JP) Localization Lessons Learned

[简体中文](汉化经验总结.md) | **English**

- **Base**: Nintendo 3DS JP `CTR-P-AMGJ` / Title ID `000400000007A000` (`3,122,803,008 B` retail `.cia`, read-only).
- **Milestones (v1 → v5 Final)**:
  - **v1 (hardware-verified 2026-11-28)**: Standalone decrypted `.cci` (`3,192,571,904 B`, `NoCrypto=True`), 164 localized files, 13,092 unique lines audited.
  - **v2**: Fixed 19 missed `66 E5 B1 34 0A 0x10xxxxxx` movie locators across 11 stage scripts (fixed `kyle_op` black-screen loop).
  - **v3**: Fixed 2,072 missed Codec calls across the full `14000..15000` band (`7,228` total, 0 missed); patched 2 bytes in BLZ `.code` (`0x1460 -> 0x2800`) to stop CG-to-Codec buffer overflow crashes.
  - **v4**: Localized all 61 `0x69xxxxxx` `ETC1A4` area-transition cards inside `stage/*/cache.hpk` (88 files ≤ original size) + 15 B Luma3DS `code.ips`.
  - **v5 (2026-12-20)**: In-place injected `3,376/3,462` `vox.dat` streams (including `1,555/1,555` subtitled `ENE_*` enemy voice lines) with zero size/offset shift.

## 1. 3DS Platform, Containers & SSD-Friendly Pipeline

1. **Read-only streaming decryption**: Never dump the 3.09 GB RomFS to SSD. Decrypt `.cia` → `NoCrypto=True` `.cci` in a single stream (`cia_to_cci.py`) and use NTFS hardlinks for large `.dat` files during LayeredFS development.
2. **Single-pass IVFC `.cci` repacking (`build_cn_cci.py`)**: Compute L3 4 KB SHA-256 hashes on the fly, then finalize L2, L1, Master, NCCH, and NCSD headers in seconds.
3. **Always decompress BLZ `.code`**: Inspecting the 8.48 MB decompressed `.code` directly confirmed inline font bank limits, LCG keys, `codec.dat` shift math, NUL-walk loops, and `0x04` buffer allocations—never guess across games.
4. **Byte-exact `ETC1A4` tile preservation**:
   - Title logo (`logo.la2`) keeps `y < 48` and `x >= 224` (green `3D` badge) untouched, maintaining exact `105,512 B`.
   - Area-transition cards (`cache.hpk`, 61 unique `0x69xxxxxx` textures) keep top Russian + 1 px divider (`y=0..47`) verbatim and re-encode bottom Chinese with a shared olive-gray 4-step ETC1 palette so **88/88 `cache.hpk` archives stay ≤ original size**.
5. **Azahar missing JP applet hang**: Selecting the Circle Pad Pro option calls `000400300000CD02` (`applet 1032`) and loops forever if JP NAND system applets are absent—check `azahar_log.txt` before blaming the localization patch.

## 2. Garbled Glyphs, Fonts & Baseline Alignment

1. **Check `.code` before assuming bank count**: Disassembly of `.code @0x0010A894` proved MGS3D registers `slot[2]` (`0x8C01..0x8FFF`, 1,020) and `slot[4]` (`0x9401..0x97FF`, 1,020) = **2,040 glyphs max** (not PSP MG AC!D 2's 3 banks / 3,060).
2. **Fixed shared baseline for 16×16 2bpp**: Per-glyph bbox vertical centering caused 1–4 px jitter. Fixed baseline (`oy = 0`, `ox = round((16 - font.getlength(ch)) / 2)`) kept all 2,593 glyphs crisp and aligned with zero clipping.
3. **Reclaimed glyph slot collisions**: Any leftover unmigrated Japanese encoding pointing at a reclaimed slot renders garbage. Verify zero stale references remain after slot reuse.
4. **Global glyph-hash OCR**: Deduplicated `298,020` instances into `4,413` unique 64 B glyphs for concurrent Gemini Vision OCR, converging to `13,092` canonical sentences (22.8× reduction).

## 3. Pointers, Relocations & Hardware Stability

1. **Use GCX self-described end**: `exact_end = tail_off + 8 + main_off + main_sz` with invariant `(main_proc[0] & 0xF0) == 0x80`.
2. **`has_interleaved` contiguous `0x80` NUL-walk trap**: 90/169 `.gcx` files interleave `non-0x80` binary structs inside the string pool, while UI code (`.code @0x006B2D34`) walks NUL-terminated strings sequentially. Move **all** `0x80` entries (including untouched ASCII/blanks) together to the tail when appending translations and update every `new_entries[idx]`.
3. **Full-band locator coverage**:
   - `codec.dat` (`37.1 -> 78.9 MB`): match the full `01 <u16 14000..15000> 0A <u32>` band (`0x36..0x3A`, not just `0x37`), plus `6D 23 <u32>` and `11 10 01 xx 0A <u32>`.
   - `movie.dat`: update `mvmovietable` **and** all `66 E5 B1 34 0A <u32 0x10xxxxxx>` locators in stage scripts.
4. **Prefer in-place `vox.dat` injection (v5)**: Because `sdvoxtable.txt` is binary-searched by `sector -> awb_id`, appending `vox.dat` leaves all `1,555` `ENE_*` lines pointing at original JP sectors. Patching `3,376/3,462` compatible streams in place eliminated generic enemy voice misses completely; only 86 genuinely larger streams append to EOF.
5. **`0x04` `extra_mid` lip-sync & heap buffer overflow**: Preserve `extra_mid` via `body_end = 0x14 + chunk_hdr_u32`. Expand `.code @ 0x0063B718` (`0x1460 -> 0x2800`) to prevent unbounded `memcpy` crashes (`PC=0x00115084`) on 51 oversized subtitle chunks (max `7,728 B` vs. new `10,152 B` buffer).
