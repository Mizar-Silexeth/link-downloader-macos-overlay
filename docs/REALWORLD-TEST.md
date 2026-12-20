# 真机实测报告（2026-12-21 04:06 CST）

- 机器：Apple Silicon / macOS（本机）；上游基线 v2.9.2；产物 `dist/LinkDownloaderMac.app`
- 链路：适配层 → 上游 `core.Parser` 解析 → 按画质取直链 → 上游 `fastdl.FastDownloader` 多连接下载 → ffmpeg 合并 → ffprobe 校验
- 文件去向：`test-downloads/`（测试完由 `--cleanup` 送进访达废纸篓）

| 目标 | 档位 | 选定画质 | 大小 | 实测速度 | 编码 | 分辨率 | 时长 | 结果 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| YouTube 高画质（JS 签名+代理+1080p60） | free | 720p · H.264 · 1.2 Mbps · 10 | 76.2 MB | 4.42 MB/s | av1 | 1280×720 | 635s | ✅ 通过 |

## 逐项过程与失败原因

### YouTube 高画质（JS 签名+代理+1080p60）

- 链接：`https://www.youtube.com/watch?v=aqz-KE-bpKQ`
- 备注：需代理换到不被判机器人的节点；主要验 JS 运行时解签名 + 高画质落地
- · 解析：YouTube｜20 档：2160p60 · VP9 · 18.5 Mbps · 1.4 GB / 1440p60 · VP9 · 6.6 Mbps · 507.4 MB / 1080p60 · H.264 · 3.6 Mbps · 278.8 MB / 720p6
- · 选定画质：720p · H.264 · 1.2 Mbps · 100.1 MB
- · 取直链：2 条流
- · 下载方式：协议 https → 按上游交给 yt-dlp 下载（多连接引擎不适用）
- · 下载：76.2 MB
- · ffprobe 校验：{'codec': 'av1', 'height': 720, 'width': 1280, 'fps': '60/1', 'audio': 'opus', 'duration': 634.594, 'bitrate_kbps': 1007}


## 这些结论意味着什么

- 免登录目标失败数：**0**（这是发布前必须盯的数字）
- 预期内失败（会员墙 / bot 检测 / 链接时效）：0 条，逐条写明原因，不当作通过
