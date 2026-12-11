# 一二布布第13轮 · Agent清晰复刻10张

本目录为图像模型对原片的清晰复刻：保持构图、角色、动作、道具、背景和中文对白，仅提升线条、纹理和细节。

## Krea2 不像的原因

- 上次 denoise=0.58 过高，角色五官和构图被重画。
- 输入图裁掉顶部后，模型又补出乱码气泡。
- 提示词过度描述角色，导致角色向通用吉祥物漂移。
- 分支切换导致部分桌面任务读取到旧 spec。

## 给台式机的设置

- 参考图：`media/refs/yierbubu/round13_agent/ref121.png` … `ref130.png`
- denoise：0.15
- steps：10
- sampler：res_multistep
- scheduler：simple
- CFG：1.0
- shift：3.1

## 逐图提示词

### 121

```text
Exact high-fidelity recreation of the attached reference image. Preserve the exact composition, both characters, faces, outfits, poses, props, background, colors, lighting, and vertical picture-book style. Keep both Chinese speech bubbles and their exact text: 烦恼洗掉！ / 快乐烘干！. Only subtle cleanup and sharper detail; no redesign, no new elements, no extra characters, no logo, no watermark.
```

### 122

```text
Exact high-fidelity recreation of the attached reference image. Preserve the exact composition, both characters, faces, outfits, poses, props, background, colors, lighting, and vertical picture-book style. Keep both Chinese speech bubbles and their exact text: 云朵能吃吗？ / 先分我一口！. Only subtle cleanup and sharper detail; no redesign, no new elements, no extra characters, no logo, no watermark.
```

### 123

```text
Exact high-fidelity recreation of the attached reference image. Preserve the exact composition, both characters, faces, outfits, poses, props, background, colors, lighting, and vertical picture-book style. Keep both Chinese speech bubbles and their exact text: 包裹下雨啦！ / 小花喝饱啦！. Only subtle cleanup and sharper detail; no redesign, no new elements, no extra characters, no logo, no watermark.
```

### 124

```text
Exact high-fidelity recreation of the attached reference image. Preserve the exact composition, both characters, faces, outfits, poses, props, background, colors, lighting, and vertical picture-book style. Keep both Chinese speech bubbles and their exact text: 那是面包呀！ / 枕头好香！. Only subtle cleanup and sharper detail; no redesign, no new elements, no extra characters, no logo, no watermark.
```

### 125

```text
Exact high-fidelity recreation of the attached reference image. Preserve the exact composition, both characters, faces, outfits, poses, props, background, colors, lighting, and vertical picture-book style. Keep both Chinese speech bubbles and their exact text: 抽到什么？ / 一颗勇气！. Only subtle cleanup and sharper detail; no redesign, no new elements, no extra characters, no logo, no watermark.
```

### 126

```text
Exact high-fidelity recreation of the attached reference image. Preserve the exact composition, both characters, faces, outfits, poses, props, background, colors, lighting, and vertical picture-book style. Keep both Chinese speech bubbles and their exact text: 开去哪里？ / 开往开心！. Only subtle cleanup and sharper detail; no redesign, no new elements, no extra characters, no logo, no watermark.
```

### 127

```text
Exact high-fidelity recreation of the attached reference image. Preserve the exact composition, both characters, faces, outfits, poses, props, background, colors, lighting, and vertical picture-book style. Keep both Chinese speech bubbles and their exact text: 月亮没电啦？ / 让我充满爱！. Only subtle cleanup and sharper detail; no redesign, no new elements, no extra characters, no logo, no watermark.
```

### 128

```text
Exact high-fidelity recreation of the attached reference image. Preserve the exact composition, both characters, faces, outfits, poses, props, background, colors, lighting, and vertical picture-book style. Keep both Chinese speech bubbles and their exact text: 彩虹破啦！ / 一起补好！. Only subtle cleanup and sharper detail; no redesign, no new elements, no extra characters, no logo, no watermark.
```

### 129

```text
Exact high-fidelity recreation of the attached reference image. Preserve the exact composition, both characters, faces, outfits, poses, props, background, colors, lighting, and vertical picture-book style. Keep both Chinese speech bubbles and their exact text: 潜水出发！ / 小鸭让路！. Only subtle cleanup and sharper detail; no redesign, no new elements, no extra characters, no logo, no watermark.
```

### 130

```text
Exact high-fidelity recreation of the attached reference image. Preserve the exact composition, both characters, faces, outfits, poses, props, background, colors, lighting, and vertical picture-book style. Keep both Chinese speech bubbles and their exact text: 晚安多少钱？ / 一个抱抱！. Only subtle cleanup and sharper detail; no redesign, no new elements, no extra characters, no logo, no watermark.
```

