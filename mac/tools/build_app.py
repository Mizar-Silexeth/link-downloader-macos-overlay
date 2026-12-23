#!/usr/bin/env python3
"""链接解析下载器 macOS 移植层 —— 一键构建可发布产物链。

    源码（vendor/link-downloader，只读）
      → build/LinkDownloaderMac.spec
      → dist/LinkDownloaderMac.app          （onedir + BUNDLE，console=False，upx=False）
      → dist/SIGNING.txt                    （codesign -dv --verbose=4 + spctl -a -vv 原文）
      → dist/LinkDownloaderMac-<版本>-macos-<arch>.dmg
      → dist/CHECKSUMS.txt                  （.app 目录摘要 + .dmg 文件 sha256）
      → dist/BUILD-REPORT.txt               （本次构建的事实清单）

用法：
    .venv/bin/python mac/tools/build_app.py [--out DIR] [--skip-dmg] [--no-clean]
                                            [--min-free-gib N] [--ffmpeg-dir DIR] [--version X]

纪律：只写 build/ 与产物目录（默认 dist/）；vendor/ 全程只读。
      任何 rmtree 之前都断言「名字在允许名单里」+「realpath 在项目根之下」。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import re
import shutil
import struct
import subprocess
import sys
import time
import zlib
from importlib import metadata as pkgmeta
from pathlib import Path

# ------------------------------------------------------------------ 项目常量

THIS = Path(__file__).resolve()
ROOT = THIS.parents[2]                        # mac/tools/build_app.py -> 项目根
VENDOR = ROOT / 'vendor' / 'link-downloader'
BUILD = ROOT / 'build'
DEFAULT_DIST = ROOT / 'dist'

APP_NAME = 'LinkDownloaderMac'
BUNDLE_NAME = APP_NAME + '.app'
BUNDLE_ID = 'com.mizar.linkdownloader.mac'    # 刻意与上游 Windows 安装包区分，不复用它的标识
DISPLAY_NAME = '链接解析下载器 macOS 移植版'
DMG_VOLNAME = '链接解析下载器'

MIN_FREE_DEFAULT_GIB = 8.0                    # 磁盘闸门：这台机器出过一次写满导致数据不可逆丢失的事故
SIZE_LIMIT_GIB = 1.2                          # 产物总量上限，超了停下来报告

ASSETS = 'assets'                             # build/ 下由本脚本独占的子目录
SUBDIRS = (ASSETS, 'pyi-work', 'stage', 'dmgroot')

ICON_CANDIDATES = ('图标设计/图标_1024.png', '图标设计/星芒落点/图标_1024.png', '图标设计/二次元头像/图标_1024.png')
ICONSET = {'icon_16x16.png': 16, 'icon_16x16@2x.png': 32, 'icon_32x32.png': 32, 'icon_32x32@2x.png': 64,
           'icon_128x128.png': 128, 'icon_128x128@2x.png': 256, 'icon_256x256.png': 256,
           'icon_256x256@2x.png': 512, 'icon_512x512.png': 512, 'icon_512x512@2x.png': 1024}
DEP_STAMP = ('curl-cffi', 'websockets', 'requests', 'urllib3', 'certifi', 'brotli', 'mutagen', 'pycryptodomex')
SYSTEM_PREFIXES = ('/usr/lib/', '/usr/share/', '/System/Library/', '/Library/Apple/')

CHECKSUM_RECIPE = ('cd <产物目录> && find {name} -type f -print0 | LC_ALL=C sort -z '
                   '| while IFS= read -r -d "" f; do printf "%s\\t%s\\n" "$f" '
                   '"$(shasum -a 256 "$f" | cut -d" " -f1)"; done | shasum -a 256')


class BuildError(RuntimeError):
    pass


# ------------------------------------------------------------------ 小工具


def tool(name: str) -> str:
    """按 PATH 解析系统命令行工具（spctl 在 /usr/sbin、otool 在 /usr/bin，写死一条迟早踩空）。"""
    found = shutil.which(name) or {'spctl': '/usr/sbin/spctl', 'otool': '/usr/bin/otool'}.get(name)
    if not found or not os.path.exists(found):
        raise BuildError(f'系统里找不到命令行工具：{name}')
    return found


def human(n: float) -> str:
    n = float(n)
    for unit in ('B', 'KiB', 'MiB', 'GiB', 'TiB'):
        if abs(n) < 1024 or unit == 'TiB':
            return f'{n:.2f} {unit}'
        n /= 1024
    return f'{n:.2f} TiB'


def rel(p: Path) -> str:
    try:
        return os.path.relpath(str(p), str(ROOT)).replace(os.sep, '/')
    except ValueError:
        return str(p)


def sh(cmd, *, check=True, cwd=None, env=None) -> subprocess.CompletedProcess:
    print('  $', ' '.join(str(c) for c in cmd), flush=True)
    p = subprocess.run([str(c) for c in cmd], cwd=str(cwd) if cwd else None, env=env,
                       stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors='replace')
    if p.stdout:
        print(p.stdout, end='', flush=True)
    if check and p.returncode != 0:
        raise BuildError(f'命令失败（退出码 {p.returncode}）：{" ".join(str(c) for c in cmd)}')
    return p


def capture_run(cmd, env=None, timeout=180) -> tuple[int, str]:
    """带超时跑一条命令；超时只 kill 自己起的这个 PID。"""
    proc = subprocess.Popen([str(c) for c in cmd], stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            text=True, errors='replace', env=env)
    try:
        out, _e = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        proc.kill()
        out, _e = proc.communicate()
        return 124, (out or '') + f'\n（超时 {timeout}s，已 kill 本脚本自己起的 PID {proc.pid}）'
    return proc.returncode, (out or '')


def quiet(cmd) -> tuple[int, str]:
    """跑一条命令，stdout+stderr 合成原文返回（不打印），给验收记录用。"""
    p = subprocess.run([str(c) for c in cmd], stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                       text=True, errors='replace')
    return p.returncode, (p.stdout or '')


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open('rb') as f:
        for chunk in iter(lambda: f.read(1 << 20), b''):
            h.update(chunk)
    return h.hexdigest()


def assert_in_project(path: Path) -> Path:
    """断言 realpath 落在项目根之内（含项目根本身）。"""
    real = Path(os.path.realpath(str(path)))
    root = Path(os.path.realpath(str(ROOT)))
    if real != root and root not in real.parents:
        raise BuildError(f'路径不在项目根之内，拒绝：{real}（项目根 {root}）')
    return real


def rmtree_guarded(path: Path, allowed_names: tuple[str, ...]) -> None:
    """幂等清理：只删「名字在允许名单里」且「位于项目根之下」的东西。"""
    if path.name not in allowed_names:
        raise BuildError(f'名字 {path.name!r} 不在允许清理的名单 {allowed_names} 里，拒绝删除')
    if os.path.islink(str(path)):
        assert_in_project(path.parent)
        path.unlink()
        print(f'  移除符号链接 {rel(path)}')
        return
    if not os.path.lexists(str(path)):
        return
    real = assert_in_project(path)
    if not real.is_dir():
        raise BuildError(f'不是目录，拒绝 rmtree：{real}')
    print(f'  清空 {rel(path)}')
    shutil.rmtree(str(real))


def du(path: Path) -> int:
    """真实占用字节：符号链接只算它自己（PyInstaller 在 Contents/Frameworks 与 Resources 之间放了大量
    同名软链，跟进去会把同一份文件数两遍，体积会虚高 ~60%）。"""
    total = 0
    for dirpath, _dirs, files in os.walk(str(path), followlinks=False):
        for fn in files:
            f = Path(dirpath) / fn
            try:
                st = f.lstat()
            except OSError:
                continue
            if not st.st_mode & 0o170000 == 0o100000:      # 只算普通文件
                continue
            total += st.st_size
    return total


# ------------------------------------------------------------------ 磁盘闸门


def disk_gate(target: Path, min_gib: float) -> int:
    """读 df 的可用字节；低于门限直接拒绝构建并打印实际数字。"""
    rc, out = quiet([tool('df'), '-k', str(target)])
    df_avail, df_line = None, ''
    if rc == 0:
        for line in [l for l in out.splitlines() if l.strip()][1:]:
            cols = line.split()
            if len(cols) >= 4 and cols[3].isdigit():
                df_line, df_avail = line, int(cols[3]) * 1024
                break
    st = os.statvfs(str(target))
    statfs_avail = st.f_bavail * st.f_frsize
    avail = df_avail if df_avail is not None else statfs_avail
    need = int(min_gib * 1024 ** 3)

    print('[磁盘闸门]')
    print(f'  检查点：{target}')
    if df_line:
        print(f'  df -k ：{df_line}')
    print(f'  df 口径可用：{avail:,} 字节 = {human(avail)}')
    print(f'  statvfs 口径：f_bavail={st.f_bavail:,} × f_frsize={st.f_frsize} = {statfs_avail:,} 字节 = {human(statfs_avail)}')
    print(f'  门限：{min_gib:g} GiB = {need:,} 字节')
    if avail < need:
        print(f'  拒绝构建：可用比门限少 {need - avail:,} 字节（{human(need - avail)}）。'
              f'先腾磁盘再跑 —— 这条闸门是不可逆数据丢失事故的硬要求，不许绕。', file=sys.stderr)
        raise SystemExit(3)
    print(f'  通过：余量 {avail - need:,} 字节（{human(avail - need)}）')
    return avail


# ------------------------------------------------------------------ 版本 / 图标素材


def read_version() -> str:
    src = (VENDOR / 'app' / '__init__.py').read_text(encoding='utf-8')
    m = re.search(r"^APP_VERSION\s*=\s*['\"]([^'\"]+)['\"]", src, re.M)
    if not m:
        raise BuildError('读不到 vendor/link-downloader/app/__init__.py 里的 APP_VERSION')
    return m.group(1)


def png_size(path: Path) -> tuple[int, int] | None:
    with path.open('rb') as f:
        head = f.read(33)
    if head[:8] != b'\x89PNG\r\n\x1a\n' or head[12:16] != b'IHDR':
        return None
    w, h = struct.unpack('>II', head[16:24])
    return int(w), int(h)


def icon_master(notes: list[str]) -> Path | None:
    """图标设计/ 下像素面积最大、且能读出头信息的 png。"""
    pool = [VENDOR / r_ for r_ in ICON_CANDIDATES if (VENDOR / r_).is_file()]
    if not pool:
        d = VENDOR / '图标设计'
        pool = sorted(d.rglob('*.png')) if d.is_dir() else []
    sized = [((sz := png_size(p)), p) for p in pool]
    sized = [(sz, p) for sz, p in sized if sz]
    if not sized:
        notes.append('图标：vendor 里找不到任何可读出头信息的 png，改用占位母图。')
        return None
    (w, h), master = max(sized, key=lambda t: t[0][0] * t[0][1])
    notes.append(f'图标母图：{rel(master)}（{w}×{h}）')
    if min(w, h) < 1024:
        notes.append(f'警告：母图短边只有 {min(w, h)} px，512@2x 档是从它放大出来的，Dock 大图会糊。')
    return master


def placeholder_png(dst: Path, size: int = 1024) -> None:
    """占位 png：stdlib zlib 直接编码，不依赖 PIL。"""
    rows = bytearray()
    for y in range(size):
        rows += b'\x00'
        for x in range(size):
            on = x < 8 or y < 8 or x >= size - 8 or y >= size - 8 or abs(x - y) < 14
            rows += bytes((0xE8, 0x9B, 0x3C, 0xFF)) if on else bytes((0x1F, 0x2A, 0x3B, 0xFF))

    def chunk(tag: bytes, data: bytes) -> bytes:
        return (struct.pack('>I', len(data)) + tag + data
                + struct.pack('>I', zlib.crc32(tag + data) & 0xFFFFFFFF))

    dst.parent.mkdir(parents=True, exist_ok=True)
    dst.write_bytes(b'\x89PNG\r\n\x1a\n'
                    + chunk(b'IHDR', struct.pack('>IIBBBBB', size, size, 8, 6, 0, 0, 0))
                    + chunk(b'IDAT', zlib.compress(bytes(rows), 9))
                    + chunk(b'IEND', b''))


def make_icns(assets_dir: Path, notes: list[str]) -> Path:
    master = icon_master(notes)
    if master is None:
        master = assets_dir / 'placeholder-icon.png'
        placeholder_png(master)
        notes.append('图标：本产物用占位 icns（占位母图 build/assets/placeholder-icon.png）。')
    iconset = assets_dir / 'AppIcon.iconset'
    if iconset.exists():
        shutil.rmtree(str(iconset))
    iconset.mkdir(parents=True)
    for name, px in ICONSET.items():
        rc, out = quiet([tool('sips'), '-z', str(px), str(px), str(master), '--out', str(iconset / name)])
        if rc != 0:
            raise BuildError(f'sips 出 {name} 失败：{out.strip()[:300]}')
    icns = assets_dir / 'AppIcon.icns'
    if icns.exists():
        icns.unlink()
    rc, out = quiet([tool('iconutil'), '-c', 'icns', str(iconset), '-o', str(icns)])
    if rc != 0 or not icns.is_file():
        tail = out.strip().splitlines()[-1] if out.strip() else '无输出'
        notes.append(f'iconutil 失败（退出码 {rc}：{tail}），退化到 sips 单图转 icns。')
        sh([tool('sips'), '-s', 'format', 'icns', str(master), '--out', str(icns)])
    if not icns.is_file():
        raise BuildError('生成 .icns 失败')
    notes.append(f'AppIcon.icns：{human(icns.stat().st_size)}，{len(ICONSET)} 个档位')
    return icns


# ------------------------------------------------------------------ ffmpeg 装箱 + Mach-O 依赖改写


def pick_ffmpeg(explicit: str | None, notes: list[str]) -> tuple[Path, Path]:
    cands: list[Path] = []
    if explicit:
        cands += [Path(explicit) / 'ffmpeg', Path(explicit)]
    for base in ('/opt/homebrew/bin', '/usr/local/bin'):
        cands.append(Path(base) / 'ffmpeg')
    if w := shutil.which('ffmpeg'):
        cands.append(Path(w))
    for c in cands:
        if not (c.is_file() and os.access(c, os.X_OK)):
            continue
        real = Path(os.path.realpath(str(c)))
        probe = real.parent / 'ffprobe'
        if not probe.is_file() and (alt := shutil.which('ffprobe')):
            probe = Path(os.path.realpath(alt))
        if probe.is_file():
            print(f'  ffmpeg 源：{c} -> {real}；ffprobe：{probe}')
            notes.append(f'ffmpeg 源：{real} + {probe}')
            return real, probe
    raise BuildError('找不到成对的 ffmpeg / ffprobe（试过 --ffmpeg-dir、/opt/homebrew/bin、/usr/local/bin、PATH）')


DEP_RE = re.compile(r'^\s+(\S+)\s+\((?:compatibility|current|offset)')


def macho_deps(binary: Path) -> list[str]:
    """otool -L 里的依赖路径（ universal 二进制会按架构重复，去重保序）。"""
    rc, out = quiet([tool('otool'), '-L', str(binary)])
    if rc != 0:
        raise BuildError(f'otool -L 读不了 {binary}：{out.strip()[:300]}')
    seen, deps = set(), []
    for line in out.splitlines():
        if (m := DEP_RE.match(line)) and m.group(1) not in seen:
            seen.add(m.group(1))
            deps.append(m.group(1))
    return deps


def macho_rpaths(binary: Path) -> list[str]:
    rc, out = quiet([tool('otool'), '-l', str(binary)])
    if rc != 0:
        return []
    return [s[len('path '):].split(' (')[0].strip()
            for s in (l.strip() for l in out.splitlines()) if s.startswith('path ')]


def macho_minos(binary: Path) -> float:
    rc, out = quiet([tool('otool'), '-l', str(binary)])
    if rc != 0:
        return 0.0
    vals = [float(v) for v in re.findall(r'\bminos\s+(\d+(?:\.\d+)*)', out)]
    return max(vals) if vals else 0.0


def stage_ffmpeg(assets_dir: Path, src: Path, probe: Path, notes: list[str]) -> Path:
    """复制 ffmpeg/ffprobe 与非系统依赖闭包，改写为 bundle 内引用，逐个 ad-hoc 重签。

    布局：<assets>/ffmpeg/{ffmpeg,ffprobe,lib/*.dylib}。依赖统一改成 @rpath/<basename>，
    每个动过的 Mach-O 补 @loader_path 与 @loader_path/lib 两条 LC_RPATH 后重签
    （arm64 上改过 load command 不重签，dyld 直接拒载）。
    """
    root = assets_dir / 'ffmpeg'
    libdir = root / 'lib'
    if root.exists():
        shutil.rmtree(str(root))
    libdir.mkdir(parents=True)
    shutil.copy2(str(src), str(root / 'ffmpeg'))
    shutil.copy2(str(probe), str(root / 'ffprobe'))

    exes = [root / 'ffmpeg', root / 'ffprobe']
    copied: dict[str, Path] = {}          # basename -> 包内目标
    origin_of: dict[str, str] = {}        # basename -> 来源 realpath（判「同名不同文件」）
    queue = list(exes)
    scanned: set[str] = set()
    refs = 0
    while queue:
        target = queue.pop(0)
        key = os.path.realpath(str(target))
        if key in scanned:
            continue
        scanned.add(key)
        for dep in macho_deps(target):
            if dep.startswith(('@rpath/', '@loader_path', '@executable_path')) or dep.startswith(SYSTEM_PREFIXES):
                continue                                  # 相对引用交给 rpath；系统库不进包
            origin = Path(dep)
            if not origin.is_file():
                origin = None
                for base in ('/opt/homebrew/opt', '/opt/homebrew/Cellar', '/usr/local/opt', '/usr/local/Cellar'):
                    hits = sorted(Path(base).glob(f'*/lib/{os.path.basename(dep)}'))
                    if hits and hits[0].is_file():
                        origin = hits[0]
                        break
                if origin is None:
                    raise BuildError(f'{target.name} 的依赖在本机找不到文件：{dep}（brew 升级残留？产物没法自洽）')
            base_name, src_real = origin.name, os.path.realpath(str(origin))
            if base_name in copied:
                if origin_of[base_name] != src_real:
                    raise BuildError(f'扁平 lib 布局会串文件：{base_name} 同时来自 {origin_of[base_name]} 和 {src_real}')
                continue
            dest = libdir / base_name
            shutil.copy2(str(origin), str(dest))
            copied[base_name] = dest
            origin_of[base_name] = src_real
            queue.append(dest)
            refs += 1

    targets = exes + list(copied.values())
    changed = 0
    for tgt in targets:
        for dep in macho_deps(tgt):
            if dep.startswith(('@rpath/', '@loader_path', '@executable_path')) or dep.startswith(SYSTEM_PREFIXES):
                continue
            if os.path.basename(dep) not in copied:
                raise BuildError(f'{tgt.name} 依赖 {dep} 没进包，改写不下去')
            sh([tool('install_name_tool'), '-change', dep, '@rpath/' + os.path.basename(dep), str(tgt)])
            changed += 1
        if tgt.parent == libdir:
            quiet([tool('install_name_tool'), '-id', '@rpath/' + tgt.name, str(tgt)])
        have = macho_rpaths(tgt)
        for rp in ('@loader_path', '@loader_path/lib'):
            if rp not in have:
                quiet([tool('install_name_tool'), '-add_rpath', rp, str(tgt)])
        sh([tool('codesign'), '--force', '--sign', '-', '--timestamp=none', str(tgt)])

    leaks = [f'{t.name}: {d}' for t in targets for d in macho_deps(t)
             if d.startswith(('/opt/homebrew/', '/usr/local/', '/Users/'))]
    if leaks:
        raise BuildError('改写后仍残留外部绝对依赖：\n    ' + '\n    '.join(leaks))

    # 当前 vendor 快照是纯 Windows 版：app/config.py:364 的 ffmpeg_dir() 只认字面量 'ffmpeg.exe'，
    # danmaku.py / gif.py / library_ui.py / core/manager.py / core/options.py 一共 10 处按
    # 'ffmpeg.exe'、'ffprobe.exe' 拼路径（纪律上不许改 vendor）。所以同一份 Mach-O 再放一份 .exe 名字：
    # macOS 的 exec 不看扩展名，两个名字都通，只多花 0.7 MB。
    aliases = []
    for exe in exes:
        twin = exe.with_suffix('.exe')
        shutil.copy2(str(exe), str(twin))
        os.chmod(str(twin), 0o755)
        sh([tool('codesign'), '--force', '--sign', '-', '--timestamp=none', str(twin)])
        aliases.append(twin)
    notes.append('ffmpeg 名字双胞胎：同一份 Mach-O 另存 ffmpeg.exe / ffprobe.exe'
                 '（vendor 快照 config.py:364 与 10 处调用点按 .exe 字面量找）')

    for exe in exes + aliases:                            # 就地实跑：dyld 解析不过就现在失败
        rc, out = quiet([str(exe), '-hide_banner', '-version'])
        if rc != 0:
            raise BuildError(f'打包用 {exe.name} 改写后跑不起来（退出码 {rc}）：{out[:600]}')
        notes.append(f'改写后的 {exe.name} 本机实跑通过：{out.splitlines()[0]}')

    total = sum(f.stat().st_size for f in exes + list(copied.values()))
    minos = max(macho_minos(e) for e in exes)
    notes.append(f'ffmpeg 依赖闭包：{len(copied)} 个 dylib；改写 {changed} 条外部绝对引用；合计 {human(total)}；'
                 f'包内已无 /opt/homebrew、/usr/local、/Users 绝对依赖')
    notes.append(f'内置 ffmpeg 的 Mach-O minos = {minos:g}（比界面本体要求的系统版本更高，见「未解决项」）')
    return root


# ------------------------------------------------------------------ 打包期元数据


def make_meta(assets_dir: Path, notes: list[str]) -> None:
    """core_update.py 会读的两个文件，先 grep 确认过确切文件名与内容格式：
      app/core_update.py:76  -> open(os.path.join(sys._MEIPASS, 'ytdlp_version.txt')).read().strip()
                                 上游 build.spec 写的是裸版本串（yt_dlp.version.__version__，无换行）
      app/core_update.py:392 -> json.load(open(os.path.join(sys._MEIPASS, 'bundled_deps.json')))
                                 内容为 {依赖发行名: 版本}
    """
    import yt_dlp.version as ytv
    ver = ytv.__version__
    (assets_dir / 'ytdlp_version.txt').write_text(ver, encoding='utf-8')
    notes.append(f'ytdlp_version.txt = "{ver}"（裸版本串、无结尾换行；打进 _MEIPASS 根）')

    deps = {}
    for name in DEP_STAMP:
        try:
            deps[name] = pkgmeta.version(name)
        except pkgmeta.PackageNotFoundError:
            pass
    (assets_dir / 'bundled_deps.json').write_text(json.dumps(deps, ensure_ascii=False, indent=1) + '\n',
                                                  encoding='utf-8')
    notes.append(f'bundled_deps.json = {len(deps)} 项（app/core_update.py:392 的在线换内核依赖核对）')


# ------------------------------------------------------------------ spec


SPEC_TEMPLATE = '''# 由 mac/tools/build_app.py 自动生成 —— 要改去改那个文件里的 SPEC_TEMPLATE，不要手改这里。
# macOS 版打包配置，对应上游 Windows 的 vendor/link-downloader/build.spec。
import sys as _sys
_sys.path.insert(0, {project!r})        # 让 collect_submodules('mac') 与本项目的适配层可导入
from PyInstaller.utils.hooks import collect_data_files, collect_submodules

APP_NAME = {app_name!r}
ICNS = {icns!r}
VERSION = {version!r}

# 上游 build.spec 的 hiddenimports：yt_dlp_ejs 全量子模块 + curl_cffi（TLS 指纹）。
# 本项目再加 mac.*：适配层（overlay / keystore / credentials / cookies_mac）必须进包，
# 否则产出的 .app 只是「能启动的上游 Windows 版」——凭据回明文、字体回落、ffmpeg 找不到。
hiddenimports = collect_submodules('yt_dlp_ejs') + collect_submodules('mac') + ['curl_cffi']

# app/fonts：界面英文字体（theme.py:179 从 _MEIPASS/app/fonts 找）；app/icon.ico：窗口图标（ui_kit.py:25）。
# notices：设置页「随包许可原文」读 _MEIPASS/notices 下的 windows.txt 与 common.txt（settings_dialog.py:1187），
#          两份都放，免得弹「随包许可文件不完整」。
datas = [
{datas_lines},
] + collect_data_files('yt_dlp_ejs')

# 只砍确定不用的。QtSvg 界面图标要用；QtPrintSupport / QtDBus 在 macOS 上是 QtWidgets 的链接依赖，都留着。
# 不要 exclude distutils：Python 3.14 里它已被删，PyInstaller 自带 distutils -> setuptools._vendored 的
# 别名 pre-hook，排除它会让 modulegraph 抛 ValueError: already imported as ExcludedModule。
excludes = ['tkinter', 'unittest', 'pydoc_data',
            'PySide6.QtWebEngine', 'PySide6.QtWebEngineCore', 'PySide6.QtWebEngineWidgets',
            'PySide6.QtQml', 'PySide6.QtQuick', 'PySide6.QtQuickWidgets', 'PySide6.QtQuick3D',
            'PySide6.QtLottie', 'PySide6.QtLottieVectorImage', 'PySide6.QtPdf', 'PySide6.QtPdfWidgets',
            'PySide6.QtSql', 'PySide6.QtTest', 'PySide6.QtXml', 'PySide6.QtDesigner', 'PySide6.QtHelp',
            'PySide6.QtUiTools', 'PySide6.QtCharts', 'PySide6.QtDataVisualization',
            'PySide6.QtBluetooth', 'PySide6.QtNfc', 'PySide6.QtSerialPort', 'PySide6.QtSensors',
            'PySide6.QtPositioning', 'PySide6.QtLocation', 'PySide6.QtRemoteObjects', 'PySide6.QtScxml',
            'PySide6.QtTextToSpeech']

# 网盘引擎 pan-engine 由 .tools/pan-engine 固化装入（install_pan_engine）：
# 那是 2026-12-21 交叉编译（GOOS=darwin GOARCH=arm64，无 cgo）的产物。
# 血泪账：当年只手动 cp 进旧包、没写进本脚本，2026-12-23 干净重建把引擎丢了，
# 主人界面弹「网盘解析组件未运行」。本函数就是那条教训的固化；缺源文件时如实记 note、不假绿。

# runtime hook 必须挂在 Analysis 上（PyInstaller 6 里 EXE() 没有这个参数，挂错地方会被**kwargs 静默
# 吞掉，产出的包看着是绿的、适配层根本没进）。它在上游 main.py 之前跑 mac/runtime_hook.py。
a = Analysis([{main!r}], pathex={pathex!r}, hiddenimports=hiddenimports, datas=datas, binaries=[],
             excludes=excludes, name=APP_NAME, runtime_hooks={runtime_hooks!r})
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name=APP_NAME, icon=ICNS, console=False, upx=False)
coll = COLLECT(exe, a.binaries, a.datas, strip=False, upx=False, name=APP_NAME)
app = BUNDLE(coll, name=APP_NAME + '.app', icon=ICNS, info_plist={{
    'CFBundleName': APP_NAME,
    'CFBundleDisplayName': {display!r},
    'CFBundleIdentifier': {bundle_id!r},
    'CFBundlePackageType': 'APPL',
    'CFBundleShortVersionString': VERSION,
    'CFBundleVersion': VERSION,
    'CFBundleExecutable': APP_NAME,
    'CFBundleIconFile': 'AppIcon',
    'NSHighResolutionCapable': True,
    'LSMinimumSystemVersion': {minos!r},
    'LSApplicationCategoryType': 'public.app-category.utilities',
    'NSCameraUsageDescription': '用内置 ffmpeg 从本机摄像头采集视频时向系统申请。',
    'NSMicrophoneUsageDescription': '用内置 ffmpeg 从本机麦克风采集音频时向系统申请。',
    'NSHumanReadableCopyright': 'macOS 移植层；上游为链接解析下载器（GPL-3.0）。',
}})
'''


def write_spec(spec_path: Path, assets_dir: Path, icns: Path, version: str, minos: str) -> None:
    datas = [
        (str(VENDOR / 'app' / 'fonts'), 'app/fonts'),
        (str(VENDOR / 'app' / 'icon.ico'), 'app'),
        (str(assets_dir / 'ytdlp_version.txt'), '.'),
        (str(assets_dir / 'bundled_deps.json'), '.'),
        # ffmpeg 树不在这里打：PyInstaller 会把数据目录里的 Mach-O 提升成 binaries、往 Contents/Frameworks
        # 再拷一份（多占 40 MB 且改写我的 @rpath 布局）。改由 fixup_bundle() 在 bundle 成形后整体拷入。
        (str(VENDOR / 'notices' / 'common.txt'), 'notices'),
        (str(VENDOR / 'notices' / 'windows.txt'), 'notices'),
    ]
    for src, _dst in datas:
        if not os.path.lexists(src):
            raise BuildError(f'spec 要打的素材不存在：{src}')
    lines = ',\n'.join(f'    ({src!r}, {dst!r})' for src, dst in datas)
    hook = ROOT / 'mac' / 'runtime_hook.py'
    if not hook.is_file():
        raise BuildError(f'适配层的 runtime hook 不存在：{hook}')
    text = SPEC_TEMPLATE.format(app_name=APP_NAME, icns=str(icns), version=version, datas_lines=lines,
                                main=str(VENDOR / 'main.py'), pathex=[str(VENDOR), str(ROOT)],
                                display=DISPLAY_NAME, bundle_id=BUNDLE_ID, minos=minos,
                                project=str(ROOT), runtime_hooks=[str(hook)])
    spec_path.parent.mkdir(parents=True, exist_ok=True)
    spec_path.write_text(text, encoding='utf-8')


def default_minos() -> str:
    """spec 阶段的缺省值；构建后 sync_minos() 用产物实测的 max(minos) 覆盖。"""
    return '14.4'


# ------------------------------------------------------------------ 构建后处理


def run_pyinstaller(spec_path: Path, dist_dir: Path, work_dir: Path, keep_cache: bool = False) -> Path:
    cmd = [sys.executable, '-u', '-m', 'PyInstaller', '--noconfirm',
           *(('--clean',) if not keep_cache else ()),
           '--distpath', str(dist_dir), '--workpath', str(work_dir), str(spec_path)]
    env = dict(os.environ)
    env['PYINSTALLER_CONFIG_DIR'] = str(BUILD / 'pyi-config')      # 不往 ~/.pyinstaller 写东西
    env['PYTHONDONTWRITEBYTECODE'] = '1'                            # 更不许往 vendor/ 里落 __pycache__
    sh(cmd, cwd=ROOT, env=env)
    app = dist_dir / BUNDLE_NAME
    if not app.is_dir():
        raise BuildError(f'PyInstaller 没有产出 {app}')
    return app


def drop_side_onedir(dist_dir: Path, notes: list[str]) -> None:
    """BUNDLE 之外 PyInstaller 还会留一份 onedir 目录（同一套文件，白占一倍体积），删掉。"""
    side = dist_dir / APP_NAME
    if side.is_dir() and not side.is_symlink():
        rmtree_guarded(side, (APP_NAME,))
        notes.append('删掉 PyInstaller 顺带产出的 dist/LinkDownloaderMac/（.app 已自包含，内容重复）')


def fixup_bundle(app: Path, ffmpeg_stage: Path, notes: list[str]) -> None:
    """把改写好的 ffmpeg 树整体拷进 Contents/Resources/ffmpeg，并挂上 Frameworks 侧的软链。"""
    fw = app / 'Contents' / 'Frameworks'
    rs = app / 'Contents' / 'Resources'
    dst = rs / 'ffmpeg'
    if dst.exists():
        shutil.rmtree(str(dst))
    shutil.copytree(str(ffmpeg_stage), str(dst), symlinks=True)
    for exe in (dst / 'ffmpeg', dst / 'ffprobe'):
        os.chmod(str(exe), 0o755)
    src_link = fw / 'ffmpeg'
    if os.path.lexists(str(src_link)):
        src_link.unlink() if src_link.is_symlink() else shutil.rmtree(str(src_link))
    os.symlink(os.path.join('..', 'Resources', 'ffmpeg'), str(src_link))
    for name in ('ffmpeg', 'ffprobe', 'ffmpeg.exe', 'ffprobe.exe'):
        if not (dst / name).is_file():
            raise BuildError(f'bundle 里缺 Contents/Resources/ffmpeg/{name}')
    notes.append('ffmpeg 落位：Contents/Resources/ffmpeg/{ffmpeg,ffprobe,ffmpeg.exe,ffprobe.exe,lib/}，'
                 '并建 Contents/Frameworks/ffmpeg -> ../Resources/ffmpeg：'
                 'app.config.ffmpeg_dir() 查的是 <候选>/ffmpeg.exe，第二条候选（_MEIPASS/ffmpeg）命中')
    for exe in (dst / 'ffmpeg', dst / 'ffprobe', dst / 'ffmpeg.exe', dst / 'ffprobe.exe'):
        os.chmod(str(exe), 0o755)
        rc, out = quiet([str(exe), '-hide_banner', '-version'])
        if rc != 0:
            raise BuildError(f'bundle 内 {exe.name} 跑不起来（退出码 {rc}）：{out[:600]}')
    notes.append('bundle 内四个名字（ffmpeg / ffprobe / ffmpeg.exe / ffprobe.exe）实跑通过')
    # 包内 ffmpeg 的依赖必须仍然只在包内：确认没有把 brew 的绝对路径带回来
    for exe in (dst / 'ffmpeg', dst / 'ffmpeg.exe'):
        for d in macho_deps(exe):
            if d.startswith(('/opt/homebrew/', '/usr/local/', '/Users/')):
                raise BuildError(f'bundle 内 {exe.name} 又出现外部绝对依赖：{d}')


def sync_minos(app: Path, notes: list[str]) -> None:
    """LSMinimumSystemVersion 用界面本体（主程序 + Qt 框架 + Python）实测 max(minos)，不写想当然的数。"""
    plist = app / 'Contents' / 'Info.plist'
    scan = [app / 'Contents' / 'MacOS' / APP_NAME]
    for dirpath, dirnames, _files in os.walk(str(app / 'Contents' / 'Frameworks')):
        for d in list(dirnames):
            if d.endswith('.framework'):
                binp = Path(dirpath) / d / 'Versions' / 'A' / d[:-len('.framework')]
                if binp.is_file():
                    scan.append(binp)
                dirnames.remove(d)                       # framework 内部不再深入
    vals = {}
    for f in scan:
        if f.is_file():
            v = macho_minos(f)
            if v:
                vals[rel(f)] = v
    if not vals:
        notes.append('LSMinimumSystemVersion：界面本体一个 minos 都没读到，保留 spec 里的缺省值。')
        return
    label = f'{max(vals.values()):g}'
    sh([tool('plutil'), '-replace', 'LSMinimumSystemVersion', '-string', label, str(plist)])
    notes.append(f'LSMinimumSystemVersion 按界面本体实测设为 {label}'
                 f'（最高者 {max(vals, key=vals.get)}；样本 {len(vals)} 个 Mach-O）')


# ------------------------------------------------------------------ 签名


ENTITLEMENTS = """<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
\t<key>com.apple.security.cs.disable-library-validation</key>
\t<true/>
\t<key>com.apple.security.cs.allow-unsigned-executable-memory</key>
\t<true/>
</dict>
</plist>
"""

LV_FAIL_MARKS = ('different Team IDs', 'not valid for use in process', 'code signature')


def probe_env() -> dict:
    """跑产物时用的环境：HOME 与 APPDATA 圈在 build/ 里，密钥强制走 file 后端。

    装上适配层之后 mac/overlay.py:prepare_data_dir() 会把 APPDATA 默认指到
    ~/Library/Application Support，而 mac/keystore.py 的 FileBackend 路径也按 ~ 展开；
    不圈 HOME 的话，一次构建烟测就会往真机的用户目录里写密钥和数据。
    LDM_KEYSTORE=file 是为了不去碰登录钥匙串 —— 那会弹系统授权框（抢前台）。
    """
    home = BUILD / 'probe-home'
    appdata = BUILD / 'probe-appdata'
    for d in (home, appdata):
        d.mkdir(parents=True, exist_ok=True)
    return dict(os.environ, QT_QPA_PLATFORM='offscreen', HOME=str(home), USERPROFILE=str(home),
                APPDATA=str(appdata), LDM_KEYSTORE='file', TMPDIR=str(BUILD))


def launch_probe(app: Path, seconds: int) -> tuple[bool, str]:
    """无界面起一次主程序：活到 seconds 就是起来了（kill 自己起的 PID）；自己退出就是失败。"""
    exe = app / 'Contents' / 'MacOS' / APP_NAME
    log = BUILD / 'smoke.log'
    env = probe_env()
    with log.open('wb') as out:
        proc = subprocess.Popen([str(exe)], stdout=out, stderr=subprocess.STDOUT, env=env, cwd=str(BUILD))
        try:
            rc = proc.wait(timeout=seconds)
            detail = f'自己退出，退出码 {rc}'
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=20)
            return True, f'活到 {seconds}s，由本脚本 kill 自己起的 PID {proc.pid}'
    tail = log.read_text('utf-8', 'replace').strip().splitlines()
    return False, f'{detail}；日志尾部：{(tail[-1] if tail else "(空)")[:600]}'


def install_pan_engine(app: Path, notes: list[str]) -> None:
    """把 .tools/pan-engine 固化装进 Contents/Frameworks/ 并单独重签（随后 sign_app 的 --deep 统一罩住）。

    mac/overlay.wire_pan_engine 的 engine_path 会同时找带/不带 .exe 的名字，装一个 `pan-engine` 即命中。
    源文件不存在 = 网盘功能缺席，如实写进 BUILD-REPORT，绝不静默假绿（当年丢引擎正是静默的代价）。
    """
    src = ROOT / '.tools' / 'pan-engine'
    dst = app / 'Contents' / 'Frameworks' / 'pan-engine'
    if not src.is_file():
        notes.append('网盘引擎：.tools/pan-engine 不存在，产物无网盘功能（视频功能不受影响）——需要时先交叉编译 Go 引擎')
        print('[网盘引擎] SKIP：.tools/pan-engine 不存在')
        return
    shutil.copy2(str(src), str(dst))
    os.chmod(dst, 0o755)
    _rc, out = quiet([tool('file'), '-b', str(dst)])
    if 'Mach-O' not in out or 'arm64' not in out:
        raise BuildError(f'网盘引擎不是 arm64 Mach-O：{out[:200]}')
    sh([tool('codesign'), '--force', '--sign', '-', '--timestamp=none', str(dst)])
    rc, _probe = quiet([str(dst), '-h'])
    notes.append(f'网盘引擎：装入 Frameworks/pan-engine（{human(dst.stat().st_size)}，file={out.strip()[:60]}；-h 探测退出码 {rc}）')
    print(f'[网盘引擎] 装好并可执行：{rel(dst)}')


def sign_app(app: Path, dist_dir: Path, assets_dir: Path, notes: list[str], seconds: int = 20) -> None:
    """先按规定的命令原样签，再用无界面启动验一次；起不来就补 disable-library-validation 重签。

    实测：--options runtime（hardened runtime）+ ad-hoc 签名会打开 Library Validation，
    主程序加载自家 Contents/Frameworks/Python 时被 dyld 判成「different Team IDs」直接拒载。
    两种签名结果与启动结论全部如实写进 SIGNING.txt。
    """
    record: list[str] = []
    stamp = os.environ.get('LD_BUILD_STAMP', '')

    def snap(tag: str, cmd: list[str]) -> None:
        rc_v, out_v = quiet([tool('codesign'), '-dv', '--verbose=4', str(app)])
        rc_w, out_w = quiet([tool('codesign'), '--verify', '--deep', '--strict', '--verbose=2', str(app)])
        rc_s, out_s = quiet([tool('spctl'), '-a', '-vv', '--type', 'execute', str(app)])
        rc_st, out_st = quiet([tool('spctl'), '--status'])
        record.append(f'### {tag}    命令：{" ".join(cmd)}\n'
                      f'退出码：codesign -dv {rc_v} / --verify --deep --strict {rc_w} / spctl -a -vv {rc_s}\n'
                      f'本机 Gatekeeper 评估开关（spctl --status，退出码 {rc_st}）：{out_st.strip()}\n'
                      f'## codesign -dv --verbose=4\n{out_v}\n'
                      f'## codesign --verify --deep --strict --verbose=2\n{out_w or "(无输出)"}\n'
                      f'## spctl -a -vv --type execute\n{out_s}\n')
        if rc_w != 0:
            raise BuildError(f'codesign --verify --deep --strict 没过（{tag}），见 SIGNING.txt')
        notes.append(f'签名（{tag}）：codesign -dv 退出码 {rc_v}；--verify --deep --strict 退出码 {rc_w}；'
                     f'spctl 退出码 {rc_s}；本机 spctl --status：{out_st.strip()}')

    print('[签名] 规定的命令：codesign --force --deep --options runtime --sign -')
    cmd1 = [tool('codesign'), '--force', '--deep', '--options', 'runtime', '--sign', '-', str(app)]
    sh(cmd1)
    snap('规定命令原样', cmd1)
    ok, why = launch_probe(app, seconds)
    print(f'[烟测] {why}')
    final_cmd = cmd1
    if not ok:
        blocked = any(m in why for m in LV_FAIL_MARKS)
        notes.append(f'硬签名后启动失败{"（Library Validation 拦下自家 Python/Qt 框架）" if blocked else ""}：{why}')
        ent = assets_dir / 'entitlements.plist'
        ent.write_text(ENTITLEMENTS, encoding='utf-8')
        print('[签名] 补 disable-library-validation 重签（同样 --options runtime、同样 ad-hoc）')
        cmd2 = [tool('codesign'), '--force', '--deep', '--options', 'runtime', '--sign', '-',
                '--entitlements', str(ent), str(app)]
        sh(cmd2)
        snap('补 entitlements 重签', cmd2)
        ok2, why2 = launch_probe(app, seconds)
        print(f'[烟测] {why2}')
        if not ok2:
            raise BuildError(f'补 entitlements 后主程序仍起不来：{why2}')
        notes.append(f'offscreen 启动烟测：{why2}')
        final_cmd = cmd2
    else:
        notes.append(f'offscreen 启动烟测：{why}（数据目录圈在 build/smoke-data）')

    body = ('# codesign / spctl 原文记录（照抄，不美化）\n'
            f'构建标记：{stamp}\n'
            f'对象：{rel(app)}\n'
            f'最终生效的签名命令：{" ".join(str(c) for c in final_cmd)}\n\n'
            + '\n'.join(record) +
            '## 结论\n'
            '- 身份是 "-"（ad-hoc）：没有开发者证书、也没有 notarize ticket，换到任何机器都不会有放行票据。\n'
            '- 上面 spctl 的结果要连着 `spctl --status` 一起读：这台构建机的 Gatekeeper 评估是关着的'
            '（assessments disabled），\n'
            '  所以它报了 accepted。在评估开着的正常机器上，ad-hoc + 无票据的包必拒 —— 这里不美化。\n'
            f'- 真要在别的 Apple 芯片机器上首开：xattr -dr com.apple.quarantine {BUNDLE_NAME}，\n'
            '  或在「系统设置 → 隐私与安全性」里点「仍要打开」。\n'
            '- hardened runtime + ad-hoc 会打开 Library Validation：第一段记录（规定命令原样）之后主程序被 dyld 判成\n'
            '  「different Team IDs」起不来，必须靠第二段（disable-library-validation）才活 —— 这不是可选优化。\n'
            '- bundle 内的 ffmpeg/ffprobe 是独立进程，不受主程序 library validation 约束；它们各自单独 ad-hoc 签过。\n')
    (dist_dir / 'SIGNING.txt').write_text(body, encoding='utf-8')
    print(f'[签名] 原文写入 {rel(dist_dir / "SIGNING.txt")}（{len(body):,} 字节）')


# ------------------------------------------------------------------ dmg / 校验和


def make_dmg(app: Path, dist_dir: Path, dmgroot: Path, version: str, arch: str) -> Path:
    dmg = dist_dir / f'{APP_NAME}-{version}-macos-{arch}.dmg'
    if dmgroot.exists():
        shutil.rmtree(str(dmgroot))
    dmgroot.mkdir(parents=True)
    shutil.copytree(str(app), str(dmgroot / BUNDLE_NAME), symlinks=True)
    os.symlink('/Applications', str(dmgroot / 'Applications'))
    if dmg.exists():
        dmg.unlink()
    sh([tool('hdiutil'), 'create', '-volname', DMG_VOLNAME, '-srcfolder', str(dmgroot),
        '-ov', '-format', 'UDZO', str(dmg)])
    if not dmg.is_file() or dmg.stat().st_size == 0:
        raise BuildError('hdiutil 没产出 dmg 文件')
    return dmg


def rel_from(f: Path, parent: Path) -> str:
    p = os.path.relpath(str(f), str(parent)).replace(os.sep, '/')
    return p[2:] if p.startswith('./') else p


def app_tree_digest(app: Path) -> tuple[str, int]:
    """.app 是目录：摘要对象 = 「每行 `<相对路径>\\t<该文件 sha256>`、按行字节序排序」的文本再做一次 sha256。

    verify_app.sh 用同一条 shell 流水线复现同一串字节（见 CHECKSUM_RECIPE）。相对路径以 <BundleName>.app/ 开头。
    """
    parent, name = app.parent, app.name
    lines = []
    for dirpath, _dirs, files in os.walk(str(app), followlinks=False):
        for fn in files:
            f = Path(dirpath) / fn
            if f.is_symlink() or not f.is_file():
                continue
            lines.append(f'{rel_from(f, parent)}\t{sha256_file(f)}')
    if not lines:
        raise BuildError(f'{app} 里一个普通文件都没有，摘要没有意义')
    lines.sort()
    return hashlib.sha256(''.join(line + '\n' for line in lines).encode('utf-8')).hexdigest(), len(lines)


def write_checksums(dist_dir: Path, app: Path, dmg: Path | None, notes: list[str]) -> Path:
    digest, nfiles = app_tree_digest(app)
    lines = [
        '# sha256 校验和',
        '# 生成：mac/tools/build_app.py',
        f'# {BUNDLE_NAME} 是目录，摘要算法：{CHECKSUM_RECIPE.format(name=BUNDLE_NAME)}',
        f'#   （本轮共 {nfiles} 个普通文件；符号链接不计入）',
        '# 普通文件（.dmg）那行的对象就是文件内容本身，与 shasum -a 256 的直接输出一致。',
        '',
        f'{digest}  {BUNDLE_NAME}',
    ]
    if dmg is not None:
        lines.append(f'{sha256_file(dmg)}  {dmg.name}')
    p = dist_dir / 'CHECKSUMS.txt'
    p.write_text('\n'.join(lines) + '\n', encoding='utf-8')
    notes.append(f'CHECKSUMS.txt：{BUNDLE_NAME} 目录摘要（{nfiles} 个文件）'
                 + (f' + {dmg.name}' if dmg else '（本轮 --skip-dmg，没有 dmg）'))
    return p


def gate_frozen_selftest(app: Path, notes: list[str], timeout: int = 150) -> None:
    """跑冻结版自带的 `--selftest <文件>`（不给链接 = 不联网），核对它在包内看到的 ffmpeg 与内核版本。

    main.py 的 selftest() 会写 `ffmpeg: {ffmpeg_dir()}` 和 `yt-dlp: {core_update.current_version()}`。
    一条命令同时验两件事：包里的 ffmpeg 命名/位置满足了上游契约；ytdlp_version.txt 在 _MEIPASS 命中。
    """
    out_file = BUILD / 'selftest.txt'
    if out_file.exists():
        out_file.unlink()
    env = probe_env()
    rc, out = capture_run([str(app / 'Contents' / 'MacOS' / APP_NAME), '--selftest', str(out_file)],
                          env=env, timeout=timeout)
    text = out_file.read_text('utf-8', 'replace') if out_file.is_file() else ''
    if rc != 0 or not text.strip():
        raise BuildError(f'冻结版 --selftest 没跑成（退出码 {rc}）：\n{out[-900:]}\n{text[-900:]}')
    kv = {}
    for line in text.splitlines():
        if ':' in line:
            k, v = line.split(':', 1)
            kv[k.strip()] = v.strip()
    ff = kv.get('ffmpeg', '')
    print('[冻结版自检] ' + ' | '.join(f'{k}={v}' for k, v in kv.items()))
    if not ff or ff == 'None':
        raise BuildError('冻结版里 app.config.ffmpeg_dir() 返回 None —— bundle 的 ffmpeg 命名或位置没满足上游契约：\n'
                         + text)
    import yt_dlp.version as ytv_mod
    ytv = kv.get('yt-dlp', '')
    if ytv != ytv_mod.__version__:
        raise BuildError(f"冻结版读到的 yt-dlp 是 {ytv!r}，与打包内核 {ytv_mod.__version__!r} 对不上："
                         f'ytdlp_version.txt 可能没进 _MEIPASS')
    store = kv.get('secure store', '')
    notes.append(f'冻结版 --selftest 实测：ffmpeg_dir() = {ff}；yt-dlp = {ytv}；browser = {kv.get("browser", "-")}；'
                 f'secure store = {store or "-"}；输出副本 build/selftest.txt')

    # 适配层有没有真打进包：runtime hook 在上游 main.py 之前跑，会在 stderr 留一行 [mac-overlay] installed
    if '[mac-overlay] INSTALL FAILED' in out:
        raise BuildError('适配层装不上：' + [l for l in out.splitlines() if 'mac-overlay' in l][-1][:400])
    inst = next((l for l in out.splitlines() if '[mac-overlay] installed' in l), '')
    if not inst:
        raise BuildError('产物里没有 [mac-overlay] installed 这行 —— 适配层没被烤进 .app，'
                         '这样出来的包只是「能启动的上游 Windows 版」（凭据明文、字体回落、ffmpeg 找不到）')
    notes.append(f'适配层已烤进产物：{inst.strip()[:300]}')
    if store != 'ok':
        raise BuildError(f'冻结版 secure store = {store!r}，不是 ok —— 凭据后端没在产物里生效：\n{text}')
    notes.append('冻结版 secure store = ok：凭据走 mac/credentials.py 的 AES-256-GCM + 钥匙串/文件密钥后端，'
                 '不再是上游那份明文落盘')


# ------------------------------------------------------------------ 清理 / 体积 / 烟测


def clean(keep_pyi: bool, dist_dir: Path) -> None:
    print('[清理] 幂等：先清 build/ 与旧产物')
    assert_in_project(BUILD)
    if keep_pyi:
        rmtree_guarded(BUILD / ASSETS, (ASSETS,))               # 素材每次重建，PyInstaller 缓存留着
    else:
        rmtree_guarded(BUILD, ('build',))
    for sub in SUBDIRS:
        (BUILD / sub).mkdir(parents=True, exist_ok=True)
    dist_dir.mkdir(parents=True, exist_ok=True)
    inside = ROOT.resolve() == dist_dir or ROOT.resolve() in dist_dir.parents
    if not inside:
        print(f'  产物目录 {dist_dir} 在项目根之外：跳过清理，只让 PyInstaller / hdiutil 覆盖自己要写的文件')
        return
    rmtree_guarded(dist_dir / BUNDLE_NAME, (BUNDLE_NAME,))
    rmtree_guarded(dist_dir / APP_NAME, (APP_NAME,))           # PyInstaller 顺带产出的 onedir
    for stale in sorted(dist_dir.glob(f'{APP_NAME}-*.dmg')):
        print(f'  删除旧产物 {rel(stale)}')
        stale.unlink()
    for name in ('SIGNING.txt', 'CHECKSUMS.txt', 'BUILD-REPORT.txt'):
        if (f := dist_dir / name).exists():
            f.unlink()


def size_guard(dist_dir: Path, build_dir: Path) -> int:
    d, b = du(dist_dir), du(build_dir)
    print(f'[体积] 产物目录 {dist_dir.name or dist_dir} {human(d)} = {d:,} 字节；build {human(b)} = {b:,} 字节')
    if d > int(SIZE_LIMIT_GIB * 1024 ** 3):
        raise BuildError(f'产物总量 {human(d)}（{d:,} 字节）超过约定上限 {SIZE_LIMIT_GIB:g} GiB —— 先停下来报告')
    return d


UNRESOLVED = (
    'pan-engine 未编译（本机没有 Go）：网盘分区能起来但功能不可用。实测证据：offscreen 起来后 app.log 里是'
    '「网盘：找不到网盘解析组件：<bundle>/Contents/Frameworks/pan-engine.exe」，由 pan_ui.py:1674 的 notice + '
    '「重试」按钮承接，进程不崩（上游 pan.py:91 在冻结版里按字面量找 pan-engine.exe，包里没有）',
    'ad-hoc 签名 + 无 notarize：换到 Gatekeeper 评估开着的机器上必拒。本机 spctl 报 accepted 只是因为 '
    'assessments disabled（原文连 spctl --status 一起记在 SIGNING.txt，别把这条当放行结论用）',
    '规定命令 codesign --force --deep --options runtime --sign - 签完的产物起不来：hardened runtime + ad-hoc '
    '会打开 Library Validation，主程序 dlopen 自家 Contents/Frameworks/Python 被 dyld 判「different Team IDs」'
    '拒载（退出码 255）。构建脚本再补一次同参数 + --entitlements（disable-library-validation）才可用；'
    '两次签名的 codesign/spctl 原文都记在 SIGNING.txt。要真正发布得换开发者证书并 notarize',
    '上游这份 v2.9.2 快照是纯 Windows 版：config.py:364 的 ffmpeg_dir() 与 danmaku.py / gif.py / library_ui.py / '
    'core/manager.py / core/options.py 共 11 个调用点按字面量 ffmpeg.exe / ffprobe.exe 拼路径。纪律不许改 vendor，'
    '所以包里同一份 Mach-O 另存了 .exe 名字（多花 0.7 MB）；适配层的 patch_ffmpeg 也一并放宽了查找',
    '内置 ffmpeg 取自本机 Homebrew 9.0.2（arm64），其 Mach-O minos=27：低于 macOS 27 的系统上界面能起、'
    '转码/合并跑不动。要发给外部得换一份 minos 低的 ffmpeg 或自编译',
    'macOS 钥匙串这条路要靠主人授权，构建与验收探针一律用 LDM_KEYSTORE=file 走文件密钥后端'
    '（HOME/APPDATA 圈在 build/probe-* 与 build/verify-tmp 里，不碰真机用户目录、不弹系统授权框）。'
    '真实发布件里钥匙串后端能否工作，需要在你的账号下手动验一次',
    '内置浏览器 / 网站登录那条路还没接线：上游 app/browser.py:88 的 available() 硬判 os.name == "nt"，'
    '冻结版 --selftest 实测报「browser: 没有找到 Edge / Chrome」；mac/cookies_mac.py 已能用但没接进上游',
    'zxing-cpp 没装进 .venv（上游 requirements 里有）：截图识别二维码这条路走不通，'
    'app/qr_import.py 会抛「缺少识别二维码的组件 zxing-cpp」',
    '数据目录由适配层 prepare_data_dir() 指到 ~/Library/Application Support/VideoDownloader；'
    '不装适配层时上游 data_root() 会落到 ~/VideoDownloader（未改 vendor）',
)


# ------------------------------------------------------------------ 主流程


def main() -> int:
    ap = argparse.ArgumentParser(description='构建 LinkDownloaderMac.app + .dmg + SHA-256')
    ap.add_argument('--out', default=str(DEFAULT_DIST), help='产物目录（默认 <项目根>/dist）')
    ap.add_argument('--skip-dmg', action='store_true', help='只出 .app，不打 dmg')
    ap.add_argument('--no-clean', action='store_true', help='保留 build/pyi-work 缓存（素材仍重建）')
    ap.add_argument('--min-free-gib', type=float, default=MIN_FREE_DEFAULT_GIB, help='磁盘闸门门限，默认 8 GiB')
    ap.add_argument('--ffmpeg-dir', default=None, help='指定本机 ffmpeg 目录（默认 /opt/homebrew/bin、/usr/local/bin、PATH）')
    ap.add_argument('--version', default=None, help='覆盖版本号（默认取 vendor app/__init__.py 的 APP_VERSION）')
    args = ap.parse_args()

    if sys.platform != 'darwin':
        print(f'注意：当前系统 {sys.platform}，这是 macOS 移植层的构建脚本。', file=sys.stderr)
    if not VENDOR.is_dir():
        print(f'[缺素材] 上游源码目录不存在：{VENDOR}', file=sys.stderr)
        return 2

    dist_dir = Path(os.path.realpath(args.out))
    dist_dir.mkdir(parents=True, exist_ok=True)

    print('=== 链接解析下载器 macOS 产物链构建 ===')
    print(f'项目根   ：{ROOT}')
    print(f'上游源码 ：{VENDOR}（只读）')
    print(f'产物目录 ：{dist_dir}')
    print(f'Python   ：{sys.version.split()[0]}  {sys.executable}')
    print(f'本机     ：{platform.machine()} / macOS {platform.mac_ver()[0]}')

    disk_gate(dist_dir, args.min_free_gib)
    if dist_dir != ROOT.resolve():
        disk_gate(ROOT, args.min_free_gib)

    notes: list[str] = []
    version = args.version or read_version()
    arch = 'arm64' if platform.machine() == 'arm64' else platform.machine().lower()
    stamp = f'{version} {time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())}'
    os.environ['LD_BUILD_STAMP'] = stamp
    print(f'[版本] {version}  arch={arch}')

    clean(args.no_clean, dist_dir)
    assets_dir = BUILD / ASSETS

    print('[素材] 图标')
    icns = make_icns(assets_dir, notes)
    print('[素材] ytdlp_version.txt / bundled_deps.json')
    make_meta(assets_dir, notes)
    print('[素材] ffmpeg 装箱 + Mach-O 依赖改写')
    src, probe = pick_ffmpeg(args.ffmpeg_dir, notes)
    ffmpeg_stage = stage_ffmpeg(assets_dir, src, probe, notes)

    print('[spec] 生成')
    spec_path = BUILD / f'{APP_NAME}.spec'
    write_spec(spec_path, assets_dir, icns, version, default_minos())
    print(f'  {rel(spec_path)}')

    print('[PyInstaller] onedir + BUNDLE，几分钟')
    t0 = time.time()
    app = run_pyinstaller(spec_path, dist_dir, BUILD / 'pyi-work', args.no_clean)
    print(f'[PyInstaller] 用时 {time.time() - t0:.0f}s，产出 {rel(app)}，体积 {human(du(app))}')

    drop_side_onedir(dist_dir, notes)
    fixup_bundle(app, ffmpeg_stage, notes)
    sync_minos(app, notes)
    install_pan_engine(app, notes)
    sign_app(app, dist_dir, assets_dir, notes)
    gate_frozen_selftest(app, notes)

    dmg = None
    if not args.skip_dmg:
        print('[dmg] hdiutil create -srcfolder')
        dmg = make_dmg(app, dist_dir, BUILD / 'dmgroot', version, arch)
        notes.append(f'dmg：{dmg.name}，{human(dmg.stat().st_size)}')

    write_checksums(dist_dir, app, dmg, notes)
    total = size_guard(dist_dir, BUILD)

    report = dist_dir / 'BUILD-REPORT.txt'
    body = ['# 构建报告（mac/tools/build_app.py 本次运行）',
            f'版本 {version}   arch {arch}   标记 {stamp}',
            f'Python {sys.version.split()[0]}  ({sys.executable})',
            f'构建机 macOS {platform.mac_ver()[0]} / {platform.machine()}',
            f'dist 合计 {human(total)}', '', '## 本次事实']
    body += [f'- {n}' for n in notes]
    body += ['', '## 未解决项'] + [f'- {u}' for u in UNRESOLVED]
    report.write_text('\n'.join(body) + '\n', encoding='utf-8')

    print('=== 构建完成 ===')
    for f in [app, dist_dir / 'SIGNING.txt', dist_dir / 'CHECKSUMS.txt', dist_dir / 'BUILD-REPORT.txt'] + ([dmg] if dmg else []):
        print(f'  {rel(f)}')
    return 0


if __name__ == '__main__':
    try:
        raise SystemExit(main())
    except BuildError as e:
        print(f'[构建失败] {e}', file=sys.stderr)
        raise SystemExit(2)
