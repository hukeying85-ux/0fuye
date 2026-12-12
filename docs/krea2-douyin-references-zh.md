# Krea 2 抖音参考素材验收记录

更新时间：2026-12-09。用途：后续 Krea 2 图像生成的视觉参考与流程参考。

## 结论

- 两条参考均已取得候选媒体并保存在当前分支工作区。
- 用户已确认按“候选素材即可”处理：不追求无水印，不声称是原始上传，也不商用。
- West·Trail 图文：8 张 JPEG，均为 `variant: template`、`original_verified: false`。
- Krea 2 教程视频：1 个 MP4，来自 `playwm` 720p 播放链，`original_verified: false`、`watermark_suspected: true`。

## 1. West·Trail 图文

- 输入链接：<https://v.douyin.com/R2s9yRnAcN8/>
- 解析链接：<https://www.iesdouyin.com/share/note/7715806010144869686/>
- 标题：`INFP Beat(infp小曲)一Grimmmz`
- 作者：`West·Trail`
- 媒体目录：`media/refs/douyin/20261209-103206/`
- 抓取回执：`results/cgmd/douyin/20261209-103206/receipt.json`
- 总览图：`media/refs/douyin/20261209-103206/contact_sheet.jpg`

| 文件 | 像素 | 字节 | SHA-256 |
|---|---:|---:|---|
| `原片_01_3840x2160.jpg` | 3840×2160 | 646606 | `3ab73157f18dbbeb45664e7b4feedc025bc9c14dd2ecf7be0e7d3693a10f2e80` |
| `原片_02_3840x2160.jpg` | 3840×2160 | 1016484 | `6ed44a879f31986ec0afb09d3884acf85ec2a821213f479ffa334c05e25a2711` |
| `原片_03_3840x2160.jpg` | 3840×2160 | 821146 | `6c79373fb52330961a298e56d0749205120ca52e3e6f960857d02e4c492c6faa` |
| `原片_04_3840x2160.jpg` | 3840×2160 | 883551 | `66d7c8d46a2896f5c6508de9b8bb518c3d7b10f91a0bb040525352feb3561d6b` |
| `原片_05_3840x2160.jpg` | 3840×2160 | 1022203 | `f0347591383459f6fb3e58dcccca6dd092b2abef30949c0c54fd75c0877b34ff` |
| `原片_06_3840x2160.jpg` | 3840×2160 | 859648 | `3d911496ac639cffd273e65c137ea1440347364602cefe02b1936a4f5dfa8416` |
| `原片_07_3840x2160.jpg` | 3840×2160 | 982335 | `b087f040cb425bc8c7236c08188c94f0945e7a0f77cff3c6eecd2174f861a358` |
| `原片_08_5376x3072.jpg` | 5376×3072 | 1774809 | `2d7c257dc942660e82f7bb13237669df06d62b62f03af853b095adb52e17631a` |

### 视觉要点

- 主体多为近景/半身动漫女性肖像，面部占据画面主要区域。
- 头发丝、睫毛、皮肤与珠宝/花瓣的细节密度高，但暗部仍保留清晰层次。
- 常见元素：红/白/蓝宝石色、黄金镂空、蕾丝、花朵、珍珠、闪晶、蝶翼、薄纱。
- 光影以深色背景、强侧逆光、轮廓光和高光局部为主；红色花朵与金色装饰是重复出现的视觉锚点。
- 前 7 张为 16:9，第 8 张为 7:4；后续生成应优先保持来源画幅，不应强行统一成方形。

## 2. Krea 2 本地部署教程视频

- 输入链接：<https://v.douyin.com/fsubHUc4TYA/>
- 解析链接：<https://www.iesdouyin.com/share/note/7702027727570855346/>
- 标题：`Krea2本地部署教程 #comfyui #krea2 #ai生图 #本地部署`
- 作者：`等我去洗个澡`
- 媒体目录：`media/refs/douyin/20261209-113721/`
- 抓取回执：`results/cgmd/douyin/20261209-113721/receipt.json`
- 文件：`原片_7702027727570855346_direct_01.mp4`
- 大小：14650187 字节
- SHA-256：`565422138f0618d18012f13d38ec4ca518cc0a745e1c34b810dae202d1b0c90c`
- 本地实测：时长 132.03 秒，1280×720，H.264 High，yuv420p，30fps，AAC 44.1kHz 双声道，约 887kbps。
- 来源：`aweme.snssdk.com/aweme/v1/playwm/`，720p 播放链；可能带平台水印。

### 视频中可确认的流程信息

1. 下载并安装 ComfyUI Desktop。
2. 下载 Krea 2 模型；画面给出显存与 Turbo 版本选择建议。
3. 下载并串联多个 LoRA，示例组合包含 `anime in real`、`NIJISIS`、`kasutake`、`masterpiece`。
4. ComfyUI 工作流中出现 `Krea 2 Turbo`、1920×1080、20 步等设置；更细的采样器/CFG 数值不建议从压缩视频帧强行判读。

教程视频主要用于确认部署与工作流方法，不直接作为无水印图像原片使用。

## 3. 后续生成约束

- 以 West·Trail 的 8 张图作为主要视觉质量基准：高细节近景肖像、复杂发丝、花卉/珠宝/蕾丝、深色背景、强轮廓光、红白金蓝配色。
- 教程视频作为 Krea 2 Turbo + ComfyUI + LoRA 串联流程参考。
- 在生成端明确区分“参考素材”与“已证实原始上传”；本目录所有文件均保留 `original_verified: false`。
- 分辨率以实际模型能力为准；1920×1080 是教程工作流中出现的设置，不等于当前桌面 Krea 2 已被证实支持该原生分辨率。
