"""跟版与注入点漂移检测。

本项目全部 macOS 支持靠「不改上游一个字节」成立（见 docs/AUDIT-existing-mac-port.md 第一节）。
这个前提有两个软肋，都必须机器看护：

1. 我们的补丁挂在上游某些函数 / 属性上。上游改了名字、改了分支顺序，补丁会**静默失效**——
   程序照旧启动，只是凭据又变回明文、字体又回落到宋体。这类"静默退化"最难查，所以这里给每个
   注入点立一个探针，启动前后都跑。
2. vendor 快照必须真的等于上游。任何一次手工改动都会让「零冲突」变成谎话。

用法：
    .venv/bin/python mac/tools/sync_upstream.py --check          # 只体检现有快照
    .venv/bin/python mac/tools/sync_upstream.py --to v2.9.3      # 同步到指定 tag
    .venv/bin/python mac/tools/sync_upstream.py                  # 同步到上游最新 release tag
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile

PROJECT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
VENDOR = os.path.join(PROJECT, 'vendor', 'link-downloader')
STAMP = os.path.join(PROJECT, 'vendor', 'UPSTREAM.txt')
NETP = os.environ.get('LDM_NETP') or shutil.which('netp') or ''   # 可选代理包装器，不写死本机个人路径
UPSTREAM = 'MoyerZhang-Claude/link-downloader'
# 2026-12-23 主人裁定：更新器与 mac 功能不走运行时拦截，直接改源码。完整性 = tag + 下面这个补丁面。
MAC_PATCHED = {'app/browser.py', 'app/runtime_update.py', 'app/config.py', 'app/gui.py',
               'app/sidebar.py', 'app/settings_dialog.py', 'app/update_mixin.py', 'app/help_guide.py'}
MAC_REMOVED = {'app/app_update.py', 'app/update_ui.py'}
# 2026-12-23 主人裁定：更新器与 mac 功能不走运行时拦截，直接改源码。完整性 = tag + 下面这个补丁面。
MAC_PATCHED = {'app/browser.py', 'app/runtime_update.py', 'app/config.py', 'app/gui.py',
               'app/sidebar.py', 'app/settings_dialog.py', 'app/update_mixin.py', 'app/help_guide.py'}
MAC_REMOVED = {'app/app_update.py', 'app/update_ui.py'}
# 2026-12-23 主人裁定：更新器与 mac 功能不走运行时拦截，直接改源码。完整性 = tag + 下面这个补丁面。
MAC_PATCHED = {'app/browser.py', 'app/runtime_update.py', 'app/config.py', 'app/gui.py',
               'app/sidebar.py', 'app/settings_dialog.py', 'app/update_mixin.py', 'app/help_guide.py'}
MAC_REMOVED = {'app/app_update.py', 'app/update_ui.py'}
# 2026-12-23 主人裁定：更新器与 mac 功能不走运行时拦截，直接改源码。完整性 = tag + 下面这个补丁面。
MAC_PATCHED = {'app/browser.py', 'app/runtime_update.py', 'app/config.py', 'app/gui.py',
               'app/sidebar.py', 'app/settings_dialog.py', 'app/update_mixin.py', 'app/help_guide.py'}
MAC_REMOVED = {'app/app_update.py', 'app/update_ui.py'}
# 2026-12-23 主人裁定：更新器与 mac 功能不走运行时拦截，直接改源码。完整性 = tag + 下面这个补丁面。
MAC_PATCHED = {'app/browser.py', 'app/runtime_update.py', 'app/config.py', 'app/gui.py',
               'app/sidebar.py', 'app/settings_dialog.py', 'app/update_mixin.py', 'app/help_guide.py'}
MAC_REMOVED = {'app/app_update.py', 'app/update_ui.py'}
SKIP_DIRS = {'.git', '__pycache__', '.venv', 'node_modules'}


def _run(cmd, timeout=90):
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)


def _net(url, dest, timeout=180):
    """先试直连，失败再披代理（本机纪律：DSH 默认直连，代理按命令声明）。"""
    for prefix in ([], [NETP] if os.path.exists(NETP) else []):
        done = _run(prefix + ['curl', '-fsSL', '--max-time', str(timeout), '-o', dest, url], timeout=timeout + 20)
        if done.returncode == 0 and os.path.getsize(dest) > 1024:
            return True, (done.stderr or '').strip()
        err = done.stderr.strip()
    return False, err if 'err' in dir() else 'curl 无输出'


def latest_tag() -> str:
    """列上游 tag。git ls-remote 在国内直连常挂，所以直连与代理各试一次。"""
    err = ''
    for prefix in ([], [NETP] if os.path.exists(NETP) else []):
        out = _run(prefix + ['git', 'ls-remote', '--tags', f'https://github.com/{UPSTREAM}'], timeout=90)
        if out.returncode == 0:
            tags = re.findall(r'refs/tags/(v[\d.]+)$', out.stdout, re.M)
            if tags:
                return max(tags, key=lambda t: [int(x) for x in t[1:].split('.') if x.isdigit()])
        err = (out.stderr or '').strip()[:160]
    raise RuntimeError(f'拿不到上游 tag 列表（直连与代理都失败）：{err}')


# ---------------------------------------------------------------- 注入点探针
def probes() -> list[tuple[str, bool, str]]:
    """每个探针返回 (名字, 是否仍在, 现状说明)。名字与 mac/overlay.py 的补丁一一对应。"""
    out = []

    def read(rel):
        p = os.path.join(VENDOR, rel)
        return open(p, encoding='utf-8', errors='ignore').read() if os.path.isfile(p) else ''

    src = read('app/config.py')
    m = re.search(r'def data_root\(.*?\n(?:.*\n)*?.*?return .*', src)
    out.append(('config.data_root 仍读 APPDATA', bool(m) and 'APPDATA' in m.group(0),
                '环境变量注入点' if (m and 'APPDATA' in m.group(0)) else '上游改了数据目录策略'))
    out.append(('config.ffmpeg_dir 存在', 'def ffmpeg_dir(' in src, '被我们整替'))

    th = read('app/theme.py')
    mm = (re.search(r"^SANS\s*=\s*['\"]([^'\"]+)", th, re.M)
          or re.search(r"^(?:DEFAULT_SANS|UI_SANS)\s*=\s*SANS\s*=\s*['\"]([^'\"]+)", th, re.M)
          or re.search(r"\bSANS\s*=\s*['\"]([^'\"]+)", th))
    out.append(('theme.SANS 是 Windows 字体名（需要替换）', bool(mm),
                mm.group(1) if mm else '上游已自带跨平台字体？若是，本补丁可退役'))

    ss = read('app/secure_store.py')
    out.append(('secure_store.set_backend 存在', 'def set_backend(' in ss, '我们进场的正门'))
    order_ok = bool(re.search(r'def protect\(.*?\n(?:.*\n)*?\s+if _backend', ss))
    out.append(('protect() 仍优先走 _backend', order_ok,
                '后端优先级' if order_ok else '上游改了分支顺序，凭据可能绕过我们的后端'))
    out.append(('非 Windows 仍会落明文', 'if os.name != \'nt\':\n        return data' in ss or
                'return data' in ss, '明文兜底是否还在'))

    si = read('app/single_instance.py')
    out.append(('SingleInstance.__init__ 可包', 'class SingleInstance' in si and 'def __init__' in si, 'flock 注入点'))
    gone = (not os.path.isfile(os.path.join(VENDOR, 'app', 'app_update.py'))
            and not os.path.isfile(os.path.join(VENDOR, 'app', 'update_ui.py')))
    out.append(('软件自更新已从源码剔除', gone, 'app_update.py / update_ui.py 必须不存在'))
    gd = read('app/gdrive.py')
    bind = re.search(r'from \.secure_store import dpapi as (\w+)', gd)
    out.append(('gdrive 里 dpapi 的绑定名', bool(bind), bind.group(1) if bind else '上游改了写法，需同步改 patch_gdrive_dpapi'))

    # 明文兜底：我们的 backend 是否真的接上了（运行期判定）
    try:
        sys.path.insert(0, PROJECT)
        os.environ.setdefault('LDM_KEYSTORE', 'file')
        from mac import overlay                          # noqa: E402
        _ss, be = overlay.install(verbose=False)
        st = be.selftest()
        out.append(('运行期：凭据后端真的在工作', st.get('crypto') == 'ok', str(st)))
        out.append(('运行期：ffmpeg 真被发现', not str(overlay.applied().get('ffmpeg', '')).startswith('MISSING'),
                    overlay.applied().get('ffmpeg')))
    except Exception as exc:                             # noqa: BLE001
        out.append(('运行期：适配层可加载', False, f'{type(exc).__name__}: {exc}'))
    return out


# ---------------------------------------------------------------- 快照完整性
def tree_hash(root):
    out = {}
    for dp, dn, fn in os.walk(root):
        dn[:] = [d for d in dn if d not in SKIP_DIRS]
        for f in fn:
            p = os.path.join(dp, f)
            try:
                out[os.path.relpath(p, root)] = hashlib.sha256(open(p, 'rb').read()).hexdigest()
            except OSError:
                pass
    return out


def check_pristine() -> tuple[bool, str]:
    """vendor 是否等于它声称的那个 tag（用 GitHub 的 tarball 重算）。"""
    tag = ''
    if os.path.isfile(STAMP):
        tag = (re.search(r'\bv[\d.]+\b', open(STAMP).read()) or [None])
        tag = tag[0] if tag[0] else ''
    if not tag:
        return False, 'vendor/UPSTREAM.txt 里没有 tag，无法核对'
    tmp = tempfile.mkdtemp(prefix='ldm-verify-', dir='/tmp')
    ball = os.path.join(tmp, 'src.tgz')
    try:
        ok, err = _net(f'https://codeload.github.com/{UPSTREAM}/tar.gz/refs/tags/{tag}', ball)
        if not ok:
            return False, f'下载 tag {tag} 源码失败：{err}'
        with tarfile.open(ball) as t:
            t.extractall(tmp)
        inner = [d for d in os.listdir(tmp) if os.path.isdir(os.path.join(tmp, d)) and d != 'src.tgz']
        if not inner:
            return False, 'tarball 内容异常'
        ref = os.path.join(tmp, inner[0])
        a, b = tree_hash(ref), tree_hash(VENDOR)
        diff = sorted(k for k in set(a) & set(b) if a[k] != b[k])
        extra = sorted(set(b) - set(a))
        missing = sorted(set(a) - set(b))
        bad = [k for k in diff if k not in MAC_PATCHED] + [k for k in missing if k not in MAC_REMOVED] + extra
        good = not bad
        return good, (f'与 {tag} + 已知 mac 补丁面一致（改 {len(diff)} 删 {len(missing)}，都在册；{len(b)} 文件）' if good else
                      f'超出已知补丁面 {len(bad)}：{bad[:8]}')
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def sync_to(tag: str) -> bool:
    print(f'== 同步 vendor 到上游 {tag} ==')
    keep = os.path.join(tempfile.gettempdir(), f'ldm-vendor-backup-{os.getpid()}')
    if os.path.isdir(VENDOR):
        shutil.move(VENDOR, keep)                       # 出事能退回
        print(f'  旧快照已挪到 {keep}')
    tmp = tempfile.mkdtemp(prefix='ldm-sync-', dir='/tmp')
    ball = os.path.join(tmp, 'src.tgz')
    ok, err = _net(f'https://codeload.github.com/{UPSTREAM}/tar.gz/refs/tags/{tag}', ball)
    if not ok:
        print(f'  下载失败：{err}')
        if os.path.isdir(keep):
            shutil.move(keep, VENDOR)
            print('  已回滚到旧快照')
        shutil.rmtree(tmp, ignore_errors=True)
        return False
    with tarfile.open(ball) as t:
        t.extractall(tmp)
    inner = [d for d in os.listdir(tmp) if os.path.isdir(os.path.join(tmp, d)) and d != 'src.tgz'][0]
    os.makedirs(os.path.dirname(VENDOR), exist_ok=True)
    shutil.move(os.path.join(tmp, inner), VENDOR)
    with open(STAMP, 'w', encoding='utf-8') as f:
        f.write(f'rev={tag}\nsource=https://github.com/{UPSTREAM}\nlicense=GPL-3.0\n'
                f'fetched={__import__("datetime").datetime.now(__import__("datetime").timezone.utc).isoformat()}\n'
                f'sha256={hashlib.sha256(open(ball, "rb").read()).hexdigest()}\n')
    shutil.rmtree(tmp, ignore_errors=True)
    print(f'  已写入 vendor/ 与 UPSTREAM.txt')
    return True


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('--check', action='store_true', help='只体检，不下载源码')
    ap.add_argument('--to', metavar='TAG', help='同步到指定 tag')
    ap.add_argument('--print-latest', action='store_true', help='只打印上游最新 tag 后退出（CI 用来比版本）')
    ap.add_argument('--no-pristine', action='store_true', help='跳过与上游 tarball 的逐字节核对（省一次下载）')
    args = ap.parse_args()

    if args.print_latest:
        print(latest_tag())
        return 0

    if not args.check:
        tag = args.to or latest_tag()
        print(f'目标 tag：{tag}')
        if not sync_to(tag):
            return 2

    bad = 0
    print('\n== 注入点探针 ==')
    for name, ok, detail in probes():
        bad += 0 if ok else 1
        print(f'  {"OK  " if ok else "DRIFT"}  {name}  | {detail}')
    if not args.no_pristine:
        print('\n== 快照完整性 ==')
        good, msg = check_pristine()
        bad += 0 if good else 1
        print(f'  {"OK  " if good else "DRIFT"}  {msg}')
    print('\n结论：', '注入点全部有效' if not bad else f'{bad} 项需要人工确认')
    return 0 if not bad else 1


if __name__ == '__main__':
    sys.exit(main())
