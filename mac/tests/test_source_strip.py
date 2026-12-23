"""2026-12-23 源码手术回归：钉死三件事不倒退。

① 软件自更新 = 源码里不存在（文件删了、挂点没了、import 不起来）——不是运行时拦截；
② 网站登录的 mac 闸门在源码层放开（browser.available 不再是 os.name=='nt' 独门）；
③ YouTube 的 Deno 运行时 mac 化（资产名 apple-darwin、落点无 .exe、supported 认 Darwin）。

跑法：.venv/bin/python mac/tests/test_source_strip.py
"""
from __future__ import annotations

import importlib.util
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
PROJECT = os.path.dirname(os.path.dirname(HERE))
VENDOR = os.path.join(PROJECT, 'vendor', 'link-downloader')
sys.path.insert(0, PROJECT)


def _read(*rel):
    with open(os.path.join(VENDOR, *rel), encoding='utf-8') as f:
        return f.read()


def run() -> list[tuple[str, bool]]:
    res: list[tuple[str, bool]] = []

    def line(name: str, good: bool):
        res.append((name, bool(good)))

    # ① 更新器：文件级 + import 级 + 挂点级
    line('app/app_update.py 不存在', not os.path.isfile(os.path.join(VENDOR, 'app', 'app_update.py')))
    line('app/update_ui.py 不存在', not os.path.isfile(os.path.join(VENDOR, 'app', 'update_ui.py')))
    sys.path.insert(0, VENDOR)
    for mod in ('app.app_update', 'app.update_ui'):
        try:
            line(f'import {mod} 必须失败', importlib.util.find_spec(mod) is None)
        except (ImportError, ValueError):
            line(f'import {mod} 必须失败', True)
    gui = _read('app', 'gui.py')
    line('gui.py 无 app_update / update_hint 字样', 'app_update' not in gui and 'update_hint' not in gui)
    sd = _read('app', 'settings_dialog.py')
    line('设置页无软件更新检查残迹', 'check_app_update' not in sd and '_check_app(' not in sd and 'app_update_row' not in sd)
    um = _read('app', 'update_mixin.py')
    line('update_mixin 只剩内核更新', '_check_app_update' not in um and 'UpdateDialog' not in um and 'core_update' in um)
    cfg = _read('app', 'config.py')
    line('config 无 check_app_update / skip_app_version', 'check_app_update' not in cfg and 'skip_app_version' not in cfg)
    ov = os.path.join(PROJECT, 'mac', 'overlay.py')
    ovs = open(ov, encoding='utf-8').read()
    line('overlay 不再拦截（disable_self_update 已绝迹）', 'disable_self_update' not in ovs)
    line('overlay 有剔除反证（verify_no_self_update 在位）', 'def verify_no_self_update' in ovs)

    # ② 登录 mac 闸门
    br = _read('app', 'browser.py')
    line('browser.available() 放开 darwin', "(os.name == 'nt' or sys.platform == 'darwin') and bool(find_browser()[0])" in br)
    line('browser 装了 mac 检测', '_installed_mac' in br and '_MAC_APPS' in br)
    line('browser 装了 posix 进程管理', '_profile_processes_posix' in br and 'os.killpg' in br and 'SIGTERM' in br)
    line('browser 启动自成会话（posix）', 'start_new_session' in br)

    # ③ Deno mac 化
    ru = _read('app', 'runtime_update.py')
    line('deno 资产名认 apple-darwin', 'apple-darwin' in ru)
    line('deno 落点按平台去 .exe', "'deno.exe' if os.name == 'nt' else 'deno'" in ru)
    line('deno supported() 认 Darwin', "platform.system() == 'Darwin'" in ru)
    line('deno 解包成员按平台 + chmod 执行位', "'deno.exe' if os.name == 'nt' else 'deno'" in ru and '0o755' in ru)

    # ④ 装机路径级（mac 上真跑）：Edge/Chrome 至少找到一个，available 为真
    try:
        from mac import overlay
        overlay.install(verbose=False)
        from app import browser as _b
        if sys.platform == 'darwin':
            line('本机 installed() 非空（.app 探测在工作）', bool(_b.installed()))
            line('本机 available() = True（登录按钮会点亮）', _b.available())
        else:
            line('非 mac 跳过动态项', True)
    except Exception as exc:      # noqa: BLE001
        line(f'动态自检可加载：{type(exc).__name__}', False)
    return res


if __name__ == '__main__':
    rows = run()
    bad = [n for n, ok in rows if not ok]
    for n, ok in rows:
        print(f'  {"PASS" if ok else "FAIL"}  {n}')
    print(f'共 {len(rows)} 条，失败 {len(bad)} 条')
    sys.exit(1 if bad else 0)
