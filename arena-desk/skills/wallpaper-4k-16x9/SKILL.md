---
name: wallpaper-4k-16x9
description: 出一批 4K 桌面壁纸（3840x2160，16:9），配一张总预览图和 manifest 清单，再原样上传 Google Drive。用户说「出壁纸」「4K 超清」「总预览图」时用。
---

# 壁纸：3840×2160 4K 超清

## 规矩（违反任何一条算失败，不算告警）

| 项 | 值 |
|---|---|
| 成品尺寸 | **3840×2160**，严格 16:9（4096×2160 / 3840×1600 都不算 4K） |
| 缩放 | 只做**等比** LANCZOS；比例不对就**居中裁切**，绝不拉伸 |
| 格式 | JPG（quality 95）或 PNG；不改文件名主干 |
| 总预览图 | 每批 **1 张**，4 列拼版，每格下面写文件名 |
| 清单 | `manifest.json`：sha256 + 尺寸 + 缩放倍数 + 来源 |
| 上传 | 先有 manifest 再上传；上传后按 sha256 对账 |

## 一条命令

```bash
# 全流程：裁切放大 -> 总预览图 -> 校验
python3 arena-desk/scripts/imagespec.py demo --in 素材/ --out 成品4K/ --kind wallpaper

# 只出图
python3 arena-desk/scripts/imagespec.py apply  --in 素材/ --out 成品4K/ --kind wallpaper
# 只拼预览图
python3 arena-desk/scripts/imagespec.py sheet  --in 成品4K/ --out 总预览图.jpg --cols 4
# 只校验（尺寸不精确匹配就 exit 1）
python3 arena-desk/scripts/imagespec.py verify --in 成品4K/ --kind wallpaper
```

引擎：有 Pillow 用 Pillow，没有自动退回 ImageMagick（`magick` / `convert`）。
两个都没有时脚本会直接报错，不会悄悄跳过。

## 素材不够 4K 怎么办

先判断是哪种情况，别一律硬放大：

| 情况 | 做法 |
|---|---|
| 原图 ≥ 3840 宽 | 直接裁切，不要放大（放大只会更糊） |
| 原图 1080p~2K | Upscayl / Real-ESRGAN 补到 4 倍，**台账里必须写「扩图」** |
| 原图是线稿/动画截图 | Real-ESRGAN 的 `realesr-animevideov3` 效果最好 |
| 原图是照片 | `realesrgan-x4plus`，再用 imagespec 裁到 16:9 |

补出来的像素不是原图细节，这条必须写进台账（`docs/SIZE-RULES-zh.md` §4）。

## 上传

```bash
# 大文件 / 整批：rclone 断点续传
rclone copy 成品4K/ gdrive:02_壁纸/2026-12/ --checksum --progress --dry-run   # 先看
rclone copy 成品4K/ gdrive:02_壁纸/2026-12/ --checksum --progress
```

小批量也可以直接走连接器（`upload_file` + `create_file` 建月份文件夹），好处是
Drive 里立刻有正确的父目录 id；坏处是单文件上限 100 MB。

## 验收

```bash
python3 arena-desk/scripts/imagespec.py verify --in 成品4K/ --kind wallpaper
```

`ok: true` 且 `checked` 等于本批张数才算完成；`preview.jpg` 会被自动排除在尺寸校验外。
