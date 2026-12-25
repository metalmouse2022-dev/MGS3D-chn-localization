# 工程文档索引

**简体中文** | [English](README.en.md)

- **当前状态**：**v5 终版（v1 已实机通过，v2→v5 全部修复已离线全量校验通过）**——本公开仓库仅收录工具源码、中文技术/复现文档及少量脱敏元数据，不包含任何游戏本体、镜像、字体、完整语料或补丁产物。
- **最近更新日期**：`2026-12-20`
- **项目根入口**：[../README.md](../README.md)

## 推荐阅读顺序

1. **[汉化经验总结.md](汉化经验总结.md)** — 全工程回顾：3DS 特点、2,040 跨 bank 字库、基线对齐、`.code` BLZ 扩容、`ETC1A4` 切图地名与 `vox.dat` 原位回填避坑清单。
2. [技术文档.md](技术文档.md) — 已验证 CIA/NCCH 参数、容器结构、字库与 `.code` 逆向证据。
3. [构建与验证.md](构建与验证.md) — 依赖工具、环境变量、v5 完整复现命令与验证边界。
4. [项目日志.md](项目日志.md) — 按日期记录从立项到 v5 终版的完整迭代与排坑历程。
5. [交接状态.md](交接状态.md) — 当前 v5 终版资产说明与后续维护入口。
6. [项目评估.md](项目评估.md) · [验收标准.md](验收标准.md) · [实施计划.md](实施计划.md) — 立项基线与分阶段标准。

## 核心工具入口

- [../tools/inspect_3ds.py](../tools/inspect_3ds.py) · [../tools/cia_to_cci.py](../tools/cia_to_cci.py) · [../tools/build_cn_cci.py](../tools/build_cn_cci.py) — 3DS 底本只读解析、流式解密转 CCI 与单遍 IVFC 中文 CCI 重封（含 `--patch-sub4-buf`）
- [../tools/darc_bclim.py](../tools/darc_bclim.py) · [../tools/build_ui_patch.py](../tools/build_ui_patch.py) · [../tools/build_area_telop_patch.py](../tools/build_area_telop_patch.py) — `.la2` UI 贴图/LOGO 与 `cache.hpk` 中 61 张 `0x69xxxxxx` `ETC1A4` 切图地名局部无损重绘
- [../tools/build_full_patch.py](../tools/build_full_patch.py) · [../tools/patch_vox_inplace.py](../tools/patch_vox_inplace.py) · [../tools/verify_full_patch.py](../tools/verify_full_patch.py) — 全作 5 大容器回灌（含原位 `vox.dat` 与全频段 `codec.dat`）与 7 项离线回归验证
- [../tools/export_luma_patch.py](../tools/export_luma_patch.py) — 从中文 `.cci` 导出 Luma3DS `code.ips`（15 B）与 RomFS 补丁包
