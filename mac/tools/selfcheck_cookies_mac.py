"""macOS 浏览器 Cookie 读取的人工自检工具（只打印计数，绝不打印任何 cookie 值或域名清单）。

用法：
    .venv/bin/python mac/tools/selfcheck_cookies_mac.py                    # 所有认出来的浏览器
    .venv/bin/python mac/tools/selfcheck_cookies_mac.py Chrome --profile Default
    .venv/bin/python mac/tools/selfcheck_cookies_mac.py --domain bilibili.com

第一次访问 Keychain 时 macOS 会弹授权框（要点「允许」）；超时或点拒绝都会如实报出来。
"""
from __future__ import annotations

import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import cookies_mac as cm                                                   # noqa: E402


def report(name: str, profile: str, domains: list[str] | None) -> int:
    got = cm.read_profile_cookies(name, profile, domains)
    st = cm.get_last_stats()
    err = cm.get_last_error()
    key = st.get('key')
    print(f'  profile {profile}: 解出 {len(got)} 条 / 表内 {st.get("total", 0)} 条 / '
          f'解不开 {st.get("undecryptable", 0)} 条 / 前缀不认识 {st.get("unsupported") or "无"} / '
          f'域名头 {st.get("domain_check") or {}} / 打开方式 {st.get("opened", "-")}'
          + (f' / 密钥 {key["salt"]}/{key["iterations"]}/{key["digest"]}' if key else ''))
    if got:
        hosts = {c['domain'].lstrip('.') for c in got}
        secure = sum(1 for c in got if c['secure'])
        http = sum(1 for c in got if c['httpOnly'])
        session = sum(1 for c in got if c['session'])
        print(f'    非空值 {sum(1 for c in got if c["value"])} 条，安全位 secure={secure} httpOnly={http} '
              f'会话={session}，涉及 {len(hosts)} 个域（域名与值不打印）')
    if err:
        print(f'    注意：{err}')
    return len(got)


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description='macOS 浏览器 Cookie 读取自检（只报计数）')
    ap.add_argument('browser', nargs='?', default='', help='Chrome / Edge / Brave / Arc / Chromium')
    ap.add_argument('--profile', default='', help='只查这个 profile；不写就查该浏览器所有 profile')
    ap.add_argument('--domain', action='append', default=[], help='只统计这些域名（可重复）')
    ap.add_argument('--all-profiles', action='store_true', help='所有浏览器的所有 profile 都查一遍')
    args = ap.parse_args(argv)

    print('装了的浏览器（可执行文件）:')
    for name, path in cm.installed():
        print(f'  {name}: {path}')
    found = cm.detect_browsers()
    print('有用户数据目录的浏览器:')
    for name, path in found:
        print(f'  {name}: {path}')
    if not found:
        print('  （没有：这台机器上没有可读的 Chromium 系浏览器数据）')
        return 1

    want = [s for s in found if not args.browser or s[0].lower() == args.browser.lower()]
    if args.browser and not want:
        print(f'没找到浏览器 {args.browser}（有的：{", ".join(n for n, _ in found)}）')
        return 1
    total = 0
    for name, path in want:
        print(f'{name}  {path}')
        profiles = [args.profile] if args.profile else (
            cm.detect_profiles(path) or (['Default'] if args.all_profiles else []))
        if not profiles:
            print('  （没指定 profile，也没有带 Cookies 的 profile 目录；加 --profile 或 --all-profiles）')
            continue
        for p in profiles:
            total += report(name, p, args.domain or None)
    print(f'合计解出 {total} 条')
    return 0


if __name__ == '__main__':
    raise SystemExit(main(sys.argv[1:]))
