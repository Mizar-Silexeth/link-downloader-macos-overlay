"""macOS 凭据加密后端：接上游 `secure_store.set_backend()`，并把每条记录绑到它自己的文件。

上游留了一个官方扩展点——`secure_store.set_backend(protect_fn, unprotect_fn)`，本来是给安卓的
Android Keystore 桥用的：注册之后 `protect()` 会优先走后端，压根不碰 Windows 的 DPAPI。
macOS 完全可以走同一条正门，于是不需要在上游文件里插任何 `if sys.platform == 'darwin'`。

但正门只有 `bytes -> bytes`，拿不到「这段数据属于哪个文件」。已有的 mac 移植在这里选择直接改
`secure_store.py` 的源码（插 darwin 分支），代价是它必须永久手工合并上游改动。这里换个做法：
用 contextvar 包住 `secure_store.write/read`，在调用前后记下当前文件路径，于是 `protect()` 能把
路径作为 AAD 绑进 GCM 认证标签——密文一旦从 A 站点的文件搬到 B 站点的文件，解密会直接失败并说明原因，
而不是安静地返回一份错账号的 Cookie。

密文格式（body，紧跟上游的 `VDS1` 四字标记之后）：
    b'LDM1' | fmt_ver(1) | key_id(1) | nonce(12) | tag(16) | ciphertext
    AAD = b'LDM1' + fmt_ver + key_id + label
    明文自带 b'LDMP' 前缀，解密后先校验，防降级与跨格式灌入。

恢复码解决「钥匙串丢了就永久解不开」：主密钥可导出成一份口令包裹（scrypt 派生）的文本块，
用户自己存好，换机器 / 误删钥匙串后能整包找回。
"""
from __future__ import annotations

import base64
import contextvars
import hashlib
import os
import re
import secrets

from Cryptodome.Cipher import AES

from .keystore import KeyStore, KeyStoreError

MAGIC = b'LDM1'
PLAIN_MAGIC = b'LDMP'
FMT_VER = 1
KEY_ID = 1
NONCE_LEN = 12
TAG_LEN = 16
RECOVER_HEADER = 'LDMAC-1'
RECOVER_HINT_TAG = 'RECOVERY-HINT-V1'   # 内嵌口令的分隔标记（纯 ASCII，便于手工删除）

_current_label: contextvars.ContextVar[str] = contextvars.ContextVar('ldm_label', default='')


class CredentialError(RuntimeError):
    pass


def _b32enc(raw: bytes) -> str:
    return base64.b32encode(raw).decode().rstrip('=')


def _b32dec(text: str) -> bytes:
    pad = '=' * ((8 - len(text) % 8) % 8)
    return base64.b32decode(text.upper() + pad, casefold=True)


def _aead_key(passphrase: str, salt: bytes) -> bytes:
    # scrypt N=2**14/r=8/p=1：单核 ~50ms，够挡住离线爆破又不卡启动
    return hashlib.scrypt(passphrase.encode('utf-8'), salt=salt, n=1 << 14, r=8, p=1, dklen=32,
                          maxmem=1 << 26)


class CredentialBackend:
    """给 secure_store 用的 protect/unprotect 对。"""

    def __init__(self, keystore: KeyStore | None = None, log=None):
        self.keystore = keystore or KeyStore(log=log)
        self._log = log or (lambda level, msg: None)
        self.failures: list[str] = []

    # ---------------------------------------------------------------- 加解密
    def _key(self) -> bytes:
        return self.keystore.key()

    def protect(self, data: bytes) -> bytes:
        label = _current_label.get().encode('utf-8', 'surrogatepass')[:255]
        cipher = AES.new(self._key(), AES.MODE_GCM, nonce=os.urandom(NONCE_LEN))
        cipher.update(MAGIC + bytes([FMT_VER, KEY_ID]) + label)          # AAD：绑定格式版本 + 所属文件
        cipher_text, tag = cipher.encrypt_and_digest(PLAIN_MAGIC + data)
        return MAGIC + bytes([FMT_VER, KEY_ID]) + cipher.nonce + tag + cipher_text

    def unprotect(self, body: bytes) -> bytes:
        if body[:4] != MAGIC:
            raise CredentialError('不是本移植版加密的登录信息文件')
        ver, key_id = body[4], body[5]
        if ver > FMT_VER:
            raise CredentialError(f'文件由更新版本写出（格式 {ver}），请升级本软件')
        if key_id != KEY_ID:
            raise CredentialError(f'登录信息用的密钥编号 {key_id} 本机不存在')
        nonce, tag, ct = body[6:6 + NONCE_LEN], body[6 + NONCE_LEN:6 + NONCE_LEN + TAG_LEN], \
            body[6 + NONCE_LEN + TAG_LEN:]
        label = _current_label.get().encode('utf-8', 'surrogatepass')[:255]
        aad = MAGIC + bytes([ver, key_id]) + label
        cipher = AES.new(self._key(), AES.MODE_GCM, nonce=nonce)
        cipher.update(aad)
        try:
            plain = cipher.decrypt_and_verify(ct, tag)
        except (ValueError, KeyError) as exc:
            raise CredentialError(
                '登录信息与本机密钥不匹配：可能是从别的电脑 / 别的账号复制过来的，'
                '或者 macOS 钥匙串里的密钥已经换了。') from exc
        if not plain.startswith(PLAIN_MAGIC):
            raise CredentialError('登录信息内容异常（缺少内部标记），拒绝使用')
        return plain[len(PLAIN_MAGIC):]

    # ---------------------------------------------------------------- 恢复码
    def export_recovery(self, passphrase: str | None = None, embed: bool = True) -> str:
        """导出可离线保存的恢复块。不给口令就自动生成一段人类可读的重启口令。"""
        key = self._key()
        issued = secrets.token_bytes(4)
        if passphrase:
            secret = passphrase
        else:
            secret = _b32enc(secrets.token_bytes(10))[:16]
        salt = os.urandom(16)
        cipher = AES.new(_aead_key(secret, salt), AES.MODE_GCM, nonce=os.urandom(NONCE_LEN))
        cipher.update(MAGIC + b'R1')
        ct, tag = cipher.encrypt_and_digest(issued + key)
        checksum = hashlib.sha256(secret.encode()).digest()[:3]
        parts = [_b32enc(salt), _b32enc(cipher.nonce), _b32enc(tag), _b32enc(ct), _b32enc(checksum)]
        block = (f'{RECOVER_HEADER}\n'
                 + '\n'.join(f'{i + 1}. {p}' for i, p in enumerate(parts))
                 + f'\nkey_id={KEY_ID} fmt={FMT_VER} fields={len(parts)}\n')
        if embed:
            # 口令默认与块放在一起：下载器的用户大概率会丢口令，丢了就等于没备份。
            # 谨慎的人传 embed=False，或备份后手工删掉这一段——标记行是 ASCII，撕起来不会牵连正文。
            block += f'{RECOVER_HINT_TAG}\n{secret}\n'
        return block

    @staticmethod
    def _embedded_hint(block: str) -> str:
        lines = [ln.strip() for ln in block.splitlines() if ln.strip()]
        if RECOVER_HINT_TAG in lines:
            nxt = lines[lines.index(RECOVER_HINT_TAG) + 1:]
            return nxt[0] if nxt else ''
        return ''

    def import_recovery(self, block: str, hint_value: str | None = None) -> None:
        """从恢复块 + 口令把主密钥写回本机钥匙串。口令可以不单独给：块里内嵌时会自取。"""
        lines = [ln.strip() for ln in block.splitlines() if ln.strip()]
        if not lines or lines[0] != RECOVER_HEADER:
            raise CredentialError('恢复块头部标识不对，不是本软件导出的备份')
        got = {}
        for ln in lines[1:]:
            m = re.match(r'^(\d+)\.\s*([A-Z2-7]+)$', ln, re.I)
            if m:
                got[int(m.group(1))] = m.group(2)
        if len(got) != 5:
            raise CredentialError(f'恢复块字段不全（应有 5 段，实得 {len(got)} 段）')
        if not hint_value:
            hint_value = self._embedded_hint(block)
        if not hint_value:
            raise CredentialError('这份备份里没有口令，请把口令一并提供')
        salt, nonce, tag, ct, checksum = (_b32dec(got[i]) for i in range(1, 6))
        if hashlib.sha256(hint_value.encode()).digest()[:3] != checksum:
            raise CredentialError('口令错误（校验段不匹配）')
        cipher = AES.new(_aead_key(hint_value, salt), AES.MODE_GCM, nonce=nonce)
        cipher.update(MAGIC + b'R1')
        try:
            payload = cipher.decrypt_and_verify(ct, tag)
        except (ValueError, KeyError) as exc:
            raise CredentialError('恢复块损坏或口令错误') from exc
        restored = payload[4:]
        if len(restored) != 32:
            raise CredentialError('恢复块里的密钥长度不对')
        self.keystore.write(self.keystore.service, self.keystore.account, restored)
        self.keystore._cached = restored
        self._log('info', '主密钥已从恢复块写回本机钥匙串')

    # ---------------------------------------------------------------- 自检
    def selftest(self) -> dict:
        info = self.keystore.describe()
        try:
            probe = os.urandom(24)
            _current_label.set('selftest')
            ok = self.unprotect(self.protect(probe)) == probe
            info['crypto'] = 'ok' if ok else 'FAIL'
        except Exception as exc:  # noqa: BLE001
            info['crypto'] = f'FAIL {type(exc).__name__}: {exc}'
        return info


# ---------------------------------------------------------------- 上游接线
def install(secure_store_module, backend: CredentialBackend) -> CredentialBackend:
    """把后端注册进上游 secure_store，并给读写入口套上「当前文件」标签。

    只覆盖函数对象，不改上游文件内容；上游自身的 `MAGIC = b'VDS1'` 前缀规则保持不变，
    因此同一份数据在 Windows 与 macOS 之间的文件格式约定仍然一致。
    """
    ss = secure_store_module
    ss.set_backend(backend.protect, backend.unprotect)

    _write, _read = ss.write, ss.read

    def write(path, data):
        token = _current_label.set(path)
        try:
            return _write(path, data)
        finally:
            _current_label.reset(token)

    def read(path):
        token = _current_label.set(path)
        try:
            return _read(path)
        finally:
            _current_label.reset(token)

    ss.write, ss.read = write, read
    # write_json / read_json 在上游内部直接调 write/read 的名字，替换模块属性即可生效
    return backend
