# 台式机渲染的测试片

`test-clip-20261202T082956.mp4` —— 2026-12-02 由 `DESKTOP-IEUDGS5`（RTX A4000）上的
AnimateDiff v2 + SD1.5 渲染，全程无人工：派单一单 `20261202T082931-9cf3`。

| 项 | 值 |
|---|---|
| 派单 | `video {"action":"auto","frames":16,"steps":12,"size":512,"fps":8}` |
| 回执 | `hub/mailbox/outbox/20261202T082931-9cf3.json`（`status: ok`, 220.81 s） |
| 参数 | 512×512, 16 帧, 8 fps, 12 steps, seed 42, guidance 7.5 |
| 大小 / sha256 | 555 989 B / `84360b38b2a03739565ff920dbf811a2a3fa9a0d3d1ad9223b421e681222a58c` |
| 耗时 / 峰值显存 | 196.2 s / 5.78 GB |
| 云端副本 | Google 云端硬盘 `cgmd-video-tests/cgmd-test-clip-20261202T082956.mp4` |

这个文件是回执里 `mp4_base64` 的直接解码，没有二次转码；sha256 与回执一致。
方法：`docs/video_stack_zh.md`。
