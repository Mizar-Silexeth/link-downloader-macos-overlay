# 现有 macOS 移植的缺陷审计 · 以及我们的差异点在哪

审计对象：`tgzihg/link-downloader-macos`（下称 tgzihg）。基线：上游 `MoyerZhang-Claude/link-downloader`
v2.9.2（commit 3347acc，2026-12-19 发布）。方法：两仓库全量浅克隆 → 文件级三方 sha256 比对 → 逐行读
mac 相关代码 → 在本机（Apple Silicon / macOS 27.2.1 / Python 3.14.8）实测。所有行号可复查。

---

## 一、致命的一条：它不是「给最新版打 mac 补丁」，是「抱着一份旧代码打补丁」

| 指标 | 上游 v2.9.2 | tgzihg |
| --- | --- | --- |
| 仓库文件数 | 582 | **289** |
| 缺失文件 | — | **298**（`app/` 缺 46、`pan/` 缺 110、`android/` 缺 85、其它 57） |
| 同名但内容不同 | — | 157 |

缺的 46 个 `app/` 文件里含**整个 `app/core/` 包**（`parser.py` `quality.py` `manager.py` `tasks.py`
`cookies.py` `session.py` `subtitles.py` `gallery.py` `direct_media.py` `extractors_api.py`
`errors.py` `redaction.py` …），而它自己补了一个单文件 `app/core.py`。

这说明它 fork 的时间点在上游把 `core.py` 重构成 `core/` 包**之前**——不是落后几个 commit，是落后一次
架构重构，此后无法机械合并。用户侧代价是可感知的：`pan/internal/account/aes.go`、
`pan/internal/core/submission.go` 都缺，内核锁在 `yt-dlp 2026.11.23`（上游 2026.12.12），
`requirements.txt` 里没有 `requests`、没有 `zxing-cpp`（二维码识别）。上游 2.5→2.9.2 那一串
（B站图文、UP 主主页/收藏夹、磁力与种子、多连接加速、Telegram 频道、弹幕烧录、断点续传加固）
mac 用户一个都拿不到。

根因是架构选择：它把 mac 支持写成对上游源文件的直接修改——`main.py:12`、`app/secure_store.py:51/59/75`、
`app/config.py:18/224-230`、`app/browser.py:52/73`、`app/pan.py:77/143/148`、`app/theme.py:178`、
`app/comment_page.py:16`、`app/core_update.py:72/317`、`app/settings_dialog.py:1060`、`app/gui.py:111`
——改上游 9 个文件，加新增 `app/macos_security.py` / `macos.spec` / `MACOS.md`。于是 fork 历史与上游
永久分叉，157 个文件的差异要人肉合。上游 12-13→12-19 六天里发了 2.8.0/2.8.1/2.9.0/2.9.1/2.9.2 五个版本，
这个节奏下手工合并追不上。

公允地说：那些 darwin 分支本身写得不差（`os.startfile` 垫片、`_MEIPASS` 字体路径、`pan.py` 的引擎路径
处理都对症）。问题不在代码质量，在它们坐在了错误的位置上。

---

## 二、`app/macos_security.py` 的六个具体缺陷

这是它的钥匙串后端，也是它「登录信息加密」这个卖点的实现本体。

| # | 位置 | 缺陷 | 后果 | 我们的处置 | 验证状态 |
| --- | --- | --- | --- | --- | --- |
| 1 | `add-generic-password ... -w <密钥>` | 主密钥作为**命令行参数**传给子进程。实测 `/usr/bin/security` 没有从 stdin 读口令的能力：`-w` 不带值时要求 tty 交互输入两次（管道喂单次值直接 `passwords don't match`），`-h` 里也无 `-i`。只要走 CLI 这个暴露面就消不掉 | 同 uid 任意进程可通过 `sysctl KERN_PROC_ARGV` 在写入那一瞬读到密钥 | ctypes 直调 `SecKeychainAddGenericPassword`，密钥全程只在进程内存 | 实测：隔离钥匙串内 Create→Unlock→Add→Find 全 status=0，32 字节二进制密钥原样读回，全程零子进程 |
| 2 | `if result.returncode == 44:` | 拿魔数 44 当「条目不存在」的唯一信号 | 钥匙串被锁 / 用户点「拒绝」是另一种情形，被挤进同一分支 | 三态化 ABSENT / UNAVAILABLE / CORRUPT，只有 ABSENT 才允许创建 | 已实现 |
| 3 | 同上，`returncode==0` 但 stdout 为空 | `bytes.fromhex('')` → 长度 0 → 抛「密钥无效」；上游 `secure_store.read()` 把 `OSError` 吞成 `None` | 真实原因（钥匙串故障）被静默吞掉，用户只看到「登录信息为空」，表现为账号莫名全丢 | 非 ABSENT 一律记日志并从 `describe()` 暴露状态 | 已实现 |
| 4 | 无恢复机制 | 换机 / 误删钥匙串条目 / Time Machine 部分恢复 → 主密钥永久丢失 | 已存登录信息变砖；MACOS.md 只留一句「请勿删除钥匙串中的密钥」，把风险一句话推给用户 | 恢复码：主密钥导出成 scrypt 口令包裹的文本块，可粘贴重建 | 实测：导出→错口令拒绝→篡改拒绝→正确口令还原出同一把密钥，4 条用例全过 |
| 5 | `AES.new(key, MODE_GCM)` 无 AAD | 密文与「它属于哪个文件」不绑定 | 把 `cookies/a.json` 的密文整份搬进 `cookies/b.json`，同一把密钥下 tag 校验照样通过，程序安静地拿 A 站 cookie 去登 B 站 | contextvar 包住 `secure_store.write/read`，把路径喂进 GCM 的 AAD，**不改上游签名** | 实测：同一条密文换 label 后 `unprotect` 抛 `CredentialError` |
| 6 | `from Cryptodome.Cipher import AES` | 依赖 `pycryptodomex` 却没写进 `requirements.txt`，靠 `yt-dlp[default]` 传递依赖混进来 | 上游哪天动 extras，加密后端就在用户点「保存登录」时 `ImportError` | 显式声明并锁 `pycryptodomex==3.24.2` | 已声明 |

它没碰、但 macOS 上照样掉功能的三处（上游自身的行为）：

- `app/config.py:367 ffmpeg_dir()` 只认「程序目录下 `ffmpeg/` 子目录」。我们的处置：多源发现
  （随包 → Application Support → Homebrew → `~/.npm-global/bin` → PATH）。实测从 `ffmpeg: None`
  变成 `ffmpeg: /opt/homebrew/bin`。
- `app/theme.py:105 SANS = 'Microsoft YaHei UI'`，Mac 上不存在，Qt 每次启动打字体别名警告并回落到
  默认宋体感字体。我们的处置：SANS/MONO/SERIF 换成 PingFang SC / Menlo / Songti SC。
- `app/browser.py find_browser()` 只翻注册表与 Program Files。它补了 darwin 分支但**没有补 macOS 上
  Chrome cookie 的解密路径**（Chrome 系在 mac 上是 Keychain `"<品牌> Safe Storage"` + PBKDF2
  salt=`saltysalt` 1003 轮 sha1 → 16 字节 key、AES-**128**-CBC、IV 为 16 个空格、密文带 `v10` 前缀 +
  32 字节 `SHA256(域名)` 校验头），所以「从浏览器导入登录态」在它那儿仍然是坏的。
  > 更正记录（2026-12-21）：我最初写这里时按常见文档记成了 salt=`peanuts`（那是 **Linux**  Chromium 的
  > 参数）。本机 `mac/cookies_mac.py` 用 Chrome 159.0.8154.110 的 272 条与 Edge 的 1210 条真实 v10 密文
  > 实测：`peanuts` 全军覆没，`saltysalt` 60/60 通过。另一处实测纠正：Edge 的 Keychain account 是
  > `Microsoft Edge`，不是 `Edge`（`-a Edge` 返回 rc=44）。两处均已独立复验（`security find-generic-password -g`
  > 只看元数据即可确认 `"acct"<blob>="Microsoft Edge"`）。实现里保留两组候选并用「样本可解 + 填充合法 +
  > 明文可读」当判据，因此版本漂移时会报错而不是硬吐垃圾。
这一条我们正在补。

---

## 三、上游自己留下的明文洞（不是 tgzihg 的错，但两边都没堵）

`app/secure_store.py:36`：

```python
def dpapi(data, protect):
    if os.name != 'nt':
        return data          # ← 非 Windows 原样返回
```

配合 `protect()` 的分支，非 Windows 且没注册后端时文件头写成 `MAGIC_PLAIN = b'VDS0'`——**明文凭据落盘**。
上游实测结果（本机 v2.9.2 原生跑，未打任何补丁）：selftest 直接报 `secure store: FAIL`。
tgzihg 补了钥匙串但没做降级检测：如果哪天钥匙串不работает，它的行为是抛异常（见 #3），不会退回明文，
也不会警告。我们的处置：`MAGIC_PLAIN` 一律视为需要升级的历史文件，并在 UI/日志里标出。

---

## 四、赛道全貌（这一节决定「值不值得发」）

上游 15 个 open issue，与 macos 相关的 issue/PR 共 22 条，其中**至少 9 个第三方 mac 移植已经公开自荐**：

| issue | 日期 | 内容 | 关键事实 |
| --- | --- | --- | --- |
| #49 | 12-15 | `KlaraGraff/link-downloader` | **已通过 Apple 公证**，v2.8.1-mac.2 双击即开；还做了 iOS 版（TestFlight 待审）+ SideStore/AltStore 通道 + 独立《Apple版使用条款》 |
| #33 | 12-12 | 平台层隔离方案 | `app/sysplat.py` + `app/keychain_mac.py`，思路与我们接近，但仍是往上游里加文件 |
| #56 / #9 / #24 / #14 / #41 / #23 | 12 月 | 各式 mac 适配 | 参差 |
| #4 | — | 「能否出 macOS/iOS」功能请求（7 条评论） | 作者在其中**同意**第三方做 Apple 版 |

判读：

1. **「做个 mac 版」本身不再是稀缺品。** 头部对手 KlaraGraff 已握有一项我们短期内拿不到的硬资产——
   Apple 开发者签名 + 公证（99 美元/年 + 证书 + notarization 流水线）。对从 B 站评论区来的零基础用户，
   「下载→双击就开」的价值高于任何密码学正确性。工程上的优越不等于流量上的胜利，这条必须先说清。
2. **可防守的空位只剩一个：跟版速度。** 上游六天发五个版本，而 #49 停在 2.8.1、tgzihg 停在 core 重构前——
   全部是手工 fork。「上游发版后半小时内自动产出可安装的 mac 公证包」这个位置目前是空的，而它只有在
   **补丁与上游零冲突**的前提下才可能自动化。这正是本项目这条架构不变式的唯一变现路径。
3. **合规通道是开的。** 上游 README:80 与 开发说明:182 明文「欢迎 Fork 自行开发 macOS 版」，作者在 #4
   也同意了 Apple 版；README 的《使用条款与免责声明》最后一条又写明「本声明不改变 GPL-3.0 已授予的权利」
   ——即我们挂赞助、收费分发都不被排除，代价是必须遵守 GPL-3.0（衍生代码同源开源、保留版权声明、
   标注修改、分发二进制须同时提供 Corresponding Source）。

---

## 五、我们目前拿出的东西（全部有实测背书，非计划）

- `mac/overlay.py`：7 个注入点，**上游 582 文件改动 0 个**（`check_overlay.py` 用 sha256 树比对机器验证）。
- `mac/keystore.py`：native(ctypes) / cli / file 三级降级 + 三态判定；原生后端在自建隔离钥匙串上跑通
  全链路，不弹授权框、不起子进程。
- `mac/credentials.py`：AES-256-GCM + 路径 AAD + 明文内嵌标记 + 恢复码 + 密钥编号位（为轮换留位）。
- `mac/tests/test_credentials.py`：13 项断言 ALL PASS（往返 / 明文不外泄 / 格式头 / 篡改拒绝 /
  跨文件搬运拒绝 / 换密钥拒绝 / 恢复码往返 / 错口令拒绝 / 恢复块篡改拒绝 / selftest）。
- 真机对照：上游原生 selftest 的 `ffmpeg: None` → `/opt/homebrew/bin`，`secure store: FAIL` → `ok`；
  主程序在 macOS 上 GUI 事件循环稳定存活（`QT_QPA_PLATFORM=offscreen` 25 秒，退出码 124，零 traceback）。

尚未完成（不假装）：内置浏览器的 mac cookie 解密、`⌘` 键位、Go 网盘引擎编译、PyInstaller `.app`
打包与 dmg、以及发布所需的 CI 与签名。
