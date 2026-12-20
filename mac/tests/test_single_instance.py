"""patch_single_instance 回归：mac 上第二实例必须拿不到锁、被拒（防双开写坏 SQLite）。

不依赖 Qt/上游真模块：用桩 SingleInstance（init 里只把 primary=True），喂进
patch_single_instance，验锁行为。mac 上跑真分支；非 mac 只验不崩且不强制单例（上游原语义）。
APPDATA 指到临时目录，绝不碰用户真实数据目录。
跑法：.venv/bin/python mac/tests/test_single_instance.py
"""
from __future__ import annotations

import os
import sys
import tempfile
import types

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
os.environ.setdefault('LDM_KEYSTORE', 'file')


def _stub_module():
    m = types.ModuleType('fake_single')
    class SingleInstance:
        def __init__(self, name=None):
            self.primary = True
    m.SingleInstance = SingleInstance
    return m


def run() -> list[tuple[str, bool]]:
    from mac import overlay
    res: list[tuple[str, bool]] = []
    tmp = tempfile.mkdtemp(prefix='ldm-si-')
    os.environ['APPDATA'] = tmp
    try:
        m = _stub_module()
        overlay.patch_single_instance(m)
        i1 = m.SingleInstance()
        i2 = m.SingleInstance()
        if overlay.IS_MAC:
            res.append(('mac 第一个实例拿到锁(primary=True)', bool(i1.primary)))
            res.append(('mac 第二个实例被拒(primary=False)', i2.primary is False))
            lk = os.path.join(tmp, 'VideoDownloader', 'instance.lock')
            res.append(('锁文件确实落在临时目录', os.path.isfile(lk)))
        else:
            # 非 mac：上游原语义恒多开，overlay 不强行单例；只验不崩、且没误关第二个
            res.append(('非 mac 不强加单例(两实例都 primary=True)', bool(i1.primary) and bool(i2.primary)))
    finally:
        os.environ.pop('APPDATA', None)
    return res


def main() -> int:
    fails = 0
    for name, ok in run():
        print(f'  {"PASS" if ok else "FAIL"}  {name}')
        fails += 0 if ok else 1
    print('\npatch_single_instance 测试：全部通过' if not fails else f'\n{fails} 项失败')
    return 1 if fails else 0


if __name__ == '__main__':
    sys.exit(main())
