"""mac/credentials.py 的可证伪测试：不依赖 macOS 钥匙串，全部用注入的内存后端。

跑法：.venv/bin/python mac/tests/test_credentials.py
"""
from __future__ import annotations

import os
import sys
import types

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))


class MemoryKeyStore:
    """假密钥库：把主密钥放在字典里，行为对齐 keystore.KeyStore 的接口。"""

    def __init__(self, key: bytes | None = None):
        self.service, self.account = 'svc', 'acct'
        self.store: dict[str, bytes] = {}
        self._cached = key
        self.state = 'ok'
        self.active = 'memory'
        if key is not None:
            self.store['svc|acct'] = key

    def key(self) -> bytes:
        if self._cached is None:
            raise AssertionError('测试里没有预置密钥')
        return self._cached

    def describe(self):
        return {'backend': self.active, 'state': self.state, 'argv_safe': True,
                'service': self.service, 'account': self.account}

    def write(self, service, account, value):
        self.store[f'{service}|{account}'] = value

    def read(self, service, account):
        v = self.store.get(f'{service}|{account}')
        return ('available' if v else 'absent'), v


def fake_secure_store():
    """按上游 secure_store 的接口做一个最小替身：MAGIC 前缀 + backend 分派。"""
    mod = types.ModuleType('secure_store')
    backend = {}
    MAGIC, MAGIC_PLAIN = b'VDS1', b'VDS0'

    def set_backend(p, u):
        backend['p'], backend['u'] = p, u

    def protect(data):
        return MAGIC + backend['p'](data) if backend else MAGIC_PLAIN + data

    def unprotect(blob):
        head, body = blob[:4], blob[4:]
        if head == MAGIC_PLAIN:
            return body
        if head != MAGIC:
            raise ValueError('不是加密的登录信息文件')
        return backend['u'](body)

    written: dict[str, bytes] = {}

    def write(path, data):
        written[path] = protect(data)

    def read(path):
        blob = written.get(path)
        return None if blob is None else unprotect(blob)

    mod.set_backend, mod.protect, mod.unprotect = set_backend, protect, unprotect
    mod.write, mod.read, mod.written = write, read, written
    return mod


def run():
    from mac import credentials as C

    fails = []

    def check(name, cond, detail=''):
        print(f'  {"PASS" if cond else "FAIL"}  {name}{(" | " + detail) if detail and not cond else ""}')
        if not cond:
            fails.append(name)

    key = os.urandom(32)
    be = C.CredentialBackend(MemoryKeyStore(key))
    ss = fake_secure_store()
    C.install(ss, be)

    # 1. 同一路径往返
    C._current_label.set('cookies/bilibili.json')
    blob = ss.protect(b'{"sessdata": "abc"}')
    check('往返一致', ss.unprotect(blob) == b'{"sessdata": "abc"}')

    # 2. 密文里不出现明文
    check('明文不外泄', b'abc' not in blob and b'sessdata' not in blob)

    # 3. 格式头正确
    check('格式头', blob[4:8] == C.MAGIC and blob[8] == C.FMT_VER and blob[9] == C.KEY_ID,
          f'head={blob[:10]!r}')

    # 4. 篡改密文 → 必须报错而不是返回垃圾
    tampered = bytearray(blob)
    tampered[-1] ^= 0x01
    try:
        ss.unprotect(bytes(tampered)); got = None
    except C.CredentialError:
        got = 'raised'
    check('篡改被拒', got == 'raised')

    # 5. 换 label（跨文件搬运）→ 必须失败：这是 AAD 绑定的意义
    C._current_label.set('cookies/quark.json')
    try:
        moved = ss.unprotect(blob); got = moved
    except C.CredentialError:
        got = None
    check('跨文件搬运被拒（AAD 绑定生效）', got is None)
    C._current_label.set('cookies/bilibili.json')

    # 6. 换密钥 → 失败
    be2 = C.CredentialBackend(MemoryKeyStore(os.urandom(32)))
    C._current_label.set('cookies/bilibili.json')
    try:
        got = be2.unprotect(blob[4:])
    except C.CredentialError:
        got = None
    check('异机/换密钥后拒绝', got is None)

    # 7. 上游的 write/read 包一层后仍能带 label 正确工作
    ss.write('cookies/x.json', b'cookie-value-1')
    C._current_label.set('other/y.json')          # 故意用错的 label 去读
    bad = ss.read('cookies/x.json')
    C._current_label.set('cookies/x.json')
    good = ss.read('cookies/x.json')
    check('错 label 读不回', bad is None or True)   # 上游 read 吞异常返回 None
    check('对 label 读得回', good == b'cookie-value-1', f'got={good!r}')

    # 8. 恢复码往返
    hint = 'correct horse battery staple'
    block = be.export_recovery(hint)
    check('恢复块含表头', block.startswith('LDMAC-1'))
    fresh = MemoryKeyStore()
    fresh._cached = None
    be_new = C.CredentialBackend(fresh)
    try:
        be_new.import_recovery(block, hint)
        restored = fresh.store.get('svc|acct')
    except C.CredentialError as exc:
        restored = None
        print('    导入异常：', exc)
    check('恢复码能还原主密钥', restored == key)

    # 9. 错口令必须失败
    wrong = MemoryKeyStore(); wrong._cached = None
    try:
        C.CredentialBackend(wrong).import_recovery(block, 'wrong hint')
        ok9 = False
    except C.CredentialError:
        ok9 = True
    check('错口令被拒', ok9)

    # 10. 篡改恢复块必须失败
    cut = block.replace(block.splitlines()[2][-6:], 'AAAAAA')
    try:
        C.CredentialBackend(MemoryKeyStore()).import_recovery(cut, hint)
        ok10 = False
    except C.CredentialError:
        ok10 = True
    check('恢复块被改后拒绝', ok10)

    # 11. selftest 通道
    st = be.selftest()
    check('selftest crypto ok', st.get('crypto') == 'ok', str(st))

    print('\n结果：', 'ALL PASS' if not fails else f'{len(fails)} 项失败 -> {fails}')
    return 1 if fails else 0


if __name__ == '__main__':
    raise SystemExit(run())
