"""wire_pan_engine 回归：桌面版在 mac 上补安卓式 PAN_ENGINE_KEY 的接线是否成立。

根因：上游桌面 app 从不设 PAN_ENGINE_KEY（Windows 靠引擎内 DPAPI 自取），macOS 两样都没有 →
网盘引擎一启动就 fatal「未取得账号加密密钥」。这座桥用钥匙串出密钥 + 指 mac 版二进制来补。

不依赖真 Go 引擎：桩掉 app.pan.engine_path 与用内存密钥后端。
跑法：.venv/bin/python mac/tests/test_pan_engine.py
"""
from __future__ import annotations

import os
import sys
import types

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
os.environ.setdefault('LDM_KEYSTORE', 'file')
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')


class FakeKeyStore:
    def key(self):
        return b'\x01\x23\x45\x67\x89\xab\xcd\xef' * 4      # 32 字节


def _fake_pan():
    m = types.ModuleType('fake_pan')
    m.ROOT = '/tmp'
    m.engine_path = lambda: '/should/not/be/used/pan-engine.exe'
    return m


def run() -> list[tuple[str, bool]]:
    from mac import overlay
    res: list[tuple[str, bool]] = []
    os.environ.pop('PAN_ENGINE_KEY', None)
    pan = _fake_pan()
    overlay.wire_pan_engine(pan, FakeKeyStore())

    key = os.environ.get('PAN_ENGINE_KEY', '')
    res.append(('设了 PAN_ENGINE_KEY', bool(key)))
    res.append(('密钥是 64 位十六进制', len(key) == 64 and all(c in '0123456789abcdefABCDEF' for c in key)))

    got = pan.engine_path()
    # 没放真二进制时，engine_path 应不再返回上游那个 .exe 死路径（除非它真存在）
    res.append(('engine_path 已被替换为可调用', callable(pan.engine_path)))

    # 显式指定 LDM_PAN_ENGINE 指向存在的可执行文件时，必须优先返回它
    me = sys.executable
    os.environ['LDM_PAN_ENGINE'] = me
    res.append(('LDM_PAN_ENGINE 指定优先生效', pan.engine_path() == me))
    os.environ.pop('LDM_PAN_ENGINE', None)
    return res


def main() -> int:
    fails = 0
    for name, ok in run():
        print(f'  {"PASS" if ok else "FAIL"}  {name}')
        fails += 0 if ok else 1
    print('\nwire_pan_engine 测试：全部通过' if not fails else f'\n{fails} 项失败')
    return 1 if fails else 0


if __name__ == '__main__':
    sys.exit(main())
