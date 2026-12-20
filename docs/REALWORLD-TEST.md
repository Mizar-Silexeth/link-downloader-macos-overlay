# 真机实测报告（2026-12-21 03:36 CST）

- 机器：Apple Silicon / macOS（本机）；上游基线 v2.9.2；产物 `dist/LinkDownloaderMac.app`
- 链路：适配层 → 上游 `core.Parser` 解析 → 按画质取直链 → 上游 `fastdl.FastDownloader` 多连接下载 → ffmpeg 合并 → ffprobe 校验
- 文件去向：`test-downloads/`（测试完由 `--cleanup` 送进访达废纸篓）

| 目标 | 档位 | 选定画质 | 大小 | 实测速度 | 编码 | 分辨率 | 时长 | 结果 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| B站 1080P（本视频自身） | free | 1080P 高清 · H.264 · 1.4 Mbps  | 24.6 MB | 10.82 MB/s | h264 | 1920×1080 | 152s | ✅ 通过 |

## 逐项过程与失败原因

### B站 1080P（本视频自身）

- 链接：`https://www.bilibili.com/video/BV1nAkrz6EPR`
- 备注：拿这个视频本身做闭环：它来自上游 README 的宣传片，官方也是这么解析的
- · 解析：B站｜7 档：1080P 高清 · H.264 · 1.4 Mbps · 24.6 MB / 720P 准高清 · H.264 · 796 kbps · 14.4 MB / 480P 标清 · H.264 · 508 kbps · 9.2 MB / 36
- · 选定画质：1080P 高清 · H.264 · 1.4 Mbps · 24.6 MB
- · 取直链：2 条流
- · 下载流0：22.5 MB｜avc1.640032
- · 下载流1：2.1 MB｜none
- · ffmpeg 合并：
- · ffprobe 校验：{'codec': 'h264', 'height': 1080, 'width': 1920, 'fps': '30/1', 'audio': 'aac', 'duration': 151.816625, 'bitrate_kbps': 1362}


## 这些结论意味着什么

- 免登录目标失败数：**0**（这是发布前必须盯的数字）
- 预期内失败（会员墙 / bot 检测 / 链接时效）：0 条，逐条写明原因，不当作通过
