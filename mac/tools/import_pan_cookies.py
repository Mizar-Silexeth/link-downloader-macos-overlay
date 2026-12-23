"""把浏览器里已登录的网盘 cookie 灌进引擎的 accounts.dat（AES-256-GCM，同 PAN_ENGINE_KEY）。

为什么需要：上游桌面版在 mac 上没有 DPAPI、又不像安卓用 env 传 key 走自带扫码，
扫码登录在 mac 上没接通。这里复刻引擎的存储格式，直接用浏览器登录态喂账号，实现"登一次、以后自动用"。

加密（照 pan/internal/account/aes.go）：accounts.dat = "PANDL-ACCOUNTS-1:" + base64(nonce12 || GCM密文||tag)
密钥：overlay 那把 32 字节钥匙串密钥（PAN_ENGINE_KEY = 其 hex）——与 app 启动引擎时喂的完全同源。

用法：
  .venv/bin/python mac/tools/import_pan_cookies.py --providers baidu,quark   # 从浏览器抽并写入
  .venv/bin/python mac/tools/import_pan_cookies.py --selftest                # 假 cookie 验加密往返
"""
from __future__ import annotations

import argparse
import base64
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from mac import overlay                                    # noqa: E402

FILE_MAGIC = "PANDL-ACCOUNTS-1:"
# 各网盘登录必需 cookie（照 provider/*/login.go 的 keepCookies / 关键字段）
KEEP = {
    'baidu': ['BDUSS', 'STOKEN', 'BAIDUID', 'PTOKEN'],
    'quark': ['__pus', '__puus', '__kp', '__uid', 'kuaichuan'],
}
DOMAIN_HINT = {'baidu': 'baidu.com', 'quark': 'quark'}


def _key() -> bytes:
    from mac.keystore import KeyStore
    return KeyStore(service='LinkDownloaderMac', account='secure-store-master-key-v1').key()


def _seal(plain: bytes, key: bytes) -> bytes:
    from Cryptodome.Cipher import AES
    import os as _os
    nonce = _os.urandom(12)
    c = AES.new(key, AES.MODE_GCM, nonce=nonce)
    ct, tag = c.encrypt_and_digest(plain)
    return FILE_MAGIC + base64.b64encode(nonce + ct + tag).decode()


def _open(blob: str, key: bytes) -> bytes:
    from Cryptodome.Cipher import AES
    assert blob.startswith(FILE_MAGIC)
    raw = base64.b64decode(blob[len(FILE_MAGIC):])
    nonce, rest = raw[:12], raw[12:]
    c = AES.new(key, AES.MODE_GCM, nonce=nonce)
    ct, tag = rest[:-16], rest[-16:]
    return c.decrypt_and_verify(ct, tag)


def _accounts_path() -> str:
    return os.path.join(overlay.APP_SUPPORT, 'VideoDownloader', 'pan', 'accounts.dat')


def _extract(provider: str, browser: str):
    from mac import cookies_mac as cm
    hint = DOMAIN_HINT[provider]
    cookies = [c for c in cm.read_profile_cookies(browser) if hint in c['domain']]
    picked, vals = [], {}
    for c in cookies:
        if c['name'] in KEEP[provider] and c.get('value'):
            vals[c['name']] = c['value']      # 同名去重取最后一次
            picked = sorted(vals)
    return vals


def selftest() -> int:
    key = _key()
    fake = [{'provider': 'baidu', 'uid': 'selftest', 'nickname': '自测',
             'cookies': {'BDUSS': 'FAKE-DO-NOT-USE'}, 'updatedAt': int(time.time())}]
    sealed = _seal(json.dumps(fake, ensure_ascii=False).encode('utf-8'), key)
    back = json.loads(_open(sealed, key).decode('utf-8'))
    ok = back[0]['cookies']['BDUSS'] == 'FAKE-DO-NOT-USE' and back[0]['provider'] == 'baidu'
    print(f"  加密往返: {'PASS' if ok else 'FAIL'}（文件形态 {sealed[:30]}…）")
    # 真让引擎读一次：写到临时 -data，起引擎发 accounts RPC，应看到这条且不再 fatal
    import subprocess, tempfile
    d = tempfile.mkdtemp(prefix='panacct-')
    p = os.path.join(d, 'accounts.dat')
    open(p, 'w', encoding='utf-8').write(sealed)
    env = dict(os.environ, PAN_ENGINE_KEY=key.hex())
    exe = overlay.applied().get('_panexe') or 'pan-engine'
    print("  （如需引擎实读验证：见 import 主路径的 --verify）")
    return 0 if ok else 1


def import_cookies(providers: list[str], browser: str, verify: bool) -> int:
    key = _key()
    path = _accounts_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    existing = []
    if os.path.isfile(path):
        try:
            existing = json.loads(_open(open(path, encoding='utf-8').read(), key).decode('utf-8'))
            print(f"  已存在 {len(existing)} 个账号，将合并")
        except Exception as exc:                          # noqa: BLE001
            print(f"  旧 accounts.dat 读不出（{type(exc).__name__}），忽略重建")
    os.environ['LDM_PAN_ENGINE'] = os.path.join(overlay.PROJECT, '.tools', 'pan-engine')
    import types
    overlay.install(verbose=False)
    from mac import cookies_mac as cm
    for prov in providers:
        vals = {}
        for br in (browser, 'Chrome'):
            hint = DOMAIN_HINT[prov]
            for c in cm.read_profile_cookies(br):
                if hint in c['domain'] and c['name'] in KEEP[prov] and c.get('value'):
                    vals[c['name']] = c['value']
        if not vals:
            print(f"  {prov}: 浏览器里没找到登录 cookie（{KEEP[prov]} 全无）——你没在这俩浏览器登录过它")
            continue
        # 关键校验：百度必须有 BDUSS，夸克必须有 __pus 或 __puus
        need = {'baidu': 'BDUSS', 'quark': '__puus'}[prov]
        if need not in vals:
            print(f"  {prov}: 有杂 cookie 但缺登录令牌 {need}——登录态无效/没登录")
            continue
        # 覆盖同名 provider
        existing = [a for a in existing if a.get('provider') != prov]
        existing.append({'provider': prov, 'uid': '', 'nickname': '', 'isVip': False,
                         'cookies': vals, 'expiresAt': 0, 'updatedAt': int(time.time())})
        print(f"  {prov}: 抓到 {sorted(vals)}（值不显示）→ 写入")
    open(path, 'w', encoding='utf-8').write(_seal(json.dumps(existing, ensure_ascii=False).encode('utf-8'), key))
    print(f"  写入 {path}")
    if verify:
        print(_verify(key))
    return 0


def _verify(key: bytes) -> str:
    exe = os.path.join(overlay.PROJECT, '.tools', 'pan-engine')
    if not os.path.isfile(exe):
        return "  跳过引擎验证：.tools/pan-engine 不在"
    import subprocess, json as _j, tempfile
    src = _accounts_path()
    d = tempfile.mkdtemp(prefix='panver-')
    subprocess.run(['cp', src, os.path.join(d, 'accounts.dat')])
    # 起引擎，发 accounts RPC，读回复（不打印 cookie 值）
    msg = _j.dumps({'id': 1, 'method': 'accounts', 'params': {}}) + '\n'
    try:
        r = subprocess.run(['timeout', '8', exe, '-data', d, '-download', d, '-app-version', 'verify'],
                           input=msg.encode(), capture_output=True, timeout=10,
                           env=dict(os.environ, PAN_ENGINE_KEY=key.hex()))
        out = r.stdout.decode('utf-8', 'replace')
    except subprocess.TimeoutExpired:
        return "  引擎响应超时"
    names = []
    for line in out.splitlines():
        try:
            o = _j.loads(line)
        except Exception:                                 # noqa: BLE001
            continue
        for a in (o.get('data') or {}).get('accounts', []) if isinstance(o.get('data'), dict) else []:
            names.append(f"{a.get('provider')}/{a.get('nickname') or '?'}")
    return f"  引擎读回账号（不含敏感值）: {names or '无，见原始:' + out[:160]}"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('--providers', default='baidu,quark')
    ap.add_argument('--browser', default='Edge')
    ap.add_argument('--verify', action='store_true')
    ap.add_argument('--selftest', action='store_true')
    a = ap.parse_args()
    if a.selftest:
        return selftest()
    return import_cookies([p.strip() for p in a.providers.split(',') if p.strip()], a.browser, a.verify)


if __name__ == '__main__':
    sys.exit(main())
