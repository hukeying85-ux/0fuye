---
name: sticker-square
description: 出一批 1:1 表情包（默认 1080x1080，方形、无 UI、无文字），裁切保留人脸，配总预览图与 manifest。用户说「表情包」「1:1」「方图」时用。
---

# 表情包：1:1 方形

## 规矩

| 项 | 值 |
|---|---|
| 成品尺寸 | **1080×1080**（微信/QQ 表情包被二次压缩后仍清晰） |
| 比例 | 严格 1:1；非方图**裁切**，绝不拉伸 |
| 裁切重心 | 垂直偏上 **42%**（保头不保脚；`imagespec.py` 内置） |
| 内容 | 无 UI、无水印、无文字（文字类梗图另存，不进这一批） |
| 格式 | PNG（无损，表情包通常会被平台再压一次） |
| 总预览图 | 每批 1 张，4 列 |
| 清单 | `manifest.json`，含 sha256 |

## 一条命令

```bash
python3 arena-desk/scripts/imagespec.py demo --in 素材/ --out 表情包/ --kind sticker
```

`--kind sticker` 会输出 PNG 到 `表情包/`，同时写 `manifest.json` 和 `preview.jpg`。
`verify` 会逐张确认是不是精确 1080×1080。

## 现有的真实素材（来自 docs/plan-animate-stickers.md，2026-12-05 核对）

Drive 文件夹 `02-新增PNG10张`（id `1ixK9-mcoiHW2cZjZVdNuxUSGSRJ0MfR_`）里实际只有 **7 张**，
不是 10 张（编号缺 14）。全部 **4264×3536**、3.4–3.6 MB。

⚠️ 4264×3536 是 **1.206:1**，不是 1:1。所以做表情包必然要裁掉左右约 17% ——
这一步必须在台账里写「裁切比例」，别当成原图。

## 动图（GIF / MP4）另算

- 静态批量缩放 / 拼 GIF：Pillow 就够（`imagespec.py` 不做 GIF，需要另写）。
- **真·角色动画**必须上台式机的 ToonCrafter / AnimateDiff，且要在台式机在线时派单；
  细节与踩坑在 `docs/plan-animate-stickers.md`，别在这里重复。

## 验收

```bash
python3 arena-desk/scripts/imagespec.py verify --in 表情包/ --kind sticker
```

`ok: true` 才算完成。如果只有「贴图微动」（整张图缩放/平移），按这条规矩**不算**表情包动图。
