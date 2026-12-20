"""上游 Cookie 存读往返缺陷的最小复现（对应 docs/upstream-issue-cookie-roundtrip.md）。

只用标准库 + 上游自己的 `app.secure_store`，不需要网络、不需要真浏览器、不需要 macOS：

    .venv/bin/python mac/tools/repro_cookie_roundtrip.py            # 打印对照表
    .venv/bin/python mac/tools/repro_cookie_roundtrip.py --strict   # 有不一致就 exit 1（CI 用）

上游修好后 `--strict` 会转为通过；这就是「等上游定案、我们不自建私有格式」的落地方式。
"""
from __future__ import annotations

import argparse
import os
import sys
from http.cookiejar import Cookie

PROJECT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
VENDOR = os.path.join(PROJECT, 'vendor', 'link-downloader')
sys.path.insert(0, VENDOR)

CASES = (
    ('名字为空、值非空（浏览器里真实存在的形态）', '', 'S3cr3t'),
    ('名字非空、值为 None（上游 dump 用「名字留空」编码的就是它）', 'lonely', None),
    ('正常 cookie（对照组，应当永远一致）', 'BDUSS', 'abcDEF123'),
)


def make(name: str, value: str | None) -> Cookie:
    return Cookie(0, name, value, None, False, '.example.com', True, True, '/', True,
                  False, None, False, None, None, {'HttpOnly': 'TRUE'})


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('--strict', action='store_true', help='任何一条往返不一致就返回非 0')
    args = ap.parse_args()

    try:
        from app import secure_store as ss
    except Exception as exc:                            # noqa: BLE001
        print(f'导入上游 secure_store 失败（先在 vendor 环境里跑）：{type(exc).__name__}: {exc}')
        return 2

    print(f'被测：{VENDOR}\n')
    bad = []
    for label, name, value in CASES:
        original = make(name, value)
        text = ss.dump_cookies([original])
        rows = [l for l in text.splitlines() if l.strip() and not l.startswith('# ')]
        back = ss.parse_cookies(text)
        got = (back[0].name, back[0].value) if back else ('<整条丢失>', '<整条丢失>')
        same = got == (original.name, original.value)
        if not same:
            bad.append(label)
        print(('  OK   ' if same else '  BROKEN') + f'  {label}')
        print(f'         写入前 {(original.name, original.value)!r}')
        print(f'         读回后 {got!r}')
        print(f'         落盘行 {repr(rows[0]) if rows else repr("<无行>")}')
        print()

    # 歧义的结构证据：两类记录落盘后列形状相同
    a = [l for l in ss.dump_cookies([make('', 'S3cr3t')]).splitlines() if l.strip() and not l.startswith('# ')][0]
    b = [l for l in ss.dump_cookies([make('lonely', None)]).splitlines() if l.strip() and not l.startswith('# ')][0]
    shape = lambda line: tuple(bool(col) for col in line.split('\t'))
    print('结构歧义证明：两类记录落盘后的「哪些列为真值」形状')
    print(f'  空名 cookie  : {shape(a)}')
    print(f'  值为 None    : {shape(b)}')
    print(f'  同形 = {shape(a) == shape(b)} → 读取侧无从区分，只能猜（secure_store.py:137-138）')

    if bad:
        print(f'\n不一致 {len(bad)} 条：{bad}')
    else:
        print('\n全部一致（上游可能已修，本脚本可退役）')
    return 1 if (bad and args.strict) else 0


if __name__ == '__main__':
    sys.exit(main())
