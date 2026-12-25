#!/usr/bin/env python3
"""Build Simplified Chinese UI .la2 patches (common_j.la2, option_j.la2, playdata_j.la2).

Strictly obeys:
- English UI textures remain untouched.
- Glyphs <= 12px use Fusion-Pixel (10px or 12px); >12px use HarmonyOS Sans SC.
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path
from PIL import Image, ImageDraw

sys.path.insert(0, str(Path(__file__).resolve().parent))
import darc_bclim as db  # noqa: E402
import mgs3_codec as mc  # noqa: E402


def render_label_bclim(
    text: str,
    orig_bclim: bytes,
    font_path: Path,
    font_size: int,
    align: str = "center",
    pad_x: int = 3,
    fixed_y: int | None = None,
) -> bytes:
    orig_im, meta = db.decode_bclim(orig_bclim)
    w, h = meta.width, meta.height
    canvas = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    font = mc.get_font(font_path, font_size)

    # Measure text bbox
    tmp = Image.new("RGBA", (w * 2, h * 2), (0, 0, 0, 0))
    td = ImageDraw.Draw(tmp)
    td.text((0, 0), text, fill=(255, 255, 255, 255), font=font)
    bb = tmp.getbbox()
    if bb is None:
        return orig_bclim
    tw = bb[2] - bb[0]
    th = bb[3] - bb[1]

    if fixed_y is not None and tw <= w - 2:
        if align == "left":
            dx = pad_x
        elif align == "right":
            dx = max(0, w - tw - pad_x)
        else:
            dx = max(0, (w - tw) // 2)
        ImageDraw.Draw(canvas).text((dx, fixed_y), text, fill=(255, 255, 255, 255), font=font)
        return db.encode_bclim(canvas, orig_bclim)

    crop = tmp.crop(bb)

    if tw > w - 2:
        # Fit horizontally while preserving crispness if slightly wide
        crop = crop.resize((max(1, w - 2), th), Image.Resampling.BILINEAR)
        tw = crop.width

    if align == "left":
        dx = pad_x
    elif align == "right":
        dx = max(0, w - tw - pad_x)
    else:
        dx = max(0, (w - tw) // 2)

    # Match original vertical center of bbox if possible
    orig_alpha = orig_im.split()[3]
    obb = orig_alpha.getbbox()
    if obb:
        orig_cy = (obb[1] + obb[3]) // 2
        dy = max(0, min(h - th, orig_cy - th // 2))
    else:
        dy = max(0, (h - th) // 2)

    canvas.paste(crop, (dx, dy))
    return db.encode_bclim(canvas, orig_bclim)


def render_opt_key_bclim(orig_bclim: bytes) -> bytes:
    _, meta = db.decode_bclim(orig_bclim)
    w, h = meta.width, meta.height
    canvas = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(canvas)
    font = mc.get_font(mc.PIXEL_FONT_10, 10)

    left_rows = [
        (1, 2, "站立状态："),
        (14, 3, "移动"),
        (27, 2, "动作"),
        (40, 2, "切换装备"),
        (53, 1, "切换武器"),
        (66, 2, "切换姿势"),
        (79, 2, "视角操作"),
        (92, 32, "生存菜单"),
        (105, 1, "举枪瞄准"),
        (118, 2, "攻击"),
        (131, 2, "重置视角方向"),
        (144, 2, "近战攻击/CQC"),
        (157, 2, "翻滚"),
        (170, 1, "举枪瞄准中："),
        (183, 1, "装备选择窗口"),
        (197, 1, "长按："),
        (209, 2, "切换射击模式"),
        (222, 1, "武器选择窗口"),
        (235, 3, "蹲下/匍匐"),
    ]
    right_rows = [
        (1, 130, "重置角色朝向", "left"),
        (14, 254, "长按：", "right"),
        (27, 131, "站立状态：近战攻击/CQC", "left"),
        (40, 130, "举枪瞄准中：射击", "left"),
        (105, 130, "重置角色朝向", "left"),
        (131, 130, "重置视角方向", "left"),
        (157, 131, "移动", "left"),
    ]

    for y, x, txt in left_rows:
        draw.text((x, y), txt, fill=(255, 255, 255, 255), font=font)
    for y, x, txt, al in right_rows:
        if al == "right":
            tw = int(font.getlength(txt))
            draw.text((max(130, x - tw), y), txt, fill=(255, 255, 255, 255), font=font)
        else:
            draw.text((x, y), txt, fill=(255, 255, 255, 255), font=font)

    return db.encode_bclim(canvas, orig_bclim)


COMMON_J_TRANSLATIONS: dict[str, tuple[str, Path, int, str]] = {
    "timg/cmd_txt_close.bclim": ("关闭", mc.PIXEL_FONT_12, 12, "center"),
    "timg/cmd_txt_continue.bclim": ("继续", mc.PIXEL_FONT_12, 12, "center"),
    "timg/cmd_txt_delete_all_data.bclim": ("删除存档", mc.PIXEL_FONT_12, 12, "center"),
    "timg/cmd_txt_exit.bclim": ("返回标题画面", mc.PIXEL_FONT_12, 12, "center"),
    "timg/cmd_txt_initialize.bclim": ("初始化", mc.PIXEL_FONT_10, 10, "center"),
    "timg/cmd_txt_no.bclim": ("否", mc.PIXEL_FONT_12, 12, "center"),
    "timg/cmd_txt_return.bclim": ("返回", mc.PIXEL_FONT_12, 12, "center"),
    "timg/cmd_txt_yes.bclim": ("是", mc.PIXEL_FONT_12, 12, "center"),
    "timg/use_txt_use.bclim": ("使用", mc.PIXEL_FONT_12, 12, "center"),
}

PLAYDATA_J_TRANSLATIONS: dict[str, tuple[str, Path, int, str]] = {
    "timg/tog_txt_now.bclim": ("当前", mc.PIXEL_FONT_12, 12, "center"),
    "timg/tog_txt_total.bclim": ("综合", mc.PIXEL_FONT_12, 12, "center"),
    # tog_txt_title.bclim ('称号') kept untouched
}

OPTION_J_TRANSLATIONS: dict[str, tuple[str, Path, int, str]] = {
    "timg/opt_txt_01.bclim": ("摇杆灵敏度", mc.PIXEL_FONT_10, 10, "left"),
    "timg/opt_txt_02.bclim": ("常规视角：操作", mc.PIXEL_FONT_10, 10, "left"),
    "timg/opt_txt_03.bclim": ("常规视角：速度", mc.PIXEL_FONT_10, 10, "left"),
    "timg/opt_txt_04.bclim": ("TPS视角：操作", mc.PIXEL_FONT_10, 10, "left"),
    "timg/opt_txt_05.bclim": ("TPS视角：速度", mc.PIXEL_FONT_10, 10, "left"),
    "timg/opt_txt_06.bclim": ("FPS视角：操作", mc.PIXEL_FONT_10, 10, "left"),
    "timg/opt_txt_07.bclim": ("FPS视角：速度", mc.PIXEL_FONT_10, 10, "left"),
    "timg/opt_txt_08.bclim": ("视角切换时的移动方向", mc.PIXEL_FONT_10, 10, "left"),
    "timg/opt_txt_09.bclim": ("扩展摇杆", mc.PIXEL_FONT_10, 10, "left"),
    "timg/opt_txt_10.bclim": ("武器切换设置", mc.PIXEL_FONT_10, 10, "left"),
    "timg/opt_txt_11.bclim": ("装备切换设置", mc.PIXEL_FONT_10, 10, "left"),
    "timg/opt_txt_12.bclim": ("动作图标显示", mc.PIXEL_FONT_10, 10, "left"),
    "timg/opt_txt_13.bclim": ("命中特效显示", mc.PIXEL_FONT_10, 10, "left"),
    "timg/opt_txt_14.bclim": ("出血特效显示", mc.PIXEL_FONT_10, 10, "left"),
    "timg/opt_txt_15.bclim": ("字幕显示", mc.PIXEL_FONT_10, 10, "left"),
    "timg/opt_txt_16.bclim": ("右摇杆(R)灵敏度", mc.PIXEL_FONT_10, 10, "left"),
}

RESULT_J_TRANSLATIONS: dict[str, tuple[str, Path, int, str]] = {
    "timg/res_txt_difficulty.bclim": ("难度", mc.PIXEL_FONT_10, 10, "left"),
    "timg/res_txt_playtime.bclim": ("游玩时间", mc.PIXEL_FONT_10, 10, "left"),
    "timg/res_txt_save.bclim": ("存档次数", mc.PIXEL_FONT_10, 10, "left"),
    "timg/res_txt_continue.bclim": ("续关次数", mc.PIXEL_FONT_10, 10, "left"),
    "timg/res_txt_phase.bclim": ("危险阶段次数", mc.PIXEL_FONT_10, 10, "left"),
    "timg/res_txt_murder.bclim": ("杀伤人数", mc.PIXEL_FONT_10, 10, "left"),
    "timg/res_txt_injury.bclim": ("重伤次数", mc.PIXEL_FONT_10, 10, "left"),
    "timg/res_txt_totaldamage.bclim": ("总伤害量", mc.PIXEL_FONT_10, 10, "left"),
    "timg/res_txt_life.bclim": ("生命回复剂使用数", mc.PIXEL_FONT_10, 10, "left"),
    "timg/res_txt_capture.bclim": ("捕获的动植物种类", mc.PIXEL_FONT_10, 10, "left"),
    "timg/res_txt_meal.bclim": ("食用食粮的次数", mc.PIXEL_FONT_10, 10, "left"),
    "timg/res_txt_special.bclim": ("使用的特殊道具", mc.PIXEL_FONT_10, 10, "left"),
    "timg/res_txt_clear.bclim": ("通关次数", mc.PIXEL_FONT_10, 10, "left"),
    "timg/res_txt_specialclear.bclim": ("使用特殊道具通关次数", mc.PIXEL_FONT_10, 10, "left"),
}

BACKPACK_J_TRANSLATIONS: dict[str, tuple[str, Path, int, str]] = {
    "timg/tog_txt_equip.bclim": ("装备品", mc.PIXEL_FONT_10, 10, "center"),
    "timg/tog_txt_exchange.bclim": ("选择", mc.PIXEL_FONT_10, 10, "center"),
    "timg/tog_txt_food.bclim": ("食粮", mc.PIXEL_FONT_10, 10, "center"),
    "timg/tog_txt_gun.bclim": ("枪械", mc.PIXEL_FONT_10, 10, "center"),
    "timg/tog_txt_key.bclim": ("贵重品", mc.PIXEL_FONT_10, 10, "center"),
    "timg/tog_txt_others.bclim": ("其他", mc.PIXEL_FONT_10, 10, "center"),
    "timg/tog_txt_remove.bclim": ("卸下", mc.PIXEL_FONT_10, 10, "center"),
    "timg/tog_txt_replace.bclim": ("排序", mc.PIXEL_FONT_10, 10, "center"),
    "timg/tog_txt_supply.bclim": ("消耗品", mc.PIXEL_FONT_10, 10, "center"),
}

CAMOUFLAGE_J_TRANSLATIONS: dict[str, tuple[str, Path, int, str]] = {
    "timg/trm_txt_cut.bclim": ("决定", mc.PIXEL_FONT_10, 10, "center"),
}

COMMON_BASE_TRANSLATIONS: dict[str, tuple[str, Path, int, str]] = {
    "timg/cmd_txt_back.bclim": ("返回", mc.PIXEL_FONT_10, 10, "center"),
    "timg/cmd_txt_cease.bclim": ("取消", mc.PIXEL_FONT_10, 10, "center"),
    "timg/cmd_txt_ff.bclim": ("快进", mc.PIXEL_FONT_10, 10, "center"),
}

CONFIRM_LAYOUT_TRANSLATIONS: dict[str, tuple[str, Path, int, str]] = {
    "timg/cmd_txt_yes.bclim": ("是", mc.PIXEL_FONT_12, 12, "center"),
    "timg/cmd_txt_no.bclim": ("否", mc.PIXEL_FONT_12, 12, "center"),
}

HARMONY_BLACK = Path(os.environ.get("MGS3D_FONT_DIR", "assets/fonts")) / "HarmonyOS_Sans_SC_Black.ttf"


def _render_char_mask(ch: str, font_path: Path, size: int, scale_x: float, target_h: int) -> Image.Image:
    font = mc.get_font(font_path, size)
    tmp = Image.new("L", (size * 2, size * 2), 0)
    ImageDraw.Draw(tmp).text((4, 4), ch, fill=255, font=font)
    bb = tmp.getbbox()
    assert bb is not None
    crop = tmp.crop(bb)
    cw, ch_h = crop.size
    nh = target_h
    nw = max(1, int(round(cw * (nh / ch_h) * scale_x)))
    return crop.resize((nw, nh), Image.Resampling.LANCZOS)


def _paste_shadowed_mask(
    canvas: Image.Image,
    mask: Image.Image,
    x: int,
    y: int,
    *,
    top_rgb: tuple[int, int, int],
    bot_rgb: tuple[int, int, int],
    shadow_dy: int = 1,
    shadow_dx: int = 0,
    shadow_alpha: int = 235,
) -> None:
    mw, mh = mask.size
    if shadow_dy or shadow_dx:
        sh = Image.new("RGBA", (mw, mh), (0, 0, 0, 0))
        sh_px = sh.load()
        m_px = mask.load()
        for py in range(mh):
            for px in range(mw):
                a = (m_px[px, py] * shadow_alpha) // 255
                if a:
                    sh_px[px, py] = (0, 0, 0, a)
        canvas.alpha_composite(sh, (x + shadow_dx, y + shadow_dy))

    fg = Image.new("RGBA", (mw, mh), (0, 0, 0, 0))
    fg_px = fg.load()
    m_px = mask.load()
    for py in range(mh):
        t = py / max(1, mh - 1)
        r = int(round(top_rgb[0] * (1 - t) + bot_rgb[0] * t))
        g = int(round(top_rgb[1] * (1 - t) + bot_rgb[1] * t))
        b = int(round(top_rgb[2] * (1 - t) + bot_rgb[2] * t))
        for px in range(mw):
            a = m_px[px, py]
            if a:
                fg_px[px, py] = (r, g, b, a)
    canvas.alpha_composite(fg, (x, y))


def render_title_logo_bclim(orig_bclim: bytes, qa_out: Path | None = None) -> bytes:
    """Render 332x64 ETC1A4 MGS3D title logo: original METAL GEAR SOLID + 3D, bottom '合金装备：食蛇者 | metalmouse汉化'."""
    orig_im, meta = db.decode_bclim(orig_bclim)
    w, h = meta.width, meta.height
    assert (w, h, meta.fmt) == (332, 64, 11)

    canvas = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    # Preserve top rows (y < 48: TACTICAL ESPIONAGE ACTION + METAL GEAR SOLID) and right 3D badge (x >= 224)
    canvas.paste(orig_im.crop((0, 0, w, 48)), (0, 0))
    canvas.paste(orig_im.crop((224, 48, w, h)), (224, 48))

    # Bottom-left subtitle: "合金装备：食蛇者" (shared TrueType baseline, crisp 12px bold white + 1px shadow)
    sub_font = mc.get_font(mc.HARMONY_BOLD, 12)
    tmp_sub = Image.new("L", (180, 24), 0)
    td = ImageDraw.Draw(tmp_sub)
    td.text((4, 4), "合金装备", fill=255, font=sub_font)
    w1 = int(round(sub_font.getlength("合金装备")))
    # Tighten fullwidth colon padding slightly for balanced typography
    colon_x = 4 + w1 + 2
    # Draw ':' centered tightly in 4px advance slot at the exact same y=4 baseline
    tmp_col = Image.new("L", (24, 24), 0)
    ImageDraw.Draw(tmp_col).text((4, 4), "：", fill=255, font=sub_font)
    col_bb = tmp_col.getbbox()
    if col_bb is not None:
        tmp_sub.paste(tmp_col.crop((col_bb[0], 0, col_bb[2], 24)), (colon_x, 0))
        cw_col = col_bb[2] - col_bb[0]
    else:
        cw_col = 2
    part2_x = colon_x + cw_col + 2
    td.text((part2_x, 4), "食蛇者", fill=255, font=sub_font)
    sub_bb = tmp_sub.getbbox()
    assert sub_bb is not None
    sub_mask = tmp_sub.crop(sub_bb)
    sub_x = 3
    sub_y = 49 + max(0, (11 - sub_mask.height) // 2)
    _paste_shadowed_mask(
        canvas, sub_mask, sub_x, sub_y,
        top_rgb=(255, 255, 255), bot_rgb=(245, 245, 245),
        shadow_dy=1, shadow_dx=0, shadow_alpha=185,
    )

    # Bottom-right signature: tactical green accent bar + "metalmouse汉化" (aligned right edge to x=221)
    sig_font = mc.get_font(mc.HARMONY_MEDIUM, 12)
    sig_txt = "metalmouse汉化"
    tmp_sig = Image.new("L", (160, 24), 0)
    ImageDraw.Draw(tmp_sig).text((4, 4), sig_txt, fill=255, font=sig_font)
    sbb = tmp_sig.getbbox()
    assert sbb is not None
    sig_mask = tmp_sig.crop(sbb)
    sig_x = 221 - sig_mask.width
    sig_y = 49 + max(0, (11 - sig_mask.height) // 2)
    # Green accent bar matching original 3D badge hue
    bar_x = sig_x - 6
    assert sub_x + sub_mask.width + 4 <= bar_x, (
        f"Subtitle overlaps signature bar: {sub_x + sub_mask.width} vs {bar_x}"
    )
    ImageDraw.Draw(canvas).rectangle([bar_x, 51, bar_x + 2, 60], fill=(0, 0, 0, 185))
    ImageDraw.Draw(canvas).rectangle([bar_x, 50, bar_x + 2, 59], fill=(0, 148, 68, 255))
    _paste_shadowed_mask(
        canvas, sig_mask, sig_x, sig_y,
        top_rgb=(252, 255, 252), bot_rgb=(238, 242, 240),
        shadow_dy=1, shadow_dx=0, shadow_alpha=185,
    )

    encoded = db.encode_bclim(canvas, orig_bclim, preserve_x_ge=224, preserve_y_lt=48)
    assert len(encoded) == len(orig_bclim)

    if qa_out is not None:
        redec, _ = db.decode_bclim(encoded)
        sc = 2
        ow, oh = w * sc, h * sc
        o2 = orig_im.resize((ow, oh), Image.Resampling.NEAREST)
        r2 = redec.resize((ow, oh), Image.Resampling.NEAREST)
        qa = Image.new("RGBA", (ow + 24, oh * 4 + 90), (18, 22, 18, 255))
        dr = ImageDraw.Draw(qa)
        blocks = [
            ("ORIGINAL (dark bg, 2x)", o2, (14, 18, 14, 255), 18),
            ("CN + metalmouse汉化 ETC1A4 (dark bg, 2x)", r2, (14, 18, 14, 255), oh + 38),
            ("ORIGINAL (FOX mid-grey bg, 2x)", o2, (108, 114, 108, 255), oh * 2 + 58),
            ("CN + metalmouse汉化 ETC1A4 (FOX mid-grey bg, 2x)", r2, (108, 114, 108, 255), oh * 3 + 78),
        ]
        for label, im2, bg_col, yy in blocks:
            dr.text((12, yy - 14), label, fill=(210, 230, 215, 255))
            dr.rectangle([12, yy, 12 + ow, yy + oh], fill=bg_col)
            qa.alpha_composite(im2, (12, yy))
        qa_out.parent.mkdir(parents=True, exist_ok=True)
        qa.save(qa_out)
        print(f"Wrote Title LOGO QA -> {qa_out}")

    return encoded


def build_patched_la2(
    orig_bytes: bytes,
    label_map: dict[str, tuple[str, Path, int, str]],
    patch_opt_key: bool = False,
    pad_x: int = 3,
    fixed_y: int | None = None,
) -> bytes:
    arc = db.parse_darc(orig_bytes)
    overrides: dict[str, bytes] = {}
    for ent in arc.entries:
        if ent.is_dir:
            continue
        if ent.full_path in label_map:
            txt, fp, fsz, al = label_map[ent.full_path]
            overrides[ent.full_path] = render_label_bclim(
                txt, ent.payload, fp, fsz, align=al, pad_x=pad_x, fixed_y=fixed_y
            )
        elif patch_opt_key and ent.full_path == "timg/opt_txt_key.bclim":
            overrides[ent.full_path] = render_opt_key_bclim(ent.payload)
    return db.build_darc(arc, overrides)


def build_ui_qa_sheet(pairs: list[tuple[str, bytes, bytes]], out_png: Path) -> None:
    cell_w = 780
    row_h = 34
    # Handle tall opt_txt_key separately at bottom
    normal = [(n, o, p) for n, o, p in pairs if db.parse_bclim_meta(o).height <= 64]
    tall = [(n, o, p) for n, o, p in pairs if db.parse_bclim_meta(o).height > 64]
    h = 20 + len(normal) * row_h + sum(db.parse_bclim_meta(o).height + 30 for _, o, _ in tall)
    canvas = Image.new("RGBA", (cell_w + 20, max(200, h)), (28, 32, 38, 255))
    draw = ImageDraw.Draw(canvas)

    y = 12
    for name, ob, pb in normal:
        oim, om = db.decode_bclim(ob)
        pim, _ = db.decode_bclim(pb)
        draw.text((10, y + 4), f"{name} ({om.width}x{om.height})", fill=(170, 190, 215, 255))
        draw.rectangle([220, y, 220 + om.width, y + om.height], outline=(70, 76, 84, 255), fill=(16, 18, 22, 255))
        canvas.alpha_composite(oim, (220, y))
        draw.rectangle([220 + max(100, om.width + 12), y, 220 + max(100, om.width + 12) + om.width, y + om.height], outline=(90, 140, 95, 255), fill=(16, 18, 22, 255))
        canvas.alpha_composite(pim, (220 + max(100, om.width + 12), y))
        y += max(row_h, om.height + 10)

    for name, ob, pb in tall:
        oim, om = db.decode_bclim(ob)
        pim, _ = db.decode_bclim(pb)
        draw.text((10, y), f"{name} ({om.width}x{om.height}) BEFORE / AFTER", fill=(170, 190, 215, 255))
        y += 18
        draw.rectangle([10, y, 10 + om.width, y + om.height], fill=(16, 18, 22, 255))
        canvas.alpha_composite(oim, (10, y))
        draw.rectangle([280, y, 280 + om.width, y + om.height], fill=(16, 18, 22, 255))
        canvas.alpha_composite(pim, (280, y))
        y += om.height + 12

    out_png.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(out_png)


def _load_ui_orig_bytes(sample_path: Path, rom_rel: str, cci_path: Path) -> bytes:
    if sample_path.is_file():
        return sample_path.read_bytes()
    import inspect_3ds as i3d  # noqa: E402

    rom_key = "/" + rom_rel.lstrip("/")
    with cci_path.open("rb") as f:
        _, _, parts = i3d.parse_container_partitions(f, cci_path)
        info = i3d.parse_ncch_header(f, parts[0])
        _, files = i3d.parse_romfs_tree(f, info, None)
        fmap = {p: (o, s) for p, o, s in files}
        off, sz = fmap[rom_key]
        data = i3d.read_section(f, info, info.romfs_off, 3, off, sz, None)
    sample_path.parent.mkdir(parents=True, exist_ok=True)
    sample_path.write_bytes(data)
    return data


def build_ui_patches(
    out_root: Path,
    cci_path: Path = Path("Metal Gear Solid 3D - Snake Eater (Japan).cci"),
    qa_png: Path | None = None,
) -> None:
    qa_pairs: list[tuple[str, bytes, bytes]] = []

    jobs = [
        ("work/samples/common_j.la2", "ui/menu/common_j.la2", COMMON_J_TRANSLATIONS, False, 3, None),
        ("work/samples/playdata_j.la2", "ui/scene/playdata_j.la2", PLAYDATA_J_TRANSLATIONS, False, 3, None),
        ("work/samples/option_j.la2", "ui/menu/sv/option_j.la2", OPTION_J_TRANSLATIONS, True, 3, None),
        ("work/samples/result_j.la2", "ui/scene/result_j.la2", RESULT_J_TRANSLATIONS, False, 2, 3),
        ("work/samples/backpack_j.la2", "ui/menu/sv/backpack_j.la2", BACKPACK_J_TRANSLATIONS, False, 3, 3),
        ("work/samples/camouflage_j.la2", "ui/menu/sv/camouflage_j.la2", CAMOUFLAGE_J_TRANSLATIONS, False, 3, 3),
        ("work/samples/common.la2", "ui/menu/common.la2", COMMON_BASE_TRANSLATIONS, False, 3, None),
        ("work/samples/layout.la2", "ui/menu/confirmation_window/layout.la2", CONFIRM_LAYOUT_TRANSLATIONS, False, 3, None),
    ]
    for src_rel, rom_rel, tmap, has_key, px, fy in jobs:
        orig_b = _load_ui_orig_bytes(Path(src_rel), rom_rel, cci_path)
        new_b = build_patched_la2(orig_b, tmap, patch_opt_key=has_key, pad_x=px, fixed_y=fy)
        assert len(new_b) == len(orig_b), f"{rom_rel} size changed: {len(orig_b)} -> {len(new_b)}"
        dst = out_root / rom_rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_bytes(new_b)

        orig_arc = db.parse_darc(orig_b)
        new_arc = db.parse_darc(new_b)
        orig_map = {e.full_path: e.payload for e in orig_arc.entries if not e.is_dir}
        new_map = {e.full_path: e.payload for e in new_arc.entries if not e.is_dir}
        for k in orig_map:
            if k in tmap or (has_key and k == "timg/opt_txt_key.bclim"):
                qa_pairs.append((f"{Path(rom_rel).stem}/{Path(k).stem}", orig_map[k], new_map[k]))
            else:
                assert orig_map[k] == new_map[k], f"Untouched English/other texture altered: {k}"
        print(f"Built UI {rom_rel} ({len(new_b)} bytes, patched {len(tmap) + (1 if has_key else 0)} textures)")

    # Game Title LOGO (/ui/scene/logo.la2 -> timg/mgs3d_title.bclim)
    logo_orig = _load_ui_orig_bytes(Path("work/samples/logo.la2"), "ui/scene/logo.la2", cci_path)
    logo_arc = db.parse_darc(logo_orig)
    orig_title_bclim = next(e.payload for e in logo_arc.entries if e.full_path == "timg/mgs3d_title.bclim")
    new_title_bclim = render_title_logo_bclim(orig_title_bclim, qa_out=Path("work/preview/title_logo_qa.png"))
    logo_new = db.build_darc(logo_arc, {"timg/mgs3d_title.bclim": new_title_bclim})
    assert len(logo_new) == len(logo_orig), f"logo.la2 size changed: {len(logo_orig)} -> {len(logo_new)}"
    logo_new_arc = db.parse_darc(logo_new)
    for oe, ne in zip(logo_arc.entries, logo_new_arc.entries):
        if not oe.is_dir and oe.full_path != "timg/mgs3d_title.bclim":
            assert oe.payload == ne.payload, f"logo.la2 untouched entry altered: {oe.full_path}"
    logo_dst = out_root / "ui/scene/logo.la2"
    logo_dst.parent.mkdir(parents=True, exist_ok=True)
    logo_dst.write_bytes(logo_new)
    print(f"Built UI ui/scene/logo.la2 ({len(logo_new)} bytes, patched mgs3d_title.bclim)")

    if qa_png is not None:
        build_ui_qa_sheet(qa_pairs, qa_png)
        print(f"Wrote UI QA sheet -> {qa_png}")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out-dir", required=True, help="Output romfs root")
    ap.add_argument("--cci", default="Metal Gear Solid 3D - Snake Eater (Japan).cci")
    ap.add_argument("--qa-png", required=True, help="Output before/after QA sheet")
    args = ap.parse_args()
    build_ui_patches(Path(args.out_dir), cci_path=Path(args.cci), qa_png=Path(args.qa_png))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
