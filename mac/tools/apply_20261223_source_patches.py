"""2026-12-23 源码手术（主人当面裁定）：

① 软件自更新器不再运行时拦截——直接从 vendor 源码物理剔除：
   删 app/app_update.py、app/update_ui.py，连同 GUI/侧栏/设置页/配置字段/定时检查全部挂点。
② 灰按钮修好：app/browser.py 增加 macOS 分支（找 .app、launch、CDP、进程管理、无窗口的
   profile_processes / close_plain 等价实现），网站登录（Edge/Chrome/Brave + CDP 读 Cookie）
   在 mac 上成为真功能。
③ YouTube 的 Deno JS 运行时（app/runtime_update.py）补 mac 资产与可执行位——之前 nt-only，
   mac 上 YouTube 永远缺 JS 运行时。

每条替换都锚点唯一校验：找不到、找到多处、或者目标文件不存在——当场炸红退出，不静默。
重复执行安全：已改过的锚点会被识别为「已应用」并跳过（幂等）。
"""
from __future__ import annotations

import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
PROJECT = os.path.dirname(os.path.dirname(HERE))
VENDOR = os.path.join(PROJECT, 'vendor', 'link-downloader')
APPLY = os.path.join(VENDOR, 'app')

failures: list[str] = []
applied: list[str] = []


def edit(rel: str, old: str, new: str, tag: str, required: bool = True) -> None:
    p = os.path.join(VENDOR if not rel.startswith('../') else PROJECT, rel) if not os.path.isabs(rel) else rel
    try:
        s = open(p, encoding='utf-8').read()
    except OSError as e:
        failures.append(f'{tag}: 读不到 {p}（{e}）')
        return
    n = s.count(old)
    if n == 0:
        if (new and new in s) or (not new and old not in s):
            applied.append(f'{tag}（已应用，跳过）')
            return
        failures.append(f'{tag}: 锚点 0 命中 —— {rel}')
        return
    if n > 1:
        failures.append(f'{tag}: 锚点 {n} 处命中（要求唯一）—— {rel}')
        return
    open(p, 'w', encoding='utf-8').write(s.replace(old, new))
    applied.append(tag)


def slice_out(rel: str, start_marker: str, end_marker: str, tag: str) -> None:
    p = os.path.join(VENDOR, rel)
    s = open(p, encoding='utf-8').read()
    a = s.find(start_marker)
    if a < 0:
        if start_marker.strip().lstrip('def ').split('(')[0] not in s:
            applied.append(f'{tag}（已切除，跳过）')
        else:
            failures.append(f'{tag}: 起点缺失但目标符号仍在，人工核对')
        return
    b = s.find(end_marker, a)
    if b < 0:
        failures.append(f'{tag}: 找到起点找不到终点')
        return
    open(p, 'w', encoding='utf-8').write(s[:a] + s[b:])
    applied.append(tag)


def block_replace(rel: str, start_marker: str, end_marker: str, new_text: str, tag: str) -> None:
    """把 [start_marker, end_marker) 整段换掉。锚必须唯一存在。"""
    p = os.path.join(VENDOR, rel)
    s = open(p, encoding='utf-8').read()
    if s.count(start_marker) == 0 and new_text[:40] in s:
        applied.append(f'{tag}（已应用，跳过）')
        return
    if s.count(start_marker) != 1 or s.count(end_marker) != 1:
        failures.append(f"{tag}: 锚不唯一（start×{s.count(start_marker)} end×{s.count(end_marker)}）")
        return
    a = s.index(start_marker)
    b = s.index(end_marker)
    if not (a < b):
        failures.append(f'{tag}: start 不在 end 之前')
        return
    open(p, 'w', encoding='utf-8').write(s[:a] + new_text + s[b:])
    applied.append(tag)


def check(rel: str, pred, tag: str) -> None:
    p = os.path.join(VENDOR, rel)
    try:
        s = open(p, encoding='utf-8').read()
    except OSError as e:
        failures.append(f'{tag}: {e}')
        return
    if pred(s):
        applied.append(tag)
    else:
        failures.append(f'{tag}: 未达成')


# ════════════════════════════════ ① 剔除软件自更新器 ════════════════════════════════

# --- update_mixin.py：删四个方法 + import 去 APP_VERSION + 文档头改口
slice_out('app/update_mixin.py',
          "    def _check_app_update(self, clean=True):",
          "    def _tray_message(self, title, text",
          '① update_mixin：删 _check_app_update/_on_app_update/show_update/_install_update')
edit('app/update_mixin.py',
     '"""解析内核、软件升级、更新后重启和重试。"""',
     '"""解析内核更新、更新后重启和重试。\n\n'
     '软件自身的更新通道（app_update / update_ui）已在源码层剔除（2026-12-23 裁定）：\n'
     '不是运行时拦截，是文件不存在、挂点不存在、请求发不出去。\n"""',
     '① update_mixin 文档头')
edit('app/update_mixin.py',
     'from . import APP_VERSION, core, core_update, proc_job, runtime_update, ui',
     'from . import core, core_update, proc_job, runtime_update, ui',
     '① update_mixin 去 APP_VERSION import')

# --- gui.py：信号、connect、启动 5s 检查、12h 再检查、_app_rel 字段、update_hint 注解
edit('app/gui.py',
     '    ui_call = Signal(object)             # 后台线程干完活，把一个函数交回界面线程执行\n    app_update = Signal(object)\n',
     '    ui_call = Signal(object)             # 后台线程干完活，把一个函数交回界面线程执行\n',
     '① gui：删 app_update 信号')
edit('app/gui.py',
     '        self.update_hint: QWidget\n',
     '',
     '① gui：删 update_hint 注解')
edit('app/gui.py',
     '        self._app_rel = None             # 查到的软件新版本（app_update.parse_release 的结果）\n',
     '',
     '① gui：删 _app_rel')
edit('app/gui.py',
     '        self.bridge.app_update.connect(self._on_app_update)\n',
     '',
     '① gui：删 connect')
edit('app/gui.py',
     "        self._app_checked = self._core_checked = 0.0     # 上次检查软件 / 解析内核新版本的时间\n",
     "        self._core_checked = 0.0                         # 上次检查解析内核新版本的时间\n",
     '① gui：_app_checked 字段并入 core')
edit('app/gui.py',
     '        if self.settings.check_app_update:\n            QTimer.singleShot(5000, self._check_app_update)\n',
     '',
     '① gui：删启动 5 秒检查')
edit('app/gui.py',
     '        if s.check_app_update and self._app_rel is None and now - self._app_checked > 12 * 3600:\n'
     '            self._check_app_update(clean=False)\n',
     '',
     '① gui：删 12 小时再检查')

# --- sidebar.py：UpdateHint 小条
edit('app/sidebar.py',
     "        from .update_ui import UpdateHint\n"
     "        self.update_hint = UpdateHint()          # 「新版本 x.y.z · 查看」：查到新版本才出现\n"
     "        self.update_hint.clicked.connect(lambda: self.show_update())\n"
     "        self.update_hint.hide()\n"
     "        foot.addWidget(self.update_hint)\n",
     '',
     '① sidebar：删 UpdateHint 创建')
edit('app/sidebar.py',
     '        self.update_hint.set_collapsed(on)\n',
     '',
     '① sidebar：删 set_collapsed 引用')

# --- settings_dialog.py：_UpdateSignals.app_done、connect、软件更新区、两个方法
edit('app/settings_dialog.py',
     '    app_done = Signal(object, str)         # 软件新版本检查：(新版本信息或 None, 错误)\n',
     '',
     '① settings：删 app_done 信号')
edit('app/settings_dialog.py',
     '        self._sig.app_done.connect(self._app_check_done)\n',
     '',
     '① settings：删 connect')
edit('app/settings_dialog.py',
     "        self._section(lay, '软件更新')\n"
     "        self.app_check_btn = _btn('检查更新', self._check_app)\n"
     "        self.app_update_row = self._row(lay, f'当前版本 {APP_VERSION}', '新版本发布在 GitHub。用安装包装的可以在软件里直接下载并安装；'\n"
     "                                        '免安装版下载新的压缩包，解压成一个新的文件夹来用。设置和历史记录都会保留',\n"
     "                                        self.app_check_btn)\n"
     "        self._row(lay, '启动时检查软件新版本', '有新版本时在侧边栏左下角提示，可以选择跳过某个版本', self._toggle('check_app_update'))\n",
     "        self._section(lay, '软件更新')\n"
     "        self._row(lay, f'当前版本 {APP_VERSION}', 'macOS 移植版没有软件内更新通道（更新器已从源码剔除）；'\n"
     "                                        '升级 = 同步上游源码重新打包。设置、登录、历史记录都在数据目录，重装不丢')\n",
     '① settings：软件更新区改为纯版本展示')
slice_out('app/settings_dialog.py',
          '    def _check_app(self):',
          '    def _import_legacy(self):',
          '① settings：删 _check_app/_app_check_done')

# --- config.py：两个字段
edit('app/config.py',
     "    check_app_update: bool = True   # 启动时检查软件新版本（GitHub 发布页）\n"
     "    skip_app_version: str = ''      # 用户选了「跳过这个版本」的版本号\n",
     '',
     '① config：删 check_app_update / skip_app_version')

# --- help_guide.py：桌面端 FAQ「更新软件」条目按 mac 实况重写（保留安卓 phone 条目原位）
block_replace('app/help_guide.py',
              "    dict(t='更新软件：在哪里更新？下载很慢、打不开怎么办？',",
              "         phone='· 在设置 → 关于 → 致谢与开源许可",
              "    dict(t='更新软件：在哪里更新？',\n"
              "         pc='· macOS 移植版没有软件内更新：更新器已从源码物理剔除（按钮、后台检查、下载全都不存在），软件不会自己变。\\n'\n"
              "            '· 升级办法：同步上游源码、重新打包、覆盖安装（sync_upstream.py + build_app.py）。'\n"
              "              设置、登录、历史记录在数据目录里，重装不动它们。\\n'\n"
              "            '· 解析内核（yt-dlp）的应用内更新仍然在：设置 → 解析内核 →「检查并更新」，下载好后「立即重启」生效。\\n'\n"
              "            '· 在设置 → 关于 → 致谢，点「查看或收起」可离线阅读随包许可原文。',\n",
              '① help_guide：桌面「更新软件」FAQ 重写为 mac 实况')

# --- 物理删除两个更新器文件
for f in ('app/app_update.py', 'app/update_ui.py'):
    p = os.path.join(VENDOR, f)
    if os.path.isfile(p):
        os.remove(p)
        applied.append(f'① 已删除 {f}')
    elif os.path.isfile(os.path.join(PROJECT, '.backups', 'upstream-vendor-20261223', 'app', os.path.basename(f))):
        applied.append(f'① {f}（已删除，备份在 .backups）')
    else:
        failures.append(f'① {f} 删除状态无法确认')

# ════════════════════════════════ ② browser.py mac 移植 ════════════════════════════════

edit('app/browser.py',
     'import logging\nimport json\nimport os\nimport subprocess\n',
     'import logging\nimport json\nimport os\nimport subprocess\nimport sys\n',
     '② browser：import sys')

edit('app/browser.py',
     "NAMES = tuple(k[0] for k in _KNOWN)\nNOT_FOUND = '没有找到 Edge、Chrome 或 Brave 浏览器'\n",
     "NAMES = tuple(k[0] for k in _KNOWN)\nNOT_FOUND = '没有找到 Edge、Chrome 或 Brave 浏览器'\n"
     "_MAC_APPS = (('Edge', 'Microsoft Edge.app', 'com.microsoft.edgemac'),\n"
     "             ('Chrome', 'Google Chrome.app', 'com.google.Chrome'),\n"
     "             ('Brave', 'Brave Browser.app', 'com.brave.Browser'))\n"
     "\n"
     "\ndef _mac_exe(app):\n"
     "    \"\"\"<App>.app → Contents/MacOS/ 里那个真身（真身名可能和 .app 不同名）\"\"\"\n"
     "    bin_dir = os.path.join(app, 'Contents', 'MacOS')\n"
     "    try:\n"
     "        for f in sorted(os.listdir(bin_dir)):\n"
     "            p = os.path.join(bin_dir, f)\n"
     "            if os.path.isfile(p) and os.access(p, os.X_OK):\n"
     "                return p\n"
     "    except OSError:\n"
     "        pass\n"
     "    return None\n"
     "\n"
     "\ndef _installed_mac():\n"
     "    \"\"\"mac 上装了哪些：标准 /Applications、~/Applications，找不到再用 Spotlight 按 bundle id 兜底。\"\"\"\n"
     "    roots = ['/Applications', os.path.expanduser('~/Applications')]\n"
     "    out = []\n"
     "    for name, app, bid in _MAC_APPS:\n"
     "        path = None\n"
     "        for r in roots:\n"
     "            if os.path.isdir(os.path.join(r, app)):\n"
     "                path = os.path.join(r, app)\n"
     "                break\n"
     "        if not path:\n"
     "            try:\n"
     "                r = subprocess.run(['mdfind', f'kMDItemCFBundleIdentifier == \"{bid}\"'],\n"
     "                                   capture_output=True, text=True, timeout=5)\n"
     "                path = next((l.strip() for l in r.stdout.splitlines()\n"
     "                             if l.strip().endswith('.app') and os.path.isdir(l.strip())), None)\n"
     "            except (OSError, subprocess.SubprocessError):\n"
     "                path = None\n"
     "        exe = path and _mac_exe(path)\n"
     "        if exe:\n"
     "            out.append((name, exe))\n"
     "    return out\n"
     "\n"
     "\ndef _profile_processes_posix():\n"
     "    \"\"\"ps 行扫描，判定和 Windows 实现一致：带我们的 profile 目录、排除 browser-page- 后台实例、没有 --type= 的是主进程。\"\"\"\n"
     "    needle = PROFILE_DIR\n"
     "    try:\n"
     "        out = subprocess.run(['ps', '-axww', '-o', 'pid=', '-o', 'args='],\n"
     "                             capture_output=True, text=True, timeout=15).stdout\n"
     "    except (OSError, subprocess.SubprocessError):\n"
     "        return []\n"
     "    rows = []\n"
     "    for line in out.splitlines():\n"
     "        pid, _, cmd = line.strip().partition(' ')\n"
     "        if not pid.isdigit():\n"
     "            continue\n"
     "        if f'--user-data-dir={needle}' not in cmd or f'--user-data-dir={needle}-page-' in cmd:\n"
     "            continue\n"
     "        rows.append((int(pid), '--type=' not in cmd))\n"
     "    return rows\n",
     '② browser：插入 mac 检测与进程扫描助手')

edit('app/browser.py',
     'def installed():\n    """电脑上装了哪些：[(名字, 路径)]，优先的在前面。"""\n    env = os.environ.get\n',
     'def installed():\n    """电脑上装了哪些：[(名字, 路径)]，优先的在前面。"""\n'
     "    if sys.platform == 'darwin':\n        return _installed_mac()\n    env = os.environ.get\n",
     '② browser：installed() mac 分支')

edit('app/browser.py',
     'def available():\n    return os.name == \'nt\' and bool(find_browser()[0])\n',
     'def available():\n    """Windows 和 macOS 都支持内置浏览器登录（2026-12-23 mac 移植）；安卓用系统 WebView，不走这里。"""\n'
     "    return (os.name == 'nt' or sys.platform == 'darwin') and bool(find_browser()[0])\n",
     '② browser：available() 放开 darwin')

edit('app/browser.py',
     "        self.proc = subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,\n"
     "                                     stderr=subprocess.DEVNULL, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))\n",
     "        self.proc = subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,\n"
     "                                     stderr=subprocess.DEVNULL, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),\n"
     "                                     start_new_session=os.name != 'nt')   # mac：自成进程组，kill 时连子进程一起带走\n",
     '② browser：Browser 启动自成进程组（posix）')

edit('app/browser.py',
     "        if self.proc.poll() is None:\n"
     "            # 浏览器是多进程的：连它启动的子进程一起结束\n"
     "            subprocess.run(['taskkill', '/F', '/T', '/PID', str(self.proc.pid)], capture_output=True,\n"
     "                           creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))\n",
     "        if self.proc.poll() is None:\n"
     "            # 浏览器是多进程的：连它启动的子进程一起结束\n"
     "            if os.name == 'nt':\n"
     "                subprocess.run(['taskkill', '/F', '/T', '/PID', str(self.proc.pid)], capture_output=True,\n"
     "                               creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))\n"
     "            else:\n"
     "                import signal\n"
     "                try:\n"
     "                    os.killpg(self.proc.pid, signal.SIGKILL)     # start_new_session：进程组就是它自己\n"
     "                except OSError:\n"
     "                    try:\n"
     "                        self.proc.kill()\n"
     "                    except OSError:\n"
     "                        pass\n"
     "                try:\n"
     "                    self.proc.wait(timeout=3)\n"
     "                except subprocess.TimeoutExpired:\n"
     "                    pass\n",
     '② browser：kill() posix 分支')

edit('app/browser.py',
     "    后台打开网页用的（webpage.py，browser-page-…）不算：它没有窗口，自己会关。\"\"\"\n"
     "    needle = PROFILE_DIR.replace(\"'\", \"''\")\n",
     "    后台打开网页用的（webpage.py，browser-page-…）不算：它没有窗口，自己会关。\"\"\"\n"
     "    if os.name != 'nt':\n        return _profile_processes_posix()\n"
     "    needle = PROFILE_DIR.replace(\"'\", \"''\")\n",
     '② browser：profile_processes() posix 早退')

edit('app/browser.py',
     'def close_plain(timeout=10):\n'
     '    """关掉登录用的浏览器：先像点窗口的 × 一样正常关闭（这样 Cookie 会写回磁盘），关不掉再强制结束。"""\n'
     '    procs = profile_processes()\n',
     'def close_plain(timeout=10):\n'
     '    """关掉登录用的浏览器：先像点窗口的 × 一样正常关闭（这样 Cookie 会写回磁盘），关不掉再强制结束。"""\n'
     "    if os.name != 'nt':\n"
     "        import signal\n"
     "        procs = profile_processes()\n"
     "        for pid, main in procs:                 # 主进程先 SIGTERM：相当于点 ×，Cookie 会落盘\n"
     "            if main:\n"
     "                try:\n"
     "                    os.kill(pid, signal.SIGTERM)\n"
     "                except OSError:\n"
     "                    pass\n"
     "        t0 = time.monotonic()\n"
     "        while procs and time.monotonic() - t0 < timeout:\n"
     "            time.sleep(0.5)\n"
     "            procs = profile_processes()\n"
     "        for pid, _main in procs:\n"
     "            try:\n"
     "                os.kill(pid, signal.SIGKILL)\n"
     "            except OSError:\n"
     "                pass\n"
     "        if procs:\n"
     "            time.sleep(1)\n"
     "        return\n"
     '    procs = profile_processes()\n',
     '② browser：close_plain() posix 分支')

# ════════════════════════════════ ③ runtime_update.py：Deno mac 化 ════════════════════════════════

edit('app/runtime_update.py',
     "DENO = os.path.join(RUNTIME_DIR, 'deno.exe')\n",
     "DENO = os.path.join(RUNTIME_DIR, 'deno.exe' if os.name == 'nt' else 'deno')\n",
     '③ deno：路径按平台')
edit('app/runtime_update.py',
     'def _asset_name():\n'
     "    arch = 'aarch64' if platform.machine().upper() in ('ARM64', 'AARCH64') else 'x86_64'\n"
     "    return f'deno-{arch}-pc-windows-msvc.zip'\n",
     'def _asset_name():\n'
     "    arch = 'aarch64' if platform.machine().upper() in ('ARM64', 'AARCH64') else 'x86_64'\n"
     "    if platform.system() == 'Darwin':\n"
     "        return f'deno-{arch}-apple-darwin.zip'\n"
     "    return f'deno-{arch}-pc-windows-msvc.zip'\n",
     '③ deno：mac 资产名')
edit('app/runtime_update.py',
     'def supported():\n'
     '    """只有 Windows 电脑版需要（安卓版用系统 WebView 的 V8）。"""\n'
     "    return os.name == 'nt' and platform.machine().upper() in ('AMD64', 'X86_64', 'ARM64', 'AARCH64')\n",
     'def supported():\n'
     '    """Windows 电脑版和 macOS 移植版都需要（yt-dlp 在两个平台都靠 JS 运行时解 YouTube 签名）；安卓用系统 WebView 的 V8。"""\n'
     "    return (os.name == 'nt' or platform.system() == 'Darwin') and platform.machine().upper() in ('AMD64', 'X86_64', 'ARM64', 'AARCH64')\n",
     '③ deno：supported() 放开 darwin')
edit('app/runtime_update.py',
     "        tmp_exe = DENO + '.new'\n"
     "        with zipfile.ZipFile(part) as z, z.open('deno.exe') as src, open(tmp_exe, 'wb') as dst:\n"
     "            while chunk := src.read(1024 * 1024):\n"
     "                dst.write(chunk)\n"
     "        exe_sha = fsutil.sha256(tmp_exe)\n",
     "        tmp_exe = DENO + '.new'\n"
     "        member = 'deno.exe' if os.name == 'nt' else 'deno'\n"
     "        with zipfile.ZipFile(part) as z, z.open(member) as src, open(tmp_exe, 'wb') as dst:\n"
     "            while chunk := src.read(1024 * 1024):\n"
     "                dst.write(chunk)\n"
     "        if os.name != 'nt':\n"
     "            os.chmod(tmp_exe, 0o755)             # unix 二进制要执行位\n"
     "        exe_sha = fsutil.sha256(tmp_exe)\n",
     '③ deno：解包成员与执行位按平台')

# ════════════════════════════════ ④ 我们自己的 overlay 改口 ════════════════════════════════

OV = os.path.join(PROJECT, 'mac', 'overlay.py')
s = open(OV, encoding='utf-8').read()
import re as _re
_m1 = _re.search(r'^# -+ 6\. 自我更新$', s, _re.M)
_m2 = _re.search(r'^# -+ 7\. 谷歌云盘旧令牌$', s, _re.M)
if _m1 and _m2 and _m1.start() < _m2.start():
    old_fn = s[_m1.start():_m2.start()]
elif 'def verify_no_self_update' in s and 'disable_self_update' not in s:
    old_fn = ''   # 已成：第 6 节已改名、旧函数不存在
else:
    old_fn = ''
    failures.append('④ overlay：既找不到 6/7 节标记，也无完成证据')
new_fn = (
    "# ---------------------------------------------------------------- 6. 软件自更新（已从源码剔除，这里只做存在性反证）\n"
    "def verify_no_self_update() -> None:\n"
    "    \"\"\"上游软件自更新器已按主人裁定从 vendor 源码物理剔除（2026-12-23）。\n"
    "    本函数不再拦截任何东西——只做反证：两个更新模块还能被找到，就是剔除失败，当场炸红。\"\"\"\n"
    "    import importlib.util\n"
    "    for mod in ('app.app_update', 'app.update_ui'):\n"
    "        if importlib.util.find_spec(mod) is not None:\n"
    "            _applied['self_update'] = f'剔除失效：{mod} 仍然存在'\n"
    "            raise RuntimeError(_applied['self_update'])\n"
    "    _applied['self_update'] = '源码层已剔除（find_spec 双反证：app_update / update_ui 均不存在）'\n"
    "\n"
    "\n")
if old_fn:
    assert s.count(old_fn) == 1
    s = s.replace(old_fn, new_fn)
    i1 = "    from app import single_instance, app_update, gdrive  # noqa: E402"
    i2 = "    disable_self_update(app_update)"
    if s.count(i1) != 1 or s.count(i2) != 1:
        failures.append(f'④ overlay 挂点异常 import×{s.count(i1)} call×{s.count(i2)}')
    s = s.replace(i1, "    from app import single_instance, gdrive  # noqa: E402")
    s = s.replace(i2, "    verify_no_self_update()")
    assert 'disable_self_update' not in s
    open(OV, 'w', encoding='utf-8').write(s)
    applied.append('④ overlay：disable_self_update → verify_no_self_update（拦截变反证）')

# ════════════════════════════════ ⑤ 完整性口径：tag + 已知补丁面 ════════════════════════════════

SU = os.path.join(PROJECT, 'mac', 'tools', 'sync_upstream.py')
s = open(SU, encoding='utf-8').read()
s = s.replace(
    "    au = read('app/app_update.py')\n    out.append(('app_update.check 存在', 'def check(' in au, '自动更新拦截点'))\n",
    "    gone = (not os.path.isfile(os.path.join(VENDOR, 'app', 'app_update.py'))\n"
    "            and not os.path.isfile(os.path.join(VENDOR, 'app', 'update_ui.py')))\n"
    "    out.append(('软件自更新已从源码剔除', gone, 'app_update.py / update_ui.py 必须不存在'))\n")
s = s.replace(
    "UPSTREAM = 'MoyerZhang-Claude/link-downloader'\n",
    "UPSTREAM = 'MoyerZhang-Claude/link-downloader'\n"
    "# 2026-12-23 主人裁定：更新器与 mac 功能不走运行时拦截，直接改源码。完整性 = tag + 下面这个补丁面。\n"
    "MAC_PATCHED = {'app/browser.py', 'app/runtime_update.py', 'app/config.py', 'app/gui.py',\n"
    "               'app/sidebar.py', 'app/settings_dialog.py', 'app/update_mixin.py', 'app/help_guide.py'}\n"
    "MAC_REMOVED = {'app/app_update.py', 'app/update_ui.py'}\n")
s = s.replace(
    "        a, b = tree_hash(ref), tree_hash(VENDOR)\n"
    "        diff = sorted(k for k in set(a) & set(b) if a[k] != b[k])\n"
    "        extra = sorted(set(b) - set(a))\n"
    "        missing = sorted(set(a) - set(b))\n"
    "        good = not diff and not extra and not missing\n"
    "        return good, (f'与 {tag} 完全一致（{len(b)} 文件）' if good else\n"
    "                      f'改动 {len(diff)} / 多出 {len(extra)} / 缺失 {len(missing)}：{(diff or extra or missing)[:5]}')\n",
    "        a, b = tree_hash(ref), tree_hash(VENDOR)\n"
    "        diff = sorted(k for k in set(a) & set(b) if a[k] != b[k])\n"
    "        extra = sorted(set(b) - set(a))\n"
    "        missing = sorted(set(a) - set(b))\n"
    "        bad = [k for k in diff if k not in MAC_PATCHED] + [k for k in missing if k not in MAC_REMOVED] + extra\n"
    "        good = not bad\n"
    "        return good, (f'与 {tag} + 已知 mac 补丁面一致（改 {len(diff)} 删 {len(missing)}，都在册；{len(b)} 文件）' if good else\n"
    "                      f'超出已知补丁面 {len(bad)}：{bad[:8]}')\n")
assert 'MAC_PATCHED' in s and '软件自更新已从源码剔除' in s, '⑤ sync_upstream 替换未生效'
open(SU, 'w', encoding='utf-8').write(s)
applied.append('⑤ sync_upstream：pristine 判定改为 tag+补丁面白名单')

CO = os.path.join(PROJECT, 'mac', 'tools', 'check_overlay.py')
s = open(CO, encoding='utf-8').read()
s = s.replace(
    "    print('\\n== 上游代码完整性（不许被改动）==')\n"
    "    pristine = sys.argv[1] if len(sys.argv) > 1 else None\n"
    "    if pristine and os.path.isdir(pristine):\n"
    "        a, b = tree_hash(pristine), tree_hash(VENDOR)\n"
    "        only_a = sorted(set(a) - set(b)); only_b = sorted(set(b) - set(a))\n"
    "        diff = sorted(k for k in set(a) & set(b) if a[k] != b[k])\n"
    "        line('文件集合一致', not only_a and not only_b, f'缺 {len(only_a)} 多 {len(only_b)}')\n"
    "        line('内容与上游逐字节一致', not diff, diff[:6])\n"
    "        print(f'  信息：比对 {len(b)} 个文件，改动面 = {len(diff)} 个')\n",
    "    print('\\n== 软件自更新：源码剔除反证（永远跑，不依赖 pristine 参数）==')\n"
    "    import importlib.util\n"
    "    line('app.app_update 模块不存在', importlib.util.find_spec('app.app_update') is None)\n"
    "    line('app.update_ui 模块不存在', importlib.util.find_spec('app.update_ui') is None)\n"
    "    _g = open(os.path.join(VENDOR, 'app', 'gui.py'), encoding='utf-8').read()\n"
    "    line('gui.py 无 app_update / update_hint 挂点', 'app_update' not in _g and 'update_hint' not in _g)\n"
    "    _sigs = open(os.path.join(VENDOR, 'app', 'settings_dialog.py'), encoding='utf-8').read()\n"
    "    line('设置页无「软件里检查更新」残迹', 'check_app_update' not in _sigs and '_check_app(' not in _sigs)\n"
    "\n"
    "    print('\\n== 上游代码完整性（改动面必须 ⊆ 已知 mac 补丁清单）==')\n"
    "    PATCHED = {'app/browser.py', 'app/runtime_update.py', 'app/config.py', 'app/gui.py', 'app/sidebar.py',\n"
    "               'app/settings_dialog.py', 'app/update_mixin.py', 'app/help_guide.py'}\n"
    "    REMOVED = {'app/app_update.py', 'app/update_ui.py'}\n"
    "    pristine = sys.argv[1] if len(sys.argv) > 1 else None\n"
    "    if pristine and os.path.isdir(pristine):\n"
    "        a, b = tree_hash(pristine), tree_hash(VENDOR)\n"
    "        only_a = sorted(set(a) - set(b)); only_b = sorted(set(b) - set(a))\n"
    "        diff = sorted(k for k in set(a) & set(b) if a[k] != b[k])\n"
    "        bad = [k for k in diff if k not in PATCHED] + [k for k in only_a if k not in REMOVED] + only_b\n"
    "        line('改动面 ⊆ 已知补丁清单（无越界文件）', not bad, bad[:6])\n"
    "        line('登录按钮 mac 闸门已放开', \"return (os.name == 'nt' or sys.platform == 'darwin')\" in\n"
    "             open(os.path.join(VENDOR, 'app', 'browser.py'), encoding='utf-8').read())\n"
    "        print(f'  信息：比对 {len(b)} 个文件，改动 {len(diff)}（在册 {len(diff) - len([k for k in diff if k not in PATCHED])}）"
    "删 {len(only_a)}（在册 {len([k for k in only_a if k in REMOVED])}）')\n")
open(CO, 'w', encoding='utf-8').write(s)
if '软件自更新：源码剔除反证' not in s:
    failures.append('⑤ check_overlay 段替换失败：锚没命中')
else:
    applied.append('⑤ check_overlay：剔除反证 + 补丁面白名单判定')

# ════════════════════════════════ 收尾自证 ════════════════════════════════

FINAL = {
    'app/gui.py': ['app_update', 'update_hint', '_check_app_update'],
    'app/sidebar.py': ['UpdateHint', 'update_hint'],
    'app/update_mixin.py': ['_check_app_update', 'show_update', 'UpdateDialog'],
    'app/config.py': ['check_app_update', 'skip_app_version'],
    'app/settings_dialog.py': ['check_app_update', 'app_update_row', '_check_app('],
    'app/browser.py': ["return os.name == 'nt' and bool(find_browser()[0])"],
}
for _rel, _banned in FINAL.items():
    def _mk(banned=_banned):
        return lambda s: all(w not in s for w in banned)
    check(_rel, _mk(), f'终检 {_rel} 无残迹')

import glob as _glob
_imp = re.compile(r'import\s+(?:.*\b)?(?:app_update|update_ui)\b|from \. import [^\n]*(?:\bapp_update\b|\bupdate_ui\b)')
_left = [os.path.relpath(p, VENDOR) for p in _glob.glob(os.path.join(APPLY, '*.py')) + _glob.glob(os.path.join(APPLY, 'core', '*.py'))
         if _imp.search(open(p, encoding='utf-8').read())]
if _left:
    failures.append(f'终检：仍有 import 指向已删模块：{_left}')
else:
    applied.append('终检：app/ 全目录无任何对 app_update / update_ui 的 import')

print('\n'.join('  ✓ ' + t for t in applied))
if failures:
    print('\n'.join('  ✗ ' + t for t in failures))
    sys.exit(1)
print('\n全部锚点命中，源码手术完成。')
