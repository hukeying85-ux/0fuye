Krea2 胡桃雪夜复刻 — 最终工作版说明

状态：工作版，待用户最终验收；参考来源仅为候选样片，未证明无水印/原始上传，商业授权未确认。

主文件
- krea2_hutao_final_clean_1792x1008_native.png
  原生输出 1792×1008（16:9）。由微调批次中 seed 77094284 的 d0.30 候选派生。
- krea2_hutao_final_clean_3584x2016_2x_nonnative.png
  上述原生图的 Lanczos 2× 放大版，3584×2016；不是模型原生分辨率。

验收对照
- krea2_hutao_acceptance_compare.jpg
  包含整图、脸部/帽子、杯子/手部、右下角清理前后对照。

处理说明
- 生成参数：res_multistep，shift 3.1，denoise 0.30，CFG 1.0，10 steps，seed 77094284。
- 原候选右下角存在伪签名/伪文字。使用 AI 辅助雪地重建后，仅将右下角目标区域 (1180,855)–(1792,1008) 合成回基线；目标区域外保留原始基线像素。
- 先前矩形掩膜 TELEA/NS 与精确笔画掩膜版本因涂抹/残留未作为最终版。
- 角色脸部、帽子、杯子/手部及售货机保持基线内容；图像其他区域未做内容重绘。

核验
- final_assets.json：文件尺寸、字节数、SHA-256、参数与状态。
- receipt.json / spec.json：Krea2 微调与打包作业回执/规格。
