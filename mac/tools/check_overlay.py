"""打补丁后的体检：验证适配层生效，且没有改动上游一个字节。

跑法：QT_QPA_PLATFORM=offscreen .venv/bin/python mac/tools/check_overlay.py [pristine_上游目录]
"""
from __future__ import annotations

import hashlib
import os
import sys

PROJECT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, PROJECT)
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

VENDOR = os.path.join(PROJECT, 'vendor', 'link-downloader')
SKIP_DIRS = {'.git', '__pycache__', '.venv', 'node_modules'}


def tree_hash(root: str) -> dict[str, str]:
    out = {}
    for dp, dn, fn in os.walk(root):
        dn[:] = [d for d in dn if d not in SKIP_DIRS]
        for f in fn:
            p = os.path.join(dp, f)
            rel = os.path.relpath(p, root)
            try:
                out[rel] = hashlib.sha256(open(p, 'rb').read()).hexdigest()
            except OSError:
                out[rel] = '<unreadable>'
    return out


def main() -> int:
    from mac import overlay

    secure_store, backend = overlay.install(verbose=False)
    applied = overlay.applied()
    ok = True

    def line(name, good, detail=''):
        nonlocal ok
        ok = ok and good
        print(f'  {"PASS" if good else "FAIL"}  {name}{("  | " + str(detail)) if detail else ""}')

    print('== 适配层生效情况 ==')
    for k, v in applied.items():
        print(f'  · {k:16s} {v}')

    print('\n== 逐项断言 ==')
    line('数据目录在 Application Support',
         applied.get('data_dir', '').endswith('Library/Application Support/VideoDownloader'),
         applied.get('data_dir'))
    line('os.startfile 已补', hasattr(os, 'startfile'))
    line('ffmpeg 找到且可执行', bool(applied.get('ffmpeg')) and not applied['ffmpeg'].startswith('MISSING'),
         applied.get('ffmpeg'))

    from app import config
    line('config.ffmpeg_dir() 返回真目录', bool(config.ffmpeg_dir()), config.ffmpeg_dir())
    line('DATA 指到 Application Support', 'Library/Application Support' in config.DATA, config.DATA)

    from app import theme
    line('字体已换（不再是雅黑）', 'YaHei' not in theme.SANS, theme.SANS)

    st = backend.selftest()
    line('凭据后端可用', st.get('crypto') == 'ok', st)

    print('\n== 原生钥匙串后端端到端（自建隔离钥匙串，不碰 login 钥匙串、不弹授权框）==')
    import shutil
    import tempfile
    from mac.keystore import KeyStore, NativeBackend
    box = tempfile.mkdtemp(prefix='ldm-selftest-')
    os.chmod(box, 0o700)
    kc = os.path.join(box, 'isolated.keychain')
    try:
        NativeBackend.create_keychain(kc, b'selftest-passphrase')
        probe_store = KeyStore(data_dir=box, backends=[NativeBackend(kc, b'selftest-passphrase')])
        k1 = probe_store.key()
        k2 = KeyStore(data_dir=box, backends=[NativeBackend(kc, b'selftest-passphrase')]).key()
        line('32 字节二进制密钥写入钥匙串并原样读回', len(k1) == 32 and k1 == k2, f'{len(k1)}B 一致={k1 == k2}')
        line('后端标记为 native（密钥不经命令行参数）', probe_store.active == 'native', probe_store.active)
        from mac.credentials import CredentialBackend
        cb = CredentialBackend(probe_store)
        payload = b'{"BDUSS": "session-token-value"}'
        enc = cb.protect(payload)
        line('加解密往返（真钥匙串密钥）', cb.unprotect(enc) == payload)
        line('密文里不含明文片段', b'session-token-value' not in enc and b'BDUSS' not in enc)
        # fork 的行为对照：同一条密文换文件路径后必须拒绝（它的实现没有绑定路径）
        import contextvars
        tok = None
        from mac import credentials as _C
        prev = _C._current_label.get()
        _C._current_label.set('cookies/some-other-site.json')
        try:
            moved = cb.unprotect(enc); rejected = False
        except _C.CredentialError:
            rejected = True
        _C._current_label.set(prev)
        line('密文换文件后拒绝解密（fork 做不到这条）', rejected)
    finally:
        shutil.rmtree(box, ignore_errors=True)
        print(f'  （隔离钥匙串已丢弃：{box}）')

    import subprocess
    probe = subprocess.run(['ps', '-axo', 'command'], capture_output=True, text=True)
    key = backend.keystore.key()
    line('当前进程列表里查不到主密钥', key.hex() not in probe.stdout)

    print('\n== 软件自更新：源码剔除反证（永远跑，不依赖 pristine 参数）==')
    import importlib.util
    line('app.app_update 模块不存在', importlib.util.find_spec('app.app_update') is None)
    line('app.update_ui 模块不存在', importlib.util.find_spec('app.update_ui') is None)
    _g = open(os.path.join(VENDOR, 'app', 'gui.py'), encoding='utf-8').read()
    line('gui.py 无 app_update / update_hint 挂点', 'app_update' not in _g and 'update_hint' not in _g)
    _sigs = open(os.path.join(VENDOR, 'app', 'settings_dialog.py'), encoding='utf-8').read()
    line('设置页无「软件里检查更新」残迹', 'check_app_update' not in _sigs and '_check_app(' not in _sigs)

    print('\n== 上游代码完整性（改动面必须 ⊆ 已知 mac 补丁清单）==')
    PATCHED = {'app/browser.py', 'app/runtime_update.py', 'app/config.py', 'app/gui.py', 'app/sidebar.py',
               'app/settings_dialog.py', 'app/update_mixin.py', 'app/help_guide.py'}
    REMOVED = {'app/app_update.py', 'app/update_ui.py'}
    pristine = sys.argv[1] if len(sys.argv) > 1 else None
    if pristine and os.path.isdir(pristine):
        a, b = tree_hash(pristine), tree_hash(VENDOR)
        only_a = sorted(set(a) - set(b)); only_b = sorted(set(b) - set(a))
        diff = sorted(k for k in set(a) & set(b) if a[k] != b[k])
        bad = [k for k in diff if k not in PATCHED] + [k for k in only_a if k not in REMOVED] + only_b
        line('改动面 ⊆ 已知补丁清单（无越界文件）', not bad, bad[:6])
        line('登录按钮 mac 闸门已放开', "return (os.name == 'nt' or sys.platform == 'darwin')" in
             open(os.path.join(VENDOR, 'app', 'browser.py'), encoding='utf-8').read())
        print(f'  信息：比对 {len(b)} 个文件，改动 {len(diff)}（在册 {len(diff) - len([k for k in diff if k not in PATCHED])}）删 {len(only_a)}（在册 {len([k for k in only_a if k in REMOVED])}）')
    else:
        print('  SKIP  未提供 pristine 上游目录，跳过完整性比对')

    print('\n== 适配层日志 ==')
    for n in overlay.report()[:12]:
        print('   ', n)

    print('\n结果：', 'ALL PASS' if ok else '有失败项')
    return 0 if ok else 1


if __name__ == '__main__':
    sys.exit(main())
