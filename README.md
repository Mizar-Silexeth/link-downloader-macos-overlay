# 链接解析下载器 · macOS 适配层（非官方）

**上游：<https://github.com/MoyerZhang-Claude/link-downloader>** —— 本项目不隶属于它、不代表它，作者没有为本移植版做过任何背书。上游只维护 Windows 与安卓，README 里写明「欢迎 Fork 自行开发 macOS 版」，这就是那个 Fork。

一句话讲清它在干什么：**上游一个字节都不改**，把那份 Windows 程序在 Apple Silicon 上接成 mac 该有的样子。`vendor/link-downloader` 是官方 tag 的原样快照（由 `sync_upstream.py` 从上游 tag 拉取并逐字节核对），macOS 的所有差异都活在 `mac/` 这一个目录里。

## 真机实测结果（本机 Apple Silicon，真实下载，非模拟）

完整过程与失败项见 [`docs/REALWORLD-TEST.md`](docs/REALWORLD-TEST.md)。链路是：适配层 → 上游 `core.Parser` 解析 → 按画质取真实直链 → 上游自己的下载器（直链走多连接引擎、HLS/签名流交给 yt-dlp，与上游真实分工一致）→ 落地 → `ffprobe` 实测校验。

| 目标 | 结果 | ffprobe 实测落地文件 |
| --- | --- | --- |
| B站 1080P（上游宣传片自身） | ✅ | 25 MB｜1920×1080 H.264 + AAC｜151.8 s |
| B站 1080P 高码率（验大会员墙下上限） | ✅ | 72 MB｜1920×1080 H.264 + AAC｜212.3 s（无大会员 cookie 时上限就是 1080P，**没有假装能 4K**） |
| YouTube 720p60（需 JS 解签名 + 代理换节点） | ✅ | 76 MB｜1280×720 AV1 + Opus｜634.6 s |
| X 媒体解析 | ⚠️ 解析通、该条为图片推文（1200×675 JPG），无视频可下 | — |

## 现在能用什么

| 能力 | 状态 | 证据 |
| --- | --- | --- |
| B站 / YouTube 等上千站点解析下载 | ✅ | 上表真下载落地 |
| 音视频合并、转码 | ✅ | 包内自带 ffmpeg（上游 11 处按 `ffmpeg.exe` 字面量找，产物里同份 Mach-O 另存 `.exe` 名满足，未改 vendor） |
| 登录凭据加密 | ✅ | macOS 钥匙串，AES-256-GCM + 路径 AAD + 恢复码；`secure store: ok` |
| 主密钥不进进程参数 | ✅ | ctypes 直调 `SecKeychainAddGenericPassword`，隔离钥匙串全链路 `status=0` |
| 密文与文件绑定 | ✅ | 路径喂进 GCM 的 AAD，同条密文换文件后拒绝解密 |
| 从浏览器读登录态（Cookie） | ✅ | 静态解密：Chrome 272 条、Edge 1210 条 v10 密文全解出、19 项单测；内置浏览器登录（CDP）：2026-12-23 已在源码层接通 mac（探测/启动/CDP/进程收尾全链路，回归测试 20/20 钉住）；真人登录窗口一轮待主人亲手验证 |
| ⌘ 键位 | ✅ | Qt 便携串里 Command 是 `Meta+` 不是 `Cmd+`，写错会静默失效，已用断言钉住 |
| `.app` / `.dmg` 成品包 | ✅ | 跑**产物二进制**自检 `secure store: ok`、`ffmpeg` 指包内自带；验收脚本 0 失败、dmg 校验和独立复算一致 |
| 自我更新 | ⛔ 源码剔除 | 2026-12-23 裁定：不做运行时拦截，`app_update.py` / `update_ui.py` 连文件带挂点从源码物理删除；设置页只剩版本展示。解析内核（yt-dlp）的应用内更新保留（纯 Python wheel，mac 可用且必须能追站点改版） |
| 双击直接打开 | ⛔ 做不到 | 只有 ad-hoc 签名、无 Apple 公证。**我不会对你说"下载双击就能开"** |

## 为什么做适配层而不是 fork 了改

上游 `secure_store.py` 留了正门 `set_backend(protect_fn, unprotect_fn)`（本是给安卓 Keystore 桥用的）。走这扇门，macOS 凭据加密不碰上游一行代码。已有 mac 移植大多把 `if sys.platform == 'darwin'` 插进上游源文件——与上游永久分叉，而上游六天发了五个版本，手工合并数学上追不平。

**2026-12-23 口径变更（主人裁定）**：三类东西改为源码级处理，不再走 monkeypatch 拦截——① 软件自更新器：物理剔除（运行时拦截会留下「按钮在、功能是假的」的残影，剔除才是真没有）；② 登录与 JS 运行时这类**上游写死 `os.name == 'nt'`** 的功能闸门：在源码层补上 darwin 分支，让功能真的存在而不是界面骗人。适配层继续负责其余平台差异（凭据、字体、快捷键、ffmpeg、单实例）。改动面由 `mac/tools/sync_upstream.py` 按 tag 白名单核对：任何超出「改 8 删 2」清单的文件差异都会红。

本项目结果可核对：

```
$ python mac/tools/sync_upstream.py --check
== 快照完整性 ==
  OK    与 v2.9.2 完全一致（582 文件）
```

## 上手（当前阶段：源码运行）

```sh
git clone <本仓库> && cd <本仓库>
python3 -m venv .venv                 # 建议 3.12+；完整适配层（含下载/合并）本机在 3.14 实测通过，3.12 只跑过纯逻辑测试
.venv/bin/python -m pip install -r requirements-macos.txt
# 本仓库**不含上游代码**（vendor/ 已被 .gitignore 排除）。先拉一份上游 tag 快照：
.venv/bin/python mac/tools/sync_upstream.py --to v2.9.2      # 拉取并逐字节核对上游 tag
.venv/bin/python mac/tools/sync_upstream.py --check          # 跑注入点探针，应全绿
QT_QPA_PLATFORM=offscreen python -m mac.overlay # 真正打开界面
```

数据落在 `~/Library/Application Support/VideoDownloader`（上游读 `APPDATA`，我们在 import 前把它指到 mac 规范位置，这一步也不在上游代码里）。

### 从源码自己打成 .app / .dmg

前置：Apple Silicon 的 Mac；`ffmpeg`/`ffprobe` 在 `/opt/homebrew/bin`、`/usr/local/bin` 或 PATH 里（`brew install ffmpeg`）；磁盘留够 ≥8 GB（脚本有磁盘闸门，防当年那次写满事故）。

```sh
# 先按上面装好 .venv 与 requirements，再：
.venv/bin/python mac/tools/build_app.py                 # 产出 dist/LinkDownloaderMac.app + .dmg + SHA-256
# 可选：--skip-dmg 只出 app；--ffmpeg-dir DIR 指定；--min-free-gib N 改磁盘闸门；--version X 覆盖版本号
bash mac/tools/verify_app.sh                            # 打完自检：架构/外链/签名/校验和
```

打完的 .app **仍是 ad-hoc 签名**（没办 Apple 公证），自己打也一样要右键放行。这条既是"你想在我没公证时用自家钥匙重签"的路子，也是 GPL-3.0 §6 要求的**完整对应源码必须能重建出发布版**。

## 安全说明

- **主密钥** `os.urandom(32)` 存 macOS 钥匙串（service `com.mizar.linkdownloader.mac`），通过 Security.framework C 接口读写，**不进任何命令行参数**。
- **每条密文绑它自己的文件**：路径作 AAD 进 AES-256-GCM。把 A 站密文整份复制进 B 站文件，解密失败并报原因。
- **钥匙串坏了不是世界末日**：三态判定（不存在/读不出/内容非法），只有真不存在才新建；读不出宁可报错绝不覆盖。另有恢复码（scrypt 口令包裹主密钥）可整包重建。
- **降级看得见**：万一落到文件密钥兜底，日志明确写「本机凭据未受钥匙串保护」。

## 已知限制（不藏）

1. 无 Apple 开发者签名与公证，第一次需右键「打开」或在 系统设置 → 隐私与安全性 放行。
2. YouTube 需代理 + JS 运行时解签名；出口在数据中心 IP 段会被 `confirm you're not a bot` 拦（实测换到部分家宽节点可过）。JS 运行时（Deno）此前上游写死 Windows-only、mac 上永远装不上——2026-12-23 已在源码层补上 darwin 分支（资产名 `deno-*-apple-darwin.zip`、落点无 `.exe`、解包后补执行位），首次解析 YouTube 时按需下载。
3. B站 4K / 1080P60 需你自己的大会员账号——这是 B 站的限制。
4. 全局热键、无边框自绘标题栏在上游是 Windows 专属，macOS 上缺失但不影响主流程。
5. 网盘分区（百度/夸克/123/Mega）需编译 Go 引擎（无 cgo，`GOOS=darwin GOARCH=arm64` 一行可交叉编译）；不编译不影响视频功能。

## 许可与来源

- 上游代码：GPL-3.0，版权归其作者；`vendor` 由脚本从上游 tag 原样拉取，《使用条款与免责声明》原文保留。分发任何二进制时同时提供完整对应源码（上游 tag + 本目录 + 构建脚本 + 依赖锁）。
- 本项目新增代码（`mac/`）：同样 GPL-3.0，见根 `LICENSE`。
- 本项目对上游文件的改动面：**改 8 删 2**（2026-12-23 起；清单见 `mac/tools/sync_upstream.py` 的 `MAC_PATCHED` / `MAC_REMOVED`，核对命令输出「都在册」，不是宣称）。2026-12-23 之前为 0。
- 上游明确禁止侵权下载。请只处理你本人依法享有权利或已获授权的内容，仅限个人学习与备份。

## 免责

这是个人学习的非官方移植，无 Apple 签名，按「现状」提供、不担保可用、不担责。上游作者若希望我改名、下架或调整方式，开 issue 即可，我配合。
