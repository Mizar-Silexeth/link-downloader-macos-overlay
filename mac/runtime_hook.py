"""PyInstaller runtime hook：冻结版启动上游 main.py 之前，先把 macOS 适配层装上。

为什么用 runtime hook 而不是改入口脚本
--------------------------------------
上游 `vendor/link-downloader/main.py` 必须保持零改动（本项目唯一的立身之本，由
`sync_upstream.py --check` 逐字节核对）。PyInstaller 的 runtime hook 在主脚本执行之前运行，
正好是「在 import app.config 之前设好 APPDATA、在建 QApplication 之前打好全部补丁」的位置。

反面做法（也是构建器原本的做法）是直接把 vendor/main.py 当入口而不加任何 hook：那样产出的 .app
**照样能启动**，只是凭据回到明文、字体回落到宋体、ffmpeg 仍然找不到、Windows 自动更新器也没被拦住——
属于最贵的那种错：看着是绿的。构建末尾的 `_verify_overlay_baked_in()` 会把这条硬卡住。
"""
import os
import sys

# 冻结版里 mac/ 与 vendor/ 的相对位置由 spec 的 pathex 保证；这里再兜一层，避免 sys._MEIPASS 变化时抓瞎
BASE = getattr(sys, '_MEIPASS', os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
for p in (BASE, os.path.join(BASE, 'vendor', 'link-downloader')):
    if os.path.isdir(p) and p not in sys.path:
        sys.path.insert(0, p)

try:
    from mac import overlay
    overlay.install(verbose=False)
    sys.stderr.write('[mac-overlay] installed: %s\n' % overlay.applied())
except Exception as exc:                                # noqa: BLE001 装不上也要让程序起来，但要留下痕迹
    sys.stderr.write('[mac-overlay] INSTALL FAILED: %s: %s\n' % (type(exc).__name__, exc))
    raise
