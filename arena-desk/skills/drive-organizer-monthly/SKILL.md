---
name: drive-organizer-monthly
description: 把 Google Drive 根目录的平铺文件按 YYYY-MM/桶/原名 归档成月份大文件夹，只 move 不删除，先出方案再执行。用户说「整理谷歌硬盘」「按月份归类」「根目录太乱」时用。
---

# Drive 按月份归档

## 它解决的具体问题

2026-12-08 实测：根目录 **37 项平铺**（26 个文件夹 + 11 个文件），时间跨 2026-02 到 2026-12。
其中 `kaggle_api_token.txt` 是**明文凭据**直接躺在根目录，必须先处理。

## 命名与分桶规则

```
<YYYY-MM>/<桶>/<原名>
```

| 桶 | 命中关键词（按顺序，先中先得） |
|---|---|
| 头像 | 情侣头像 / 情头 / 头像 |
| 壁纸 | 壁纸 / 3840x2160 / 1920x1080 / 1290x2796 / 1080x2400 / 4K |
| 表情包 | 表情包 / 碰拳 / PNG10 / 新增PNG |
| 漫画 | 漫画 / 第N轮 / 复刻 / 梗图 |
| 视频 | 视频 / mp4 / 短片 / 抖音 |
| 技能 | 技能 / Skills / laptop-link / muse-relay |
| 科研 | 抗菌肽 / cgmd / kaggle / 机器学习 / SVG / TPU |
| 论文 | 论文 / 初稿 / 毕业论文 / SCI / 简历 |
| 杂项 | 其余 |

月份来源优先级：**文件名里的 `YYYY-MM-DD`**（素材生产月份，才是你要的）
→ 否则 `modifiedTime` → 都没有才进「日期不详」。每一行都记了 `month_source`，方便抽查。

`Colab Notebooks` / `Google AI Studio` 是厂商自己会重置时间戳的目录，固定进 `_系统/`，不进月份。

## 怎么跑

```bash
# 1) 出方案（不动任何文件）
python3 arena-desk/scripts/plan_drive.py

# 2) 写进工作台的数据文件，打开网页看完整表格
python3 arena-desk/scripts/plan_drive.py --write
python3 arena-desk/workbench.py --open        # 硬盘整理 tab
```

## 执行时的硬规矩

1. **先建文件夹，再 move**：`update_file(file_id, add_parents=新id, remove_parents=旧id)`，
   Drive 只允许一个父目录，必须同一次调用里换，否则报
   `Increasing the number of parents is not allowed`。
2. **只 move，不 trash**：重名的用 `copy_file` 改名，不要覆盖。
3. **每个桶搬完做一次回读**：`'<folder_id>' in parents and trashed = false` 数量对得上才算成功。
4. **凭据先处理**：`kaggle_api_token.txt` 移到私有的 `99_凭据-私有/`，并把 token 改成
   GitHub Secrets / 本机环境变量；这一步不需要联网也能先做。
5. 一次只动一个桶，动完在工作台「硬盘整理」里对账，再动下一个。

## 为什么不用现成仓库

搜过 `google drive organize files python` 这类关键词，最好的结果只有 7 星
（`Illia-the-coder/GDrive-Folders-organizer`，一个按扩展名分类的 notebook）。
分桶规则、月份来源、幂等、回读对账这些恰恰是本项目特有的，所以规则自己写、
搬运交给连接器（`update_file` / `create_file`）或 `rclone`（大文件）。
