#!/usr/bin/env python3
"""
In-place patcher for /vox.dat in Metal Gear Solid 3D: Snake Eater (JP -> CHS).

Root cause fixed:
- Previously, Stage B of build_full_patch.py appended all 3,462 localized vox.dat streams
  to the end of vox.dat while leaving all original Japanese streams intact at sectors
  0x0000..0xE9E9, and only updated GCX `0A <0x20xxxxxx>` locators.
- Generic enemy soldier voices (all 1,555 ENE_* interrogation, alert, spotted, all-clear lines)
  are NOT called via GCX `0A <0x20xxxxxx>` literals, so the game kept playing the original
  Japanese streams at the front of vox.dat!
- 3,376 / 3,462 localized streams (including 1,555 / 1,555 ENE_* streams!) have the exact same
  chunk sequence and fit strictly within their original sector slots with zero overlaps.
- The remaining 86 streams that grew by 1-6 sectors are 100% referenced via GCX `0A <0x20xxxxxx>`
  (verified: 86/86 referenced, 0 still referencing old sectors) and remain at the tail untouched.

Result:
- Exact same vox.dat byte size (141,039,616 B)
- Zero changes required to sdvoxtable.txt, codec.dat, demo.dat, movie.dat, or stage/*.gcx!
"""

from __future__ import annotations

import argparse
import json
import pathlib
import struct
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from build_area_telop_patch import read_cci_romfs_map  # noqa: E402

DEFAULT_CCI = pathlib.Path("build/Metal Gear Solid 3D - Snake Eater (CHS)_v4.cci")
DEFAULT_OUT = pathlib.Path("work/full_loc/vox_patch_out/vox.dat")
DEFAULT_REPORT = pathlib.Path("work/full_loc/vox_inplace_report.json")


def read_stream_info(f, base_off: int, sec: int, total_sz: int) -> tuple[list[int], int]:
    """Return (chunk_cids, raw_byte_length_including_0xF0_terminator)."""
    cids: list[int] = []
    pos = 0
    while True:
        abs_p = base_off + sec * 0x800 + pos
        if sec * 0x800 + pos + 16 > total_sz:
            raise ValueError(f"OOB reading vox stream @sec=0x{sec:x}+0x{pos:x}")
        f.seek(abs_p)
        cid, csz, _, _ = struct.unpack("<IIII", f.read(16))
        cids.append(cid)
        if cid == 0xF0:
            return cids, pos + 16
        if csz < 0x10 or pos + csz > 0x200000:
            raise ValueError(f"Invalid chunk in vox stream @sec=0x{sec:x}+0x{pos:x}: cid=0x{cid:x} csz=0x{csz:x}")
        pos += csz


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--cci", type=pathlib.Path, default=DEFAULT_CCI)
    ap.add_argument("--out", type=pathlib.Path, default=DEFAULT_OUT)
    ap.add_argument("--report", type=pathlib.Path, default=DEFAULT_REPORT)
    args = ap.parse_args()

    assert args.cci.exists(), f"Missing CCI: {args.cci}"
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.report.parent.mkdir(parents=True, exist_ok=True)

    with args.cci.open("rb") as f:
        files = read_cci_romfs_map(f)
        to, ts = files["sound/table/sdvoxtable.txt"]
        f.seek(to)
        vtxt = f.read(ts).decode("ascii", "replace").splitlines()

        orig_lines = [ln for ln in vtxt if not ln.endswith("_CN") and ln.strip()]
        cn_lines = [ln for ln in vtxt if ln.endswith("_CN")]
        orig_map: dict[str, int] = {}
        for ln in orig_lines:
            ps = ln.split("\t")
            if len(ps) >= 3:
                orig_map[ps[2].strip()] = int(ps[0], 16)

        orig_secs = sorted(
            {int(ln.split("\t")[0], 16) for ln in orig_lines if int(ln.split("\t")[0], 16) != 0xFFFFFFFF}
        )
        next_sec = {orig_secs[i]: orig_secs[i + 1] for i in range(len(orig_secs) - 1)}
        # First CN sector appended after original vox.dat
        first_cn_sec = min(int(ln.split("\t")[0], 16) for ln in cn_lines)
        next_sec[orig_secs[-1]] = first_cn_sec

        vo, vs = files["vox.dat"]
        print(f"Loading vox.dat ({vs:,d} B) from {args.cci.name}...")
        f.seek(vo)
        vox_buf = bytearray(f.read(vs))
        assert len(vox_buf) == vs

        inplace_count = 0
        ene_inplace = 0
        grown_count = 0
        ene_grown = 0
        grown_list = []

        for ln in cn_lines:
            ps = ln.split("\t")
            nsec = int(ps[0], 16)
            bc = ps[2].strip()[:-3]
            osec = orig_map.get(bc)
            assert osec is not None, f"Missing original sector for {bc}"

            ocids, oraw = read_stream_info(f, vo, osec, vs)
            ncids, nraw = read_stream_info(f, vo, nsec, vs)
            assert ocids == ncids, f"Chunk shape mismatch for {bc}: {ocids} != {ncids}"

            os_secs = (oraw + 0x7FF) // 0x800
            ns_secs = (nraw + 0x7FF) // 0x800
            if ns_secs <= os_secs:
                assert osec + ns_secs <= next_sec[osec], (
                    f"Sector overlap for {bc}: 0x{osec:x}+{ns_secs} > 0x{next_sec[osec]:x}"
                )
                src_off = nsec * 0x800
                dst_off = osec * 0x800
                slot_bytes = os_secs * 0x800
                vox_buf[dst_off : dst_off + nraw] = vox_buf[src_off : src_off + nraw]
                # Zero-pad remainder of the original sector allocation
                if nraw < slot_bytes:
                    vox_buf[dst_off + nraw : dst_off + slot_bytes] = b"\x00" * (slot_bytes - nraw)
                inplace_count += 1
                if bc.startswith("# ENE_"):
                    ene_inplace += 1
            else:
                grown_count += 1
                if bc.startswith("# ENE_"):
                    ene_grown += 1
                grown_list.append({"name": bc, "orig_sec": f"0x{osec:04X}", "cn_sec": f"0x{nsec:05X}", "orig_secs": os_secs, "cn_secs": ns_secs})

    assert len(vox_buf) == vs, "vox.dat size changed!"
    assert ene_grown == 0, f"Unexpected ENE_* growth: {ene_grown}"
    args.out.write_bytes(vox_buf)

    # Readback verification on ENE_011_03 (0x05D9), ENE_140_01 (0x07BF), ENE_065_02 (0x06B0)
    with args.out.open("rb") as vf:
        for label, osec, nsec in [("ENE_011_03", 0x05D9, 0xEE08), ("ENE_140_01", 0x07BF, 0xEFEE), ("ENE_065_02", 0x06B0, 0xEEDF)]:
            _, nraw = read_stream_info(vf, 0, nsec, vs)
            vf.seek(osec * 0x800)
            o_bytes = vf.read(nraw)
            vf.seek(nsec * 0x800)
            n_bytes = vf.read(nraw)
            assert o_bytes == n_bytes, f"Readback mismatch for {label}!"
            print(f"  [PASS] {label} @ orig 0x{osec:04X} == CN 0x{nsec:05X} ({nraw} B exact match)")

    report = {
        "total_cn_streams": len(cn_lines),
        "inplace_patched": inplace_count,
        "ene_inplace_patched": ene_inplace,
        "kept_at_tail_grown": grown_count,
        "ene_grown": ene_grown,
        "vox_bytes": len(vox_buf),
        "grown_samples": grown_list[:20],
    }
    args.report.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[DONE] Wrote {args.out} ({len(vox_buf):,d} B)")
    print(f"  in-place patched: {inplace_count}/{len(cn_lines)} (ENE_*: {ene_inplace}), grown at tail: {grown_count}")


if __name__ == "__main__":
    main()
