# WS-NOTE v1

> 本文件夹的台账卡：**只增不减**；一个文件夹只有这一份。修正=追加新行（DECISION/NOTE），永不改写旧行。
> 动作：CREATE STATUS ADDFILE EDIT DOWNLOAD TOUCH REMOVE QUARANTINE RENAME PAUSE RESUME RETIRE ARCHIVE DECISION NOTE WARN TURN
> 当前状态 = 最后一条 STATUS/PAUSE/RESUME/RETIRE/ARCHIVE 行。

| 2026-12-21 02:23 | agent@bogon | STATUS | status=active purpose="把上游 link-downloader(Windows/安卓) 以 overlay 适配层形式移植到 macOS 并发布" |
| 2026-12-21 02:23 | agent@bogon | CREATE | ws new 生成：link-downloader-mac__macos-overlay-port__20261221 |
| 2026-12-21 02:33 | agent@bogon | TOUCH | 每轮收尾记账（agent 主动补记） |
| 2026-12-21 02:34 | agent@bogon | NOTE | .venv(455MB) 属可重建物：`/usr/local/bin/python3.14 -m venv .venv && .venv/bin/pip install "yt-dlp[default,curl-cffi]==2026.12.12" "PySide6-Essentials==6.12.0" "pyinstaller==6.22.3"`；随时可整体丢弃 |
| 2026-12-21 02:34 | agent@bogon | ADDFILE | docs/AUDIT-existing-mac-port.md docs/RELEASE-PLAN.md docs/STATE.md docs/reference/tgzihg-macfork/（审计对象原文留存 5 件） |
| 2026-12-21 02:48 | agent@bogon | TOUCH | 每轮收尾记账（agent 主动补记） |
| 2026-12-21 03:2x | agent@bogon | ADDFILE | dist/LinkDownloaderMac-2.9.2-macos-arm64.dmg (70MB, sha256 a1b45bb26986dcb1…c835af) + LinkDownloaderMac.app + CHECKSUMS.txt + SIGNING.txt + BUILD-REPORT.txt |
| 2026-12-21 03:2x | agent@bogon | NOTE | dist(217MB) 是发布产物需保留；build(325MB) 是 PyInstaller 中间物可删；重建：`.venv/bin/python mac/tools/build_app.py` 然后 `bash mac/tools/verify_app.sh`。本机 Gatekeeper 为 assessments disabled，产物签名 adhoc，对外不得声称双击可开 |
| 2026-12-21 03:4x | agent@bogon | RETIRE | docs/reference/tgzihg-macfork/ 退役：主人裁定「三年前的老东西没价值」。保留仅作为缺陷审计的原文凭据，不作任何代码或设计参考 |
| 2026-12-21 03:4x | agent@bogon | DECISION | 基线锁定为上游官方仓库 v2.9.2（B站视频作者本人的高星项目），不再参考任何第三方 mac 改版 |
| 2026-12-21 03:3x | agent@bogon | NOTE | 真机实测：B站两条真下载通过（1920×1080 h264+aac 实测校验），YouTube 因出口节点被风控未验成，X/抖音因我编造链接无效；测试文件 193MB+47MB 已两次送进访达废纸篓 |
| 2026-12-21 03:3x | agent@bogon | DECISION | 未发布：主人条件是「实测后发布」，当前验证面 2/5，不足以对外交付。补差需 ①可过 YouTube 的代理节点 ②真实抖音/X/小红书链接 ③是否测大会员档的决定 |
| 2026-12-23 07:0x | mac@bogon | DECISION | 主人裁定（原话「没让你拦截，剔除源码懂吗」「灰色的按钮想办法修好」）：①软件自更新器从运行时 monkeypatch 改为**源码物理剔除**（删 app_update.py/update_ui.py+全部挂点）；②登录灰按钮在源码层接通 mac（browser.py darwin 分支）；③顺带 Deno JS 运行时 mac 化。旧「上游零改动」原则由本裁定取代，完整性口径改为 tag+补丁面白名单（改8删2） |
| 2026-12-23 07:5x | mac@bogon | EDIT | vendor 源码手术落地：browser.py（_installed_mac/posix 进程管理/start_new_session）、runtime_update.py（apple-darwin 资产+去 .exe+chmod）、update_mixin/gui/sidebar/settings_dialog/config/help_guide 更新面摘除；幂等脚本 mac/tools/apply_20261223_source_patches.py（锚点唯一校验） |
| 2026-12-23 07:5x | mac@bogon | ADDFILE | mac/tests/test_source_strip.py：20 条回归钉死剔除与 mac 闸门（含本机动态项），全绿；六套旧测试全绿；sync_upstream --check「改8删2都在册」 |
| 2026-12-23 07:5x | mac@bogon | NOTE | 实测链：headless Edge CDP 握手 Edg/159 + Cookie 列表往返 + 进程收尾无残留（10/10）；deno-aarch64-apple-darwin.zip 在 GitHub 实存（HTTP 206 真取 1KB）；冻结自检 browser=Edge ok；verify_app.sh 0 失败；装机 PYZ 拆包核无 app_update/update_ui；deno 首次解析 YouTube 时才下载 |
| 2026-12-23 07:5x | mac@bogon | WARN | 本轮自伤两次：apply 脚本在锚未命中时走 s.replace('') 把 overlay.py 逐字符插成 12MB——教训**任何字符串替换前必须 assert 非空锚**。回退靠 git checkout + 守卫重做，成品无损。已把该段改为纯查验式 |
| 2026-12-23 08:0x | mac@bogon | MOVE | 装机旧包 mv 至 .backups/installed-pre-strip-20261223/（同卷 rename，非删除，回退点在位）；新版 cp 入 /Applications（codesign --verify 过、清隔离标记） |
| 2026-12-24 08:4x | mac@bogon | WARN→FIX | 主人实测「登录了还是不行」两项归因：① YouTube 卡「准备组件」= deno 40MB 直连 GitHub 慢速下载中（非故障，08:42 已落位 deno 2.9.10 aarch64-apple-darwin，sha 校验 meta 自动写入）；② 「网盘解析组件未运行」= **我的回归**：pan-engine 当年手动塞旧包没写进 build_app，昨晚干净重建丢了。已固化 install_pan_engine() 进构建流水线（缺源文件如实记 note 不假绿），重构建 0 失败、引擎 24MB 在 Frameworks。装机换代：r1 移 .backups/installed-pre-strip-20261223（改名 r0 保留术前包），运行中进程未受扰 |
| 2026-12-24 08:4x | mac@bogon | NOTE | 登录链路铁证：冻结版 --selftest 独立跑读回 `browser: Edge ok, 80 cookies`——主人 08:23 登录写的 site_youtube.com.bin/site_x.com.bin 在库，内置浏览器 profile 80 条 Cookie 可经 CDP 读回。重启 app 后网盘组件 fatal→ready（PAN_ENGINE_KEY 钥匙串桥为现成代码），YouTube 解析不再缺运行时 |
