"""patch_ssl_ca 回归测试：守住"mac 上把 certifi 指给解释器"这个关键修复不倒退。

这个补丁是"解析全通、一下载就 SSL 失败"那类 bug 的解药（见 docs/REALWORLD-TEST.md 第 2 节）。
核心分支只在 macOS 生效，所以真逻辑要在真 mac 上验；非 mac 上只验"早退不崩 + 不覆盖用户已有配置"。
跑法：.venv/bin/python mac/tests/test_overlay.py
"""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
os.environ.setdefault('LDM_KEYSTORE', 'file')


def run() -> list[tuple[str, bool]]:
    from mac import overlay
    res: list[tuple[str, bool]] = []
    IS_MAC = overlay.IS_MAC

    # 1) 用户已自己设 SSL_CERT_FILE：不得覆盖（尊重用户/系统配置）
    saved = os.environ.get('SSL_CERT_FILE')
    os.environ['SSL_CERT_FILE'] = '/sentinel/user-ca.pem'
    out = overlay.patch_ssl_ca()
    res.append(('已存在 SSL_CERT_FILE 时不覆盖用户值', '/sentinel/user-ca.pem' in (out or '') or out == '已存在，未覆盖'))

    try:
        if IS_MAC:
            # 2) mac 上、未设 SSL_CERT_FILE：应指到 certifi 的证书包
            os.environ.pop('SSL_CERT_FILE', None)
            import certifi
            got = overlay.patch_ssl_ca()
            res.append(('mac 未设时指向 certifi 证书包', os.path.normpath(got) == os.path.normpath(certifi.where())))
            res.append(('mac 指完 SSL_CERT_FILE 环境变量已生效', os.environ.get('SSL_CERT_FILE') == got))
        else:
            os.environ.pop('SSL_CERT_FILE', None)
            got = overlay.patch_ssl_ca()
            res.append(('非 mac 早退不崩', True))  # 只要没抛异常到这
    finally:
        if saved is not None:
            os.environ['SSL_CERT_FILE'] = saved
        else:
            os.environ.pop('SSL_CERT_FILE', None)
    return res


def main() -> int:
    fails = 0
    for name, ok in run():
        print(f'  {"PASS" if ok else "FAIL"}  {name}')
        fails += 0 if ok else 1
    print('\npatch_ssl_ca 测试：全部通过' if not fails else f'\n{fails} 项失败')
    return 1 if fails else 0


if __name__ == '__main__':
    sys.exit(main())
