# Technical Documentation

[简体中文](技术文档.md) | **English**

## 1. Verified Container & Crypto Parameters

- **Source file**: `Metal Gear Solid 3D - Snake Eater (Japan).cia` (`3,122,803,008` B, SHA-256 `c08e3e103d2a0571abb4fb7e89dd5d0450d23d0871d5ef35fdb42cac5ff8d335`)
- **CIA header**: `HdrSize=0x2020`, `Cert=0xA00`, `Tik=0x350`, `TMD=0xB64`, `Meta=0x0`, `ContentTotal=3,122,788,352`
- **TMD**: `TitleID=000400000007A000`, `TitleVer=0`, `ContentCount=2`

| Content | ID | Product Code | Size (Bytes) | CIA Crypto | NCCH Offset | NCCH Flags | Note |
|---|---|---|---|---|---|---|---|
| `Content[0]` (Game CXI) | `00000000` | `CTR-P-AMGJ` | `3,121,878,528` | `False` | `0x3940` | `0000000001030000` | Standard `slot 0x2C` (`NoCrypto=False`, `FixedKey=False`, `SeedCrypto=False`) |
| `Content[1]` (Manual CFA) | `00000001` | `CTR-P-CTAP` | `909,824` | `False` | Follows CXI | `Flags7=0x00` | `NoCrypto=False` |

Partition layout inside `Content[0]` (relative to NCCH `0x3940`, `MediaUnit=0x200`):
- `ExHeader`: `offset=0x200`, `declared_size=0x400` (`AppName='MGS-SE3D'`)
- `ExeFS`: `offset=0xC00`, `size=0x53CA00` (`.code` `5,263,616` B, BLZ-decompressed `8,478,720` B; plus `banner`, `icon`, `logo`)
- `RomFS`: `offset=0x53D600`, `size=0xB9C04000` (**187 dirs / 917 files**, payload `3,091,960,411` B)

## 2. Verified RomFS Architecture & Text/Font Mechanics

| Path / Family | Count / Scale | Verified Format & Structure |
|---|---|---|
| `/ui/**/*.la2` | 232 files (`13.43 MB`) | Standard 3DS **`darc`** container (BOM `0xFEFF`, 4 B align for `.bclyt`/`.bclan`, 128 B align for `.bclim`/`.bcfnt`). `BCLIM` textures mostly use `fmt=13 A4` / `fmt=12 L4` PICA200 8×8 Morton tiles padded to `next_pow2`. |
| `/ui/scene/title_j.la2`, `common_j.la2` | Title & common UI buttons | `title_j.la2`: 10 English menu textures; `common_j.la2`: 44 Japanese/English button textures. |
| `/vox.dat` / `/demo.dat` / `/movie.dat` | `122.6 MB` / `773.0 MB` / `227 KB` | **MGS3 chunked stream**: 48 B header + `type=0x04` subtitle chunks + `0xF0` end marker. Each `0x04` chunk stores `fon_rel_in_chunk - 0x18` at `+0x10`, followed by subtitle records and `u32 fon_bytes + 64B*N` (`0x90xx` dynamic kanji). `/movie/mvmovietable` (44 B/entry) tracks `0x10xxxxxx` 2,048 B sector offsets. |
| `/codec.dat`, `scenerio.gcx` | `37.1 MB` / 169 `.gcx` (`30.3 MB`) | Compiled MGS3 `GCX` scripts. Strings XOR-encrypted with 32-bit LCG (`s = s * 0x7D2B89DD + 0xCF9; key = (s >> 15) & 0xFF`, `.code @0x1083E0`). Followed by inline 16×16 2bpp kanji (`0x8C01..0x8FFF`, up to 1,020 per bank).<br>**`codec.dat` locator (`.code @0x002A8BD8..0x002A8C5C`)**: `byte_off = (loc & 0xFFFFFF) << 4`, `read_size = ((loc >> 24) + 1) * 0x2000`. Expanded streams append at EOF (`>= 0x236BCC0`) with `packed_loc` patched back into stage scripts. |
| `/stage/**/*.hpk` | 158 files (`602 MB`) | `[u32 count]` + `[u32 hash, u32 uncomp_size, u32 comp_size, zlib_stream]...` holding stage textures, models, configs, and 61 `0x69xxxxxx` `ETC1A4` area-transition cards. |
| ExeFS `.code` | `8.48 MB` decompressed | Calls `APT:GetSharedFont` (`0x00440000`, 24 refs); `.la2` files ship ASCII/Latin `BCFNT` only. |

## 3. Emulator, LayeredFS & Debug Interfaces

- LayeredFS overrides: `.../user/load/mods/000400000007A000/romfs/` and `.../exefs/`.
- Automated debug interface: `scripting/AzaharRPC.py` (UDP `127.0.0.1:45987`), used only when explicitly approved.
