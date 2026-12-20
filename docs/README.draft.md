> ⚠️ 这是草稿，发布时才改名成 `README.md`。仓库名建议 `link-downloader-macos-overlay`
> （已核：`tgzihg` 占了 `link-downloader-macos`，我们名字里带 overlay，既避让又把差异写在门牌上）。

# 链接解析下载器 · macOS 适配层（非官方）

**上游：<https://github.com/MoyerZhang-Claude/link-downloader>** —— 本项目不隶属于它，不代表它，作者没有为
本移植版做过任何背书。上游只维护 Windows 与安卓，README 里写明「欢迎 Fork 自行开发 macOS 版」，这就是那个 Fork。

一句话讲清这个项目在干什么：**上游一个字节都不改**，把那份 Windows 程序在 Apple Silicon 上接成 mac 该有的样子。
`vendor/link-downloader` 是官方 tag 的原样快照，机器核对到逐字节一致；macOS 的所有差异都活在 `mac/` 这一个目录里。

## 为什么要做适配层，而不是 fork 了改

上游 `secure_store.py` 里本来就留着一扇正门：`set_backend(protect_fn, unprotect_fn)`，本来是给安卓的
Android Keystore 桥用的。走这扇门，macOS 的凭据加密不需要碰上游一行代码。已有的 mac 移植选择的是改墙——
把 `if sys.platform == 'darwin'` 插进 9 个上游源文件。多出来 157 个文件与上游分叉，代价是从此每次跟版都要
人肉合并；上游在 12-13 到 12-19 六天里发了 2.8.0、2.8.1、2.9.0、2.9.1、2.9.2 五个版本，手工合并在这种节奏下
不是勤快的问题，是数学上追不平。

这条路线的结果可以核对，不是宣称：

```
$ .venv/bin/python mac/tools/sync_upstream.py --check
== 快照完整性 ==
  OK    与 v2.9.2 完全一致（582 文件）
```

## 现在能用什么

| | 状态 | 证据 |
| --- | --- | --- |
| B站 / 抖音 / X 等上千站点解析下载 | ✅ 可用（1080P 及以内的免登录档） | 上游 `--selftest` 在 mac 上输出 `OK [B站] …1080P 高清 · H.264` |
| 音视频合并、转码、弹幕版 | ✅ 找到本机 ffmpeg | `ffmpeg: None` → `ffmpeg: /opt/homebrew/bin` |
| 登录凭据加密 | ✅ 进 macOS 钥匙串 | `secure store: FAIL` → `secure store: ok` |
| 主密钥不进进程参数 | ✅ ctypes 直调 `SecKeychainAddGenericPassword` | 隔离钥匙串全链路 `status=0`，全程不起子进程 |
| 密文与文件绑定 | ✅ 路径喂进 GCM 的 AAD | 同一条密文换文件后拒绝解密（`tests/test_credentials.py`） |
| 单实例 | ✅ `flock`（上游在非 Windows 上恒为多开） | `mac/overlay.py::patch_single_instance` |
| 界面字体 | ✅ PingFang SC / Menlo / Songti SC | 替换上游硬写的 `Microsoft YaHei UI` |
| 自我更新 | ⛔ 主动拦死 | 上游更新器会拉 Windows `.exe`，在 mac 上这不是"不支持"是"会做错事" |
| 从浏览器读取登录态（Cookie） | ✅ 静态解密已通，不启动浏览器 | 本机 Chrome 159 的 272 条、Edge 的 1210 条 v10 密文全部解出，域名头 100% verified；19 项单测 |
| ⌘ 键位 / 通知 / 移到废纸篓 | 🚧 待接 | 上游 `to_recycle_bin()` 在非 Windows 返回 `False` |
| 百度/夸克/123/Mega 网盘 | 🚧 需编译 Go 引擎 | 纯 Go 无 cgo，`GOOS=darwin GOARCH=arm64` 可交叉编译；不装也不影响视频功能 |
| `.app` / `.dmg` 成品包 | ✅ 已产出并独立验收 | `dist/LinkDownloaderMac-2.9.2-macos-arm64.dmg` 70 MB；跑**产物里的二进制**自检得到 `secure store: ok`、`ffmpeg` 指向包内自带副本、`[mac-overlay] installed`；验收脚本 0 项失败，dmg 校验和独立复算一致 |
| 双击直接打开 | ⛔ 做不到 | 只有 ad-hoc 签名，没办 Apple 开发者签章。第一次必须右键「打开」或在 系统设置 → 隐私与安全性 里点放行。**我不会对你说"下载双击就能开"** |

## 上手（当前阶段：源码运行）

```sh
git clone <本仓库> && cd <本仓库>
/usr/local/bin/python3.14 -m venv .venv
.venv/bin/pip install "yt-dlp[default,curl-cffi]==2026.12.12" "yt-dlp-ejs==0.9.0" \
  "PySide6-Essentials==6.12.0" "pyinstaller==6.22.3" requests segno zxing-cpp
.venv/bin/python mac/tools/sync_upstream.py --check      # 先看探针是否全绿
QT_QPA_PLATFORM=offscreen .venv/bin/python -c "import sys;sys.path.insert(0,'.');\
from mac import overlay; overlay.install()"              # 体检适配层
.venv/bin/python -m mac.overlay                          # 真正打开界面
```

数据落在 `~/Library/Application Support/VideoDownloader`（上游默认逻辑读 `APPDATA`，我们在 import 之前
把它指到 mac 的规范位置，所以这一步也不在上游代码里）。

## 安全说明，说人话

- **主密钥**由 `os.urandom(32)` 生成，存在 macOS 钥匙串（service `com.mizar.linkdownloader.mac`）。
  取用与写入都通过 Security.framework 的 C 接口，**密钥不出现在任何命令行参数里**——`/usr/bin/security`
  这条路做不到这一点（实测它没有从 stdin 读口令的能力，`-w` 不给值就要求 tty 交互输两次），所以
  命令行后端只作为兜底，并在日志里如实标注。
- **每条密文绑它自己的文件**：路径作为 AAD 进 AES-256-GCM。把 A 站点的密文整份复制到 B 站点文件里，
  解密会失败并告诉你原因，而不是安静地拿错账号去登录。
- **钥匙串坏了不是世界末日**：结果分成「不存在 / 读不出 / 内容非法」三态，只有真不存在才创建新密钥；
  读不出时宁可报错也绝不覆盖旧密钥（覆盖了就是永久销毁）。同时提供恢复码——主密钥可导出成一份
  scrypt 口令包裹的文本块，换机器后能整包找回。
- **降级看得见**：万一三级后端全落到最后一级（0600 文件密钥），日志会明确写「本机凭据未受钥匙串保护」，
  不会像上游原生那样悄悄写成明文。

## 已知限制（不藏）

1. 没有 Apple 开发者签名与公证，别的路子都试过后仍需你在「系统设置 → 隐私与安全性」里放行一次。
2. YouTube 需要代理 + 已登录的 Google 账号：出口在数据中心 IP 段会被 `Sign in to confirm you're not a bot`
   拦住；另外它需要 JS 运行时解签名，本机 `node` 存在但上游识别为空，建议 `brew install deno`。
3. B站 4K / 1080P60 需要你自己的大会员账号登录——这是 B 站的限制，不是本移植版的。
4. 全局热键、无边框自绘标题栏在上游是 Windows 专属，macOS 上功能缺失但不影响主流程；⌘ 键位待补。
5. 上游 `to_recycle_bin()` 在非 Windows 返回 `False`（下载器"移除任务同时删文件"走不到废纸篓）。

## 许可与来源

- 上游代码：GPL-3.0，版权归其作者；`vendor/link-downloader/LICENSE` 与 README 里的《使用条款与免责声明》
  **原文保留、未做修改**。分发本项目的任何二进制时，会同时提供可复现的完整对应源码
  （上游 tag + 本目录 + 构建脚本 + 依赖锁）。
- 本项目新增代码（`mac/`）：同样 GPL-3.0。
- 本项目修改过的上游文件数量：**0**。这不是风格偏好，是上面那条核对命令的输出。
- 上游明确禁止将工具用于侵权下载。请只处理你本人依法享有权利或已获授权的内容，仅限个人学习与备份。

## 为什么值得看一眼

上游作者说过不做 macOS，也说过欢迎别人自己做。这句话的两种读法：一种是等他改主意，一种是把补丁做成
不必碰他代码的东西——他日更，我们今晚就跟上。这个项目在做第二种，并且把每一次「跟得上」都留成了
可以当场复跑的命令。
