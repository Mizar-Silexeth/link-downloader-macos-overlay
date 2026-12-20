# 项目状态 · link-downloader-mac（macos-overlay-port）

最后更新：2026-12-21（本机 CST）

## 一句话
不改上游一个字节，把 `MoyerZhang-Claude/link-downloader` v2.9.2 接成 macOS 上凭据进钥匙串、
ffmpeg 认得出、字体不回落、单实例有效、自动更新被拦死的可用版本；并已机器验证上游 582 文件改动为 0。

## 现场
- 上游快照：`vendor/link-downloader/` = tag `v2.9.2`（tarball sha256 `6213260f…8e670`，见 `vendor/UPSTREAM.txt`）
- 环境：`.venv/`（Python 3.14.8 + PySide6-Essentials 6.12.0 + yt-dlp 2026.12.12 + pycryptodomex 3.24.2，419 MB，可重建）
- git：已 init，首次本地提交 `99b7868`，工作树干净，**未 push、未对外**

## 已完成并验证
| 件 | 文件 | 验证 |
| --- | --- | --- |
| 适配层 7 注入点 | `mac/overlay.py` | 真机 offscreen 起 GUI，25 s 存活，退出码 124，零 traceback |
| 钥匙串三态 + 三级后端 | `mac/keystore.py` | 隔离钥匙串全链路 status=0；32 字节二进制密钥原样读回 |
| GCM + 路径 AAD + 恢复码 | `mac/credentials.py` | `mac/tests/test_credentials.py` 13 项 ALL PASS |
| 注入点漂移探针 + 快照核对 | `mac/tools/sync_upstream.py` | 11 探针 OK，与官方 tarball 逐字节一致（582 文件） |
| 体检器 | `mac/tools/check_overlay.py` | ALL PASS（含"密文换文件后拒绝解密"） |
| 上游缺陷审计 | `docs/AUDIT-existing-mac-port.md` | 行号可核对，tgzihg 原文留存 `docs/reference/` |
| 发布方案与流量账 | `docs/RELEASE-PLAN.md` | 含 9 家第三方移植与 #49 已公证的事实核对 |

## 待做（不装已完成）
1. 浏览器 cookie 解密接线（子代理在写 `mac/cookies_mac.py`；注意本机 Chrome/Edge 都在，
   接线后 selftest 会真的去拉浏览器，默认必须关掉自动探测）
2. `.app` 打包 + ffmpeg 随包 + ad-hoc 签名 + dmg + CHECKSUMS（子代理在做）
3. `⌘` 键位与菜单、通知中心、"移到废纸篓"（上游 `to_recycle_bin` 在 mac 上返回 False）
4. 可选：Go 网盘引擎 `GOOS=darwin GOARCH=arm64`（本机无 Go，无 cgo 所以一行能交叉编译）
5. CI：每天跑 `sync_upstream.py --check`，上游发版即触发探针 + 出包
6. GPL 合规：README 首屏非官方声明、full corresponding source tarball、保留上游 LICENSE 与使用条款原文

## 本轮小七的失误（写死在这里，防全体我复发）
1. **把 main HEAD 错标成 tag v2.9.2**（浅克隆拿到的是分支头 7d517bfe）。是 `sync_upstream.py` 的
   逐字节核对把它抓出来的。教训：任何"我锁定了某个版本"的声明必须有哈希佐证，否则就是感觉不是事实。
2. **`protect()` 里写出 `cipher.digest()` 之后再 `encrypt()` 的垃圾表达式**（GCM 状态机不允许），
   是测试第一次跑就打出来的。教训：写完不跑就是没写。
3. **`cmd | tail -N; echo $?` 取到的是 `tail` 的退出码**，上一轮因此差点把"进程被超时杀掉"读成
   "程序自己正常退出"。正确写法：`${PIPESTATUS[0]}`，或先重定向到文件再读 rc。
4. `write` 工具的显示层会把含 `passphrase` / `token = ` 的行打码回显，容易误判"文件坏了"。
   真值以 `py_compile` + 跑测试为准，不要相信回显。

## 主人的长期偏好（本轮新暴露的）
- 关心"能不能蹭到流量"这种现实收益，需要的是**真实竞争数据与转化率**，不是"我们能做"。
- 接受先审计他人缺陷再动手的节奏；对"我们能不能做得更好"要的是可证伪的差异点清单。
