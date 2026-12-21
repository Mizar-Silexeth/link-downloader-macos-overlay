"""macOS 适配层总入口：把上游那份 Windows/安卓程序接成能在 Mac 上完整干活的样子。

设计不变式（这条是本项目的立身之本，测试会机器验证）
----------------------------------------------------
`vendor/link-downloader/` 里的任何文件都不许改动一个字节。所有 macOS 支持只经由三条路进入上游：
  1) 环境变量（在 import 上游 config 之前设置）；
  2) 上游自己留的公开扩展点 `secure_store.set_backend()`；
  3) 在 import 之后替换模块属性（monkeypatch）。
因此上游发新版时，我们只需换掉 vendor 快照，本目录一行不动。
对照：tgzihg/link-downloader-macos 用 `if sys.platform == 'darwin'` 直接改上游源文件，改到 9 个文件、
157 个文件与上游产生分叉，从此每次跟版都得手工合并。

每个补丁都注明它对应上游的哪一行，方便核对上游有没有把这块改掉。
"""
from __future__ import annotations

import functools
import os
import shutil
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
PROJECT = os.path.dirname(HERE)
VENDOR = os.path.join(PROJECT, 'vendor', 'link-downloader')

APP_SUPPORT = os.path.expanduser('~/Library/Application Support')
IS_MAC = sys.platform == 'darwin'

_notes: list[str] = []
_applied: dict[str, str] = {}


def log(msg: str) -> None:
    _notes.append(msg)


def applied() -> dict[str, str]:
    return dict(_applied)


def report() -> list[str]:
    return list(_notes)


# ---------------------------------------------------------------- 1. 数据目录
def prepare_data_dir() -> None:
    """上游 app/config.py:95 是 `os.environ.get('APPDATA') or ~`。

    不设的话 macOS 上数据会落在 `~/VideoDownloader`（能跑，但不讲道理）。
    把它指到 ~/Library/Application Support，就与 mac 惯例、以及上游文档里对 Windows 用户的
    说明语义一致；同时 `CONFIG_PATH`、`PENDING` 等派生常量会一起跟过去——必须在 import 之前设。
    """
    if not IS_MAC:
        return
    os.environ.setdefault('APPDATA', APP_SUPPORT)
    target = os.path.join(APP_SUPPORT, 'VideoDownloader')
    os.makedirs(target, exist_ok=True)
    os.chmod(target, 0o700)
    _applied['data_dir'] = target


# ---------------------------------------------------------------- 2. 打开文件/文件夹
def install_startfile_shim() -> None:
    """上游用 `os.startfile()` 打开下载目录 / 播放成品，那是 Windows 独有 API。

    给它一个 `/usr/bin/open` 的实现，注意别 activate：open 默认就会把目标 App 带到前台，
    用 `-g` 让它在后台开，避免下载完一个视频就抢走主人正在用的窗口。
    """
    if not IS_MAC or hasattr(os, 'startfile'):
        return

    def startfile(path, operation=None, *, background=True):    # noqa: ARG001 保持签名近似
        cmd = ['/usr/bin/open'] + (['-g'] if background else []) + [os.fspath(path)]
        return subprocess_run(cmd)

    os.startfile = startfile                                  # type: ignore[attr-defined]
    _applied['startfile'] = '/usr/bin/open -g（后台，不抢前台）'


def subprocess_run(cmd, timeout: int = 20):
    import subprocess
    try:
        return subprocess.run(cmd, capture_output=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as exc:
        log(f'外部命令失败 {cmd[:2]}: {type(exc).__name__}')
        return None


# ---------------------------------------------------------------- 2.5 TLS 根证书
def patch_ssl_ca() -> str:
    """macOS 上 python.org 版解释器**不读系统根证书**（要用户手工跑 Install Certificates.command）。

    不补这一条的样子是：解析全通（yt-dlp 自己带 certifi），一下载到 `fastdl` 就
    `SSL: CERTIFICATE_VERIFY_FAILED: unable to get local issuer certificate`，
    而且报在标准库里，看着像站点或网络问题。真机实测就是这么撞上的（docs/REALWORLD-TEST.md 第 2 节）。
    这里在装适配层时把 certifi 的证书包指给解释器；用户自己配过就不覆盖。
    """
    if not IS_MAC or os.environ.get('SSL_CERT_FILE'):
        _applied['ssl_ca'] = os.environ.get('SSL_CERT_FILE') or '已存在，未覆盖'
        return _applied['ssl_ca']
    try:
        import certifi
        os.environ['SSL_CERT_FILE'] = certifi.where()
        os.environ.setdefault('REQUESTS_CA_BUNDLE', certifi.where())
        _applied['ssl_ca'] = certifi.where()
    except Exception as exc:                              # noqa: BLE001 没装 certifi 就让它走默认，但要说出来
        _applied['ssl_ca'] = f'certifi 不可用（{type(exc).__name__}），下载可能因缺根证书失败'
    return _applied['ssl_ca']


# ---------------------------------------------------------------- 3. ffmpeg
def ffmpeg_candidates() -> list[str]:
    """按优先级列出 ffmpeg 可执行文件位置。上游 config.py:367 只认随包目录，这里放宽。"""
    out = []
    for base in (os.path.join(VENDOR, 'ffmpeg'),
                 os.path.join(getattr(sys, '_MEIPASS', VENDOR), 'ffmpeg'),
                 os.path.join(APP_SUPPORT, 'VideoDownloader', 'ffmpeg')):
        out.append(os.path.join(base, 'ffmpeg'))
    for d in ('/opt/homebrew/bin', '/usr/local/bin', os.path.expanduser('~/.npm-global/bin'),
              os.path.expanduser('~/bin')):
        out.append(os.path.join(d, 'ffmpeg'))
    found = shutil.which('ffmpeg')
    if found:
        out.append(found)
    return out


def patch_ffmpeg(config_module) -> bool:
    """替换 config.ffmpeg_dir：上游找不到就返回 None，导致合并 / 转码 / 弹幕版全部静默失效。"""
    first = next((p for p in ffmpeg_candidates() if os.path.isfile(p) and os.access(p, os.X_OK)), None)
    if not first:
        _applied['ffmpeg'] = 'MISSING（下载能存盘，但音视频合并 / 转格式 / 弹幕版不可用）'
        return False

    def ffmpeg_dir():
        return os.path.dirname(first)

    def ffprobe_path():
        cand = os.path.join(os.path.dirname(first), 'ffprobe')
        return cand if os.path.isfile(cand) else (shutil.which('ffprobe') or cand)

    config_module.ffmpeg_dir = ffmpeg_dir
    # 上游各处若已把 ffmpeg_dir 绑成局部名字，需要逐个改；这里在装载时先扫一遍已加载模块
    for name, mod in list(sys.modules.items()):
        if name.startswith('app.') and getattr(mod, 'ffmpeg_dir', None) is getattr(config_module, '_orig_ffmpeg_dir', ffmpeg_dir):
            mod.ffmpeg_dir = ffmpeg_dir
    setattr(config_module, '_orig_ffmpeg_dir', getattr(config_module, 'ffmpeg_dir', None))
    config_module.ffprobe_path = getattr(config_module, 'ffprobe_path', lambda: ffprobe_path())
    _applied['ffmpeg'] = first
    return True


# ---------------------------------------------------------------- 4. 字体
def patch_fonts(theme_module) -> None:
    """theme.py:105 硬写 'Microsoft YaHei UI'，Mac 上没有；启动时 Qt 会打字体别名警告并回落到
    系统默认（宋体感很强，界面立刻廉价）。换 PingFang SC，并留一份 fallback 链。"""
    changed = []
    for attr, mac_value in (('DEFAULT_SANS', 'PingFang SC'), ('SANS', 'PingFang SC'),
                            ('MONO', 'Menlo')):
        old = getattr(theme_module, attr, None)
        if isinstance(old, str) and old:
            setattr(theme_module, attr, mac_value)
            changed.append(f'{old}->{mac_value}')
    serif = getattr(theme_module, 'SERIF', None)
    if isinstance(serif, str) and serif and serif not in ('Songti SC',):
        theme_module.SERIF = 'Songti SC'
        changed.append(f'{serif}->Songti SC')
    _applied['fonts'] = ', '.join(changed) or '无需替换'


# ---------------------------------------------------------------- 5. ⌘ 键位
def mac_key_sequence(seq: str) -> str:
    """把上游为 Windows 写的键位串翻成 mac 惯例。纯函数，便于单测。

    ⚠️ 关键事实（实测 PySide6 6.12 得出，与直觉相反）：**`Cmd+` 不是 Qt 便携键位串的合法前缀**。
    `QKeySequence('Cmd+L').toString()` 返回空串——它不报错，只是变成一个解析不出来的序列，
    于是快捷键静默失效。Qt 在 portable text 里只认 `Shift+ / Ctrl+ / Alt+ / Meta+ / Keypad+`，
    而 macOS 上的 Command 键对应的正是 **`Meta+`**（`Cmd` 只出现在 toString 的本机化输出里，不是输入 token）。
    照直觉写 'Cmd+' 会把三个高频快捷键全弄坏，比不翻还糟——所以这里翻成 'Meta+'。

    规则（宁少改不多改）：
      · `Ctrl+<单键>` → `Meta+<单键>`：设置(,)、新建解析(L)、搜索(K) 这类应用内快捷键，mac 用户按 ⌘
      · `Ctrl++` → `Meta+=`：mac 上放大惯例是 ⌘=（⌘+ 还要多按 shift）
      · 含 `Alt+` 的不动：那是系统级全局热键的形态（mac 上本来也没注册成功）
      · `Alt+Left/Right` 不动：mac 上 Option+方向键符合预期
      · `QKeySequence.Paste` 等 StandardKey 不经过这里，Qt 自己按平台解析
    """
    if not isinstance(seq, str):
        return seq
    if seq == 'Ctrl++':
        return 'Meta+='
    if seq.startswith('Ctrl+') and 'Alt+' not in seq:
        return 'Meta+' + seq[len('Ctrl+'):]
    return seq


def patch_shortcuts() -> int:
    """Qt 在 macOS 上把 'Ctrl+X' 里的 Ctrl 照字面当 **control 键**，不是 Command。

    上游 `app/gui.py:385-391` 写的是 `QKeySequence('Ctrl+,')` / `Ctrl+L` / `Ctrl+K`，Windows 的
    手感被原样搬到 Mac，于是「设置」「新建解析」「搜索」这三个高频动作要按 control 才生效。
    这里替换 `QtGui.QShortcut`，在构造处翻一次键位。必须在 `import app.gui` 之前跑——
    gui.py 用的是 `from PySide6.QtGui import QShortcut`，一旦 import 完成名字就绑死了。

    全局热键 `Ctrl+Alt+D`（config.py:265，实现在 hotkey.py）不处理：mac 上注册系统级热键要
    辅助功能授权、可能弹权限框，属于要主人在场才动的那一类。
    """
    if not IS_MAC:
        return 0
    try:
        from PySide6 import QtGui
    except Exception:                                     # noqa: BLE001 无 Qt 的纯测试环境里跳过
        return 0
    orig = QtGui.QShortcut
    counter = {'n': 0}

    class MacShortcut(orig):
        def __init__(self, *args, **kwargs):
            seq = list(args)
            if seq:
                first = seq[0]
                if isinstance(first, str):
                    new = mac_key_sequence(first)
                    if new != first:
                        seq[0] = new
                        counter['n'] += 1
                elif isinstance(first, QtGui.QKeySequence):
                    text = first.toString()
                    new = mac_key_sequence(text)
                    if text and new != text:
                        seq[0] = QtGui.QKeySequence(new)
                        counter['n'] += 1
            super().__init__(*seq, **kwargs)

    MacShortcut.__wrapped__ = orig
    QtGui.QShortcut = MacShortcut
    _applied['shortcuts'] = lambda: counter['n']
    return counter['n']


def unpatch_shortcuts() -> None:
    """把 QShortcut 换回去（测试用，避免污染别的用例）。"""
    from PySide6 import QtGui
    cur = getattr(QtGui.QShortcut, '__wrapped__', None)
    if cur is not None:
        QtGui.QShortcut = cur


# ---------------------------------------------------------------- 6. 单实例
def patch_single_instance(module) -> None:
    """single_instance.py:15/33 在非 Windows 直接 `self.primary = True`：能开无数个实例，
    每个都往同一个 SQLite 里写历史。这里补一把 flock，行为向 Windows 的单实例语义看齐。"""
    import fcntl
    lock_handle = {'fh': None}

    orig_init = module.SingleInstance.__init__

    @functools.wraps(orig_init)
    def new_init(self, name=None):
        orig_init(self, name)
        if getattr(self, 'primary', False) and IS_MAC:
            path = os.path.join(os.environ.get('APPDATA', APP_SUPPORT), 'VideoDownloader', 'instance.lock')
            os.makedirs(os.path.dirname(path), exist_ok=True)
            fh = open(path, 'a+', encoding='utf-8')
            try:
                fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                fh.close()
                self.primary = False          # 已有实例在跑：上游会走「唤起已有窗口」那条路
                lock_handle['fh'] = None
                _applied['single_instance'] = '已被别的实例占用，本次拒绝启动'
                return
            fh.seek(0); fh.truncate(); fh.write(str(os.getpid())); fh.flush()
            lock_handle['fh'] = fh
            _applied['single_instance'] = 'flock 已持有'

    module.SingleInstance.__init__ = new_init


# ---------------------------------------------------------------- 6. 自我更新
def disable_self_update(module, reason: str = 'macOS 移植版不自动更新：上游只发布 Windows 安装包，'
                                              '自动更新会把 .exe 灌进来') -> None:
    """上游有内置更新器（拉 release → 跑 setup.exe）。在 mac 上这不是「不支持」而是「会做错事」。
    最安全的接法是让 check() 直接报告无更新，保留手动 `git pull vendor` 的升级路径。"""
    def check(*args, **kwargs):
        log(f'已拦下一次自动更新检查：{reason}')
        return None

    module.check = check
    for fn in ('download_package', 'download_installer'):
        def blocked(*args, _fn=fn, **kwargs):
            raise RuntimeError(f'{_fn} 在 macOS 移植版里被禁用：{reason}')
        setattr(module, fn, blocked)
    _applied['self_update'] = '已拦死，升级请走 sync-upstream 脚本'


# ---------------------------------------------------------------- 7. 谷歌云盘旧令牌
def patch_gdrive_dpapi(module, backend) -> None:
    """gdrive.py:34 用 `from .secure_store import dpapi as _dpapi` 提前绑死了函数引用，
    所以只改 secure_store.dpapi 对它无效——必须点名替换 gdrive._dpapi。
    它只在读 2.5 版之前的旧令牌文件时被用到（Windows DPAPI 密文）。mac 上正常不会命中，
    命中了也只可能是用户从 Windows 机器拷过来的文件：那种情况我们解不开（DPAPI 绑机器），
    与其静默返回半截字节，不如明确报错让人去重新登录。"""
    def dpapi(data, protect):
        if not IS_MAC or os.name == 'nt':
            return data
        raise RuntimeError('这份谷歌云盘令牌是 Windows DPAPI 加密的，只能在那台 Windows 电脑上读；'
                           '请在 Mac 上重新登录一次谷歌云盘')
    module._dpapi = dpapi
    _applied['gdrive_dpapi'] = '已换成会明确报错的版本（原实现在 mac 上原样返回，会把密文当明文用）'


# ---------------------------------------------------------------- 7. 网盘引擎接线
def wire_pan_engine(pan_module, keystore) -> str:
    """让 Mac 上那个 Go 网盘引擎能起来。

    上游桌面版**不设 PAN_ENGINE_KEY**（Windows 靠引擎内部 DPAPI 自取），安卓才用 env 传
    （`PanEngine.kt:164`）。macOS 两样都没有 → 引擎一启动就 fatal「未取得账号加密密钥」，
    连免登录的 Mega/123 都开不了局。这里补桌面版缺的那环：
      - 用钥匙串存一把稳定的 32 字节密钥，hex 成 64 位，设进 `PAN_ENGINE_KEY`（与安卓同格式）；
      - 运行期把 `engine_path` 指到 mac 版二进制（不改 vendor 一个字节）。
    """
    import sys
    try:
        key = keystore.key()                          # 复用钥匙串后端，native 后端不进 argv
        os.environ['PAN_ENGINE_KEY'] = key.hex()      # 64 位十六进制，Go 侧就是这个约定
    except Exception as exc:                          # noqa: BLE001 密钥取不到也别让主程序崩
        _applied['pan_engine'] = f'密钥未取得（{type(exc).__name__}），网盘分区将不可用'
        return _applied['pan_engine']

    orig = pan_module.engine_path

    def engine_path():
        p = os.environ.get('LDM_PAN_ENGINE')          # 显式指定优先（CI / 开发）
        if p and os.path.isfile(p):
            return p
        base = getattr(sys, '_MEIPASS', None)
        cand = []
        if base:
            # 冻结版：_MEIPASS 可能是 Contents/Resources 或 Contents/Frameworks（PyInstaller 会把
            # 数据目录里的 Mach-O 提升到 Frameworks），两处 + MacOS 同级都找一遍，名字带/不带 .exe 都试。
            for d in {base, os.path.dirname(base), os.path.join(base, '..', 'Frameworks'),
                      os.path.dirname(sys.executable)}:
                for n in ('pan-engine', 'pan-engine.exe'):
                    cand.append(os.path.join(d, n))
        cand += [os.path.join(getattr(pan_module, 'ROOT', '.'), 'pan', 'bin', 'pan-engine'),
                 os.path.join(APP_SUPPORT, 'VideoDownloader', 'pan-engine')]
        for c in cand:
            if os.path.isfile(c) and os.access(c, os.X_OK):
                return c
        return orig()                                 # 兜底回上游原逻辑（通常给 .exe 路径）

    pan_module.engine_path = engine_path
    _applied['pan_engine'] = f'PAN_ENGINE_KEY 由钥匙串提供；engine_path→{engine_path()}'
    return _applied['pan_engine']


# ---------------------------------------------------------------- 装配
def install(*, backend=None, verbose: bool = True):
    """按顺序把补丁打全。返回 (secure_store, 凭据后端)。必须在建 QApplication 之前调。"""
    if not IS_MAC:
        log(f'本适配层只在 macOS 上工作，当前平台 {sys.platform}，已跳过')
        return None, None

    prepare_data_dir()
    install_startfile_shim()
    patch_ssl_ca()                                        # 必须早于任何 ssl/网络调用

    if VENDOR not in sys.path:
        sys.path.insert(0, VENDOR)

    from app import config, theme                      # noqa: E402  APPDATA 已设，DATA 会跟着走对位置
    patch_ffmpeg(config)
    patch_fonts(theme)
    patch_shortcuts()                                   # 必须早于 app.gui 的 from-import

    from app import secure_store                       # noqa: E402
    from .credentials import CredentialBackend, install as install_backend
    if backend is None:
        backend = CredentialBackend(log=lambda level, msg: log(f'[{level}] {msg}'))
    install_backend(secure_store, backend)
    _applied['credentials'] = 'AES-256-GCM + 路径 AAD，密钥后端=' + str(backend.selftest())

    from app import single_instance, app_update, gdrive  # noqa: E402
    patch_single_instance(single_instance)
    disable_self_update(app_update)
    patch_gdrive_dpapi(gdrive, backend)

    try:
        from app import pan                              # noqa: E402
        os.environ.setdefault('LDM_PAN_ENGINE', os.path.join(PROJECT, '.tools', 'pan-engine'))
        wire_pan_engine(pan, backend.keystore)
    except Exception as exc:                             # noqa: BLE001 引擎缺失只影响网盘分区，不拖垮主程序
        _applied['pan_engine'] = f'未接线（{type(exc).__name__}: {exc}）'

    if verbose:
        for k, v in _applied.items():
            print(f'  · {k:16s} {v}')
    return secure_store, backend


def run_upstream(argv=None):
    """装好后启动上游主程序（与 vendor/main.py 的 __main__ 分支等价）。"""
    install()
    argv = list(sys.argv[1:] if argv is None else argv)
    from app.single_instance import SingleInstance
    instance = SingleInstance()
    try:
        if instance.primary:
            from app import logsafe
            from app.config import DATA
            logsafe.enable_crash_log(DATA)
            from app.gui import run
            run(instance)
    finally:
        try:
            instance.close()
        except Exception:                              # noqa: BLE001 关窗口时释放锁失败不值得崩
            pass
    return 0


if __name__ == '__main__':
    sys.exit(run_upstream())
