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
