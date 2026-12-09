# West-Trail Krea2 八图交付

本目录由桌面 mailbox 在生成任务之后自动打包。

## 验收状态

- 八张最终图：齐全
- 4K 原生测试：已执行
- 4K 交付放大：已执行
- 原生 4K 与放大 4K 分开记录，不能把 1792×1008 放大到 3840×2160 称为原生 4K。

## 逐图耗时

| 图 | 原生尺寸 | 交付尺寸 | 秒 | 类型 |
|---|---:|---:|---:|---|
| res10_d45_4k | 1792×1008 | 3840×2160 | 216.27 | delivery_4k_upscale |
| west8_ref01_4k_delivery | 1792×1008 | 3840×2160 | 216.26 | delivery_4k_upscale |
| west8_ref01 | 1792×1008 | 1792×1008 | 200.71 | final |
| west8_ref02 | 1792×1008 | 1792×1008 | 208.55 | final |
| west8_ref03 | 1792×1008 | 1792×1008 | 212.63 | final |
| west8_ref04 | 1792×1008 | 1792×1008 | 216.40 | final |
| west8_ref05 | 1792×1008 | 1792×1008 | 212.77 | final |
| west8_ref06 | 1792×1008 | 1792×1008 | 216.64 | final |
| west8_ref07 | 1792×1008 | 1792×1008 | 216.59 | final |
| west8_ref08 | 1792×1024 | 1792×1024 | 216.26 | final |
| west8_ref01_4k_native | 3840×2160 | 3840×2160 | 528.71 | native_4k_attempt |

## 文件

- `media/krea2/west8_delivery/20261210-001011__krea2_res10_d45_4k_seed77094284_1792x1008_denoise0_45_steps10_res_multistep_delivery3840x2160.png`
- `media/krea2/west8_delivery/20261210-003403__krea2_west8_ref01_4k_delivery_seed77094284_1792x1008_denoise0_45_steps10_res_multistep_delivery3840x2160.png`
- `media/krea2/west8_delivery/20261209-220703__krea2_west8_ref01_seed77094284_1792x1008_denoise0_45_steps10_res_multistep.png`
- `media/krea2/west8_delivery/20261209-221818__krea2_west8_ref02_seed77094284_1792x1008_denoise0_45_steps10_res_multistep.png`
- `media/krea2/west8_delivery/20261209-222614__krea2_west8_ref03_seed77094284_1792x1008_denoise0_45_steps10_res_multistep.png`
- `media/krea2/west8_delivery/20261209-223414__krea2_west8_ref04_seed77094284_1792x1008_denoise0_45_steps10_res_multistep.png`
- `media/krea2/west8_delivery/20261209-224217__krea2_west8_ref05_seed77094284_1792x1008_denoise0_45_steps10_res_multistep.png`
- `media/krea2/west8_delivery/20261209-230607__krea2_west8_ref06_seed77094284_1792x1008_denoise0_45_steps10_res_multistep.png`
- `media/krea2/west8_delivery/20261209-231516__krea2_west8_ref07_seed77094284_1792x1008_denoise0_45_steps10_res_multistep.png`
- `media/krea2/west8_delivery/20261209-232401__krea2_west8_ref08_seed77094284_1792x1024_denoise0_45_steps10_res_multistep.png`
- `media/krea2/west8_delivery/20261209-233204__krea2_west8_ref01_4k_native_seed77094284_3840x2160_denoise0_45_steps10_res_multistep.png`

4K 对照图包含：1792x1008 native；3840x2160 native attempt；3840x2160 delivery upscale。
