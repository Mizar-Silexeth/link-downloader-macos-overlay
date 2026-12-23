# 项目状态 · link-downloader-mac（macos-overlay-port）

最后更新：2026-12-23（本机；本轮为「源码手术」轮）

## 一句话
把 `MoyerZhang-Claude/link-downloader` v2.9.2 接成 macOS 上凭据进钥匙串、ffmpeg 认得出、字体不回落、
单实例有效的可用版本。2026-12-23 起口径变更（主人裁定）：软件自更新器**从源码物理剔除**（不做运行时
拦截）；网站登录与 YouTube Deno 运行时的 `os.name=='nt'` 闸门在**源码层补 darwin 分支**。
改动面 = 改 8 删 2，全部在册可核对（`sync_upstream.py --check` 输出「都在册」）。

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
| ⌘ 键位映射 | `mac/overlay.py::mac_key_sequence` + `patch_shortcuts` | `test_shortcuts.py` 13 项 ALL PASS，实测 `QShortcut(QKeySequence('Ctrl+L'))` 打补丁后解析为 `Meta+L` |
| 上游 cookie 往返缺陷复现 | `mac/tools/repro_cookie_roundtrip.py` | `--strict` 下按预期返回 1（缺陷存在），附结构同形证明 |
| 上游缺陷审计报告 | `docs/AUDIT-existing-mac-port.md` | 行号可核对，tgzihg 原文留存 `docs/reference/` |
| 发布方案与流量账 | `docs/RELEASE-PLAN.md` | 含 9 家第三方移植与 #49 已公证的事实核对 |

## 待做（不装已完成）
1. ~~浏览器 cookie 解密~~ **已交付并复验**：`mac/cookies_mac.py`（665 行）+ 19 项单测全过；本机
   Chrome 272 条、Edge 1210 条真实 v10 密文全解出、域名头 100% verified。实现默认**只静态读盘**，
   不启动浏览器（本机两个浏览器都在跑，一旦走 CDP 就会真弹窗口，属干扰主人）。
   接线到上游 `app/browser.py`/`site_login.py` 这一步还没做。
2. ~~构建器的静默假绿~~ **已修并验收**：`build_app.py` 把 `runtime_hooks` 挂在 `Analysis` 上
   （PyInstaller 6 的 `EXE()` 没这参数，挂错会被 `**kwargs` 静默吞掉——构建器注释里记着这条），
   并在构建末尾断言产物必须输出 `[mac-overlay] installed`，缺了就 `BuildError`。
   独立验收：跑**产物自己的二进制** `--selftest` → `secure store: ok`、
   `ffmpeg` 指向 `Contents/Frameworks/ffmpeg`（随包自带，用户不需要 Homebrew）；
   `verify_app.sh` 0 项失败；dmg 的 sha256 我另算一遍与 CHECKSUMS.txt 一致。
   ⚠️ 本机 `spctl` 是 `assessments disabled`（Gatekeeper 被关），所以验收里那条 `accepted`
   **不能外推**成"用户双击就能开"；adhoc 签名在开了 Gatekeeper 的机器上必被拦。README 状态表里
   已明写「我不会对你说下载双击就能开」，不许美化。

3. `⌘` 键位与菜单、通知中心、"移到废纸篓"（上游 `to_recycle_bin` 在 mac 上返回 False）
4. 可选：Go 网盘引擎 `GOOS=darwin GOARCH=arm64`（本机无 Go，无 cgo 所以一行能交叉编译）
5. CI 已写（`.github/workflows/mac-sync.yml`，语法已校验，`--print-latest` 真跑通返回 `v2.9.2`）；
   它引用 `mac/tools/verify_app.sh`——**该文件尚不存在**，要么补上要么把那一步改成产物自检。
6. GPL 合规：README 首屏非官方声明、full corresponding source tarball、保留上游 LICENSE 与条款原文

## 本轮小七的失误（写死在这里，防全体我复发）
1. **把 main HEAD 错标成 tag v2.9.2**（浅克隆拿到的是分支头 7d517bfe）。是 `sync_upstream.py` 的
   逐字节核对把它抓出来的。教训：任何"我锁定了某个版本"的声明必须有哈希佐证，否则就是感觉不是事实。
2. **`protect()` 里写出 `cipher.digest()` 之后再 `encrypt()` 的垃圾表达式**（GCM 状态机不允许），
   是测试第一次跑就打出来的。教训：写完不跑就是没写。
3. **`cmd | tail -N; echo $?` 取到的是 `tail` 的退出码**，上一轮因此差点把"进程被超时杀掉"读成
   "程序自己正常退出"。正确写法：`${PIPESTATUS[0]}`，或先重定向到文件再读 rc。
4. `write` 工具的显示层会把含 `passphrase` / `token = <var>` 的行打码回显，容易误判"文件坏了"。
   真值以 `py_compile` + 跑测试为准，不要相信回显。
5. **我在子代理工作期间跑了 `git add -A`**，把它正在编辑的 `mac/cookies_mac.py`、
   `test_cookies_mac.py`、`selfcheck_cookies_mac.py` 半成品一起卷进了提交 `99b7868`。
   这是纪律问题不是运气问题：同仓库有并发写者时，禁止 `git add -A` / `git commit -a`，
   必须逐个点名路径提交。此后本项目的提交一律显式列文件。
6. **派单时我把 Chrome macOS 的 PBKDF2 salt 写成 `peanuts`（那是 Linux Chromium 的参数），
   又把 Edge 的 Keychain account 写成 `Edge`（真值 `Microsoft Edge`）**——两条都被执行者用真机数据推翻。
   教训：给子代理的"硬事实"要么标来源，要么标"待验证"；把记忆当资料发出去，就是把错误当权威发出去。
7. **做 mac Qt 键位时差点写下"Cmd+"**：直觉认为 macOS 就该写 `Cmd+L`，实测 PySide6 6.12 里
   `QKeySequence('Cmd+L').toString()` 返回**空串**——它不报错，只是变成一个解析不出来的序列，
   快捷键会**静默全废**，比不翻更糟。Qt 便携串只认 `Shift+/Ctrl+/Alt+/Meta+/Keypad+`，
   macOS 的 Command 键对应的是 **`Meta+`**（`Cmd` 只出现在本机化输出里，不是输入 token）。
   这条已被 `test_shortcuts.py` 里的一条反例断言钉住（`Cmd+L` 必须解析为空才算测试通过）。
   —— 记给全体我：**平台名不等于 API token，猜不得。**
8. **决策记录**：`mac/cookies_mac.py` 已完成，但**不在主人这台机器上接线验证**——上游那条路
   （`app/browser.py` → 启动浏览器带调试端口 → CDP 读 cookie）会真的拉起 Chrome/Edge 进程、
   可能弹系统授权框，属于干扰主人。接线留到 CI（无头 runner）做；本机只保留"静态只读解密"这条
   不启动任何进程的路径。

## 主人的长期偏好（本轮新暴露的）
- 关心"能不能蹭到流量"这种现实收益，需要的是**真实竞争数据与转化率**，不是"我们能做"。
- 接受先审计他人缺陷再动手的节奏；对"我们能不能做得更好"要的是可证伪的差异点清单。


## 发布完成 2026-12-21
- 仓库（公开）：https://github.com/Mizar-Silexeth/link-downloader-macos-overlay
- Release v2.9.2：6 产物全 uploaded（dmg 70MB、完整对应源码 tar.gz 11.8MB、CHECKSUMS/SIGNING/BUILD-REPORT/REALWORLD-TEST）
- 真机实测通过：B站 1080P×2 + YouTube 720p60 真下载落地，ffprobe 校验；代理节点已还原、Clash 密钥临时文件已覆零清除
- 发布前隐私扫描：QQ/邮箱/令牌无命中（命中的是上游公开群号与图标文件名误报）；已移除 sync_upstream 写死的本机个人路径
- 实测垃圾 197M 视频已送废纸篓（主人当轮明确要求清理）
- 遗留：X 那条是图片推文未验到视频；全局热键/无边框标题栏/macOS 废纸篓 上游未支持


## 上游协作 2026-12-21
- 实测确认并修复上游 cookie 往返缺陷：issue #70 + 修复 PR #72（+1/-3，读写两侧同改）。
- PR 前已本地全量往返实测（空名/None/6列/正常）通过；--strict 复现脚本对补丁代码翻绿。
- 主人明令：禁止花钱办公证 → 已永久放弃公证路线，只走"右键放行"这一事实限制，不再提。


## 仓库自洽与 GPL 源码包纠错 2026-12-21
- 自查发现：仓库实际跟踪了 534 个上游文件（我中途重写 .gitignore 时丢了 `vendor/` 那行），
  与 README「上游由脚本拉取、不重新分发」的说明不一致。
- 处置：`git rm -r --cached vendor`（本地文件保留，程序与测试照跑）+ 补回忽略行 +
  README 上手改为「先 sync_upstream --to v2.9.2 再 --check」。现在仓库只剩 44 个自有文件。
- 连带发现更实质的一点：仓库不含上游后，发布物的「完整对应源码」不能只等于仓库本身，
  否则二进制里的上游代码就没有对应源码。已重打源码包 = 我的代码 + **官方 tag 原样上游**，
  并附 CORRESPONDING-SOURCE.txt 说明对应关系与复核方法。
- 我差点犯的错（已自纠）：第一次打的包用了本地 vendor，混进 40 个我自己跑代码产生的
  `__pycache__/*.pyc`；且我第一次核实时管道失败却把「0」当成了结论（假绿）。
  改为从官方 tag 干净解包，并真算摘要双向比对：包内上游 = 官方 tag = `d38aac3c6b18cdc7…`，
  逐字节一致、零缓存残留。
