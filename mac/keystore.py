"""macOS 主密钥托管（keystore）。

为什么要有这个文件
------------------
上游 `app/secure_store.py` 只在 Windows 上用 DPAPI、安卓上用 Keystore；macOS 落到
`if os.name != 'nt': return data` 这一行——**凭据明文写盘**。
现有的 mac 移植（tgzihg/link-downloader-macos）用 `/usr/bin/security` 命令行补了钥匙串，
思路对，但踩了三个坑：

1. 密钥作为命令行参数传给 `add-generic-password -w <密钥>`。同一 uid 下的任意进程都能通过
   `sysctl KERN_PROC_ARGV` 在写入那一瞬间读到密钥。实测 `security` 没有从 stdin 读口令的选项
   （`-w` 不带值时要求 tty 交互输入两次，管道喂单次值会报 "passwords don't match"），
   所以只要走 CLI，这个泄露面就消不掉。本文件的 native 后端用 ctypes 直调
   `SecKeychainAddGenericPassword`，密钥留在进程内存，永不进 argv。
2. 把 `find-generic-password` 的返回码 44 当成「条目不存在」的唯一信号。钥匙串被锁、用户点了
   「拒绝访问」、条目存在但值为空时，都会得到别的信号；把它们统一当「不存在」会导致新建密钥，
   于是用户已保存的网盘 / B 站登录信息永久解不开，且界面只会显示成「登录信息为空」。
   本文件把结果分成三态：ABSENT（真不存在，可创建）、UNAVAILABLE（存在但读不出，必须报警而不是重建）、
   CORRUPT（读出来但格式非法，绝不覆盖）。
3. 钥匙串一旦不可用就抛异常，没有任何兜底：新装的用户如果拒了一次授权，就永远卡在「无法读取密钥」上。
   本文件按 native → cli → 0600 文件密钥 三级降级，并在最后一级明确标注「本机凭据未受钥匙串保护」。

后端选择：`Keystore(service=..., account=...)`，默认 native；`LDM_KEYSTORE=file` 可强制文件后端。
"""
from __future__ import annotations

import ctypes
import os
import subprocess
import threading
from ctypes import POINTER, byref, c_char_p, c_uint32, c_void_p

SERVICE_DEFAULT = 'com.mizar.linkdownloader.mac'
ACCOUNT_DEFAULT = 'local-credentials-v1'

ABSENT = 'absent'              # 条目不存在，可以创建
AVAILABLE = 'available'        # 条目存在且能读出合法密钥
UNAVAILABLE = 'unavailable'    # 条目存在但读不出来（被拒 / 钥匙串锁了）——绝不能重建
CORRUPT = 'corrupt'            # 读出来了但不是合法密钥——绝不覆盖

errSecItemNotFound = -25300
errSecInteractionNotAllowed = -25308
errSecAuthFailed = -25293
errSecNoDefaultKeychain = -25307


class KeyStoreError(RuntimeError):
    """密钥库故障。带 state 字段说明是哪一态。"""

    def __init__(self, message: str, state: str = UNAVAILABLE):
        super().__init__(message)
        self.state = state


def _load_frameworks():
    """返回 (Security, libc.free, CFRelease)。

    两条释放规则不能混：`SecKeychainFindGenericPassword` 给出的 passwordData 是 malloc 出来的裸内存，
    要 `free()`；而 itemRef 是 CoreFoundation 对象，要 `CFRelease()`。用错会直接段错误。
    """
    sec = ctypes.CDLL('/System/Library/Frameworks/Security.framework/Security')
    libc = ctypes.CDLL('/usr/lib/libSystem.B.dylib')
    cf = ctypes.CDLL('/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation')
    cf.CFRelease.argtypes = [c_void_p]
    cf.CFRelease.restype = None
    libc.free.argtypes = [c_void_p]
    libc.free.restype = None
    sec.SecKeychainCopyDefault.argtypes = [POINTER(c_void_p)]
    sec.SecKeychainCopyDefault.restype = ctypes.c_int32
    sec.SecKeychainAddGenericPassword.argtypes = [
        c_void_p, c_uint32, c_char_p, c_uint32, c_char_p, c_uint32, c_void_p, POINTER(c_void_p)]
    sec.SecKeychainAddGenericPassword.restype = ctypes.c_int32
    sec.SecKeychainFindGenericPassword.argtypes = [
        c_void_p, c_uint32, c_char_p, c_uint32, c_char_p,
        POINTER(c_uint32), POINTER(c_void_p), POINTER(c_void_p)]
    sec.SecKeychainFindGenericPassword.restype = ctypes.c_int32
    sec.SecKeychainItemModifyAttributesAndData.argtypes = [c_void_p, c_void_p, c_uint32, c_void_p]
    sec.SecKeychainItemModifyAttributesAndData.restype = ctypes.c_int32
    sec.SecKeychainItemDelete.argtypes = [c_void_p]
    sec.SecKeychainItemDelete.restype = ctypes.c_int32
    sec.SecKeychainCreate.argtypes = [c_char_p, c_uint32, c_void_p, c_uint32, c_void_p, POINTER(c_void_p)]
    sec.SecKeychainCreate.restype = ctypes.c_int32
    sec.SecKeychainOpen.argtypes = [c_char_p, POINTER(c_void_p)]
    sec.SecKeychainOpen.restype = ctypes.c_int32
    sec.SecKeychainUnlock.argtypes = [c_void_p, c_uint32, c_void_p, ctypes.c_bool]
    sec.SecKeychainUnlock.restype = ctypes.c_int32
    return sec, libc.free, cf.CFRelease


class NativeBackend:
    """ctypes 直调 Security.framework：密钥只经内存，不进 argv / 管道 / 磁盘（钥匙串自身除外）。

    实测（自建临时钥匙串，全程 status=0）：Create → Unlock → AddGenericPassword 写入 32 字节二进制
    密钥 → FindGenericPassword 原样读回；查不存在的 service 返回 -25300。整条链路不启动任何子进程，
    所以没有任何一处密钥出现在命令行参数里——这是 `/usr/bin/security` 那条路做不到的。

    keychain_path 指到自建钥匙串时可绕开 login 钥匙串：测试与隔离模式靠它，不会弹授权框。
    """

    name = 'native'

    def __init__(self, keychain_path: str | None = None, passphrase: bytes = b''):
        self._sec, self._free, self._cfrelease = _load_frameworks()
        self._default = c_void_p()
        if keychain_path:
            status = self._sec.SecKeychainOpen(keychain_path.encode(), byref(self._default))
            if status or not self._default:
                raise KeyStoreError(f'SecKeychainOpen({keychain_path}) 失败 status={status}', UNAVAILABLE)
            status = self._sec.SecKeychainUnlock(self._default, len(passphrase), passphrase or None, True)
            if status:
                raise KeyStoreError(f'SecKeychainUnlock 失败 status={status}', UNAVAILABLE)
            return
        status = self._sec.SecKeychainCopyDefault(byref(self._default))
        if status:
            raise KeyStoreError(f'SecKeychainCopyDefault 失败 status={status}', UNAVAILABLE)

    @staticmethod
    def create_keychain(path: str, passphrase: bytes = b'') -> None:
        sec, _free, cfree = _load_frameworks()
        handle = c_void_p()
        status = sec.SecKeychainCreate(path.encode(), len(passphrase), passphrase or None, 0, None,
                                       byref(handle))
        if handle:
            cfree(handle)
        if status:
            raise KeyStoreError(f'SecKeychainCreate 失败 status={status}', UNAVAILABLE)

    def _find(self, service: str, account: str):
        length, data, item = c_uint32(0), c_void_p(), c_void_p()
        status = self._sec.SecKeychainFindGenericPassword(
            self._default, len(service), service.encode(), len(account), account.encode(),
            byref(length), byref(data), byref(item))
        return status, length.value, data, item

    @staticmethod
    def _release(data, item, free, cfrelease):
        if data:
            free(data)          # passwordData 是 malloc 裸内存
        if item:
            cfrelease(item)     # itemRef 是 CF 对象，不能 free

    def read(self, service: str, account: str) -> tuple[str, bytes | None]:
        status, length, data, item = self._find(service, account)
        if status == errSecItemNotFound:
            return ABSENT, None
        if status:
            # 钥匙串被锁、授权被拒、别的异常：一律按「存在但读不出」处理，交给上层决定，绝不重建
            return UNAVAILABLE, None
        try:
            raw = ctypes.string_at(data, length) if data else b''
        finally:
            # data 已被 string_at 复制走；item 若存在也要放掉（这里 data 传 None 避免二次释放）
            self._release(None, item, self._free, self._cfrelease)
            if data:
                self._free(data)
        return (AVAILABLE if _looks_like_key(raw) else CORRUPT), (raw or None)

    def write(self, service: str, account: str, value: bytes) -> None:
        state, _ = self.read(service, account)
        if state in (UNAVAILABLE, CORRUPT):
            # 绝不在读不出来的时候覆盖：覆盖了就再也解不开旧数据
            raise KeyStoreError('钥匙串里已有一条同类记录但读不出来，为保护旧数据拒绝写入', state)
        buf = ctypes.create_string_buffer(value, len(value))
        if state == ABSENT:
            item = c_void_p()
            status = self._sec.SecKeychainAddGenericPassword(
                self._default, len(service), service.encode(), len(account), account.encode(),
                len(value), buf, byref(item))
            if item:
                self._cfrelease(item)
            if status:
                raise KeyStoreError(f'SecKeychainAddGenericPassword 失败 status={status}', UNAVAILABLE)
            return
        status, _l, data, existing = self._find(service, account)
        try:
            if status or not existing:
                raise KeyStoreError('更新钥匙串记录时找不到原记录', UNAVAILABLE)
            status = self._sec.SecKeychainItemModifyAttributesAndData(
                existing, None, len(value), ctypes.cast(buf, c_void_p))
            if status:
                raise KeyStoreError(f'SecKeychainItemModifyAttributesAndData 失败 status={status}', UNAVAILABLE)
        finally:
            self._release(data, existing, self._free, self._cfrelease)

    def delete(self, service: str, account: str) -> bool:
        status, _l, data, item = self._find(service, account)
        try:
            if status or not item:
                return False
            return self._sec.SecKeychainItemDelete(item) == 0
        finally:
            self._release(data, item, self._free, self._cfrelease)


class CliBackend:
    """`/usr/bin/security` 兜底。已知缺陷：写入时密钥出现在 argv 里（见模块文档）。"""

    name = 'cli'

    def __init__(self, warn: bool = True):
        self.warn = warn

    def _find(self, service: str, account: str, with_password: bool):
        cmd = ['/usr/bin/security', 'find-generic-password', '-s', service, '-a', account]
        if with_password:
            cmd.append('-w')
        return subprocess.run(cmd, capture_output=True, text=True, timeout=30)

    def read(self, service: str, account: str) -> tuple[str, bytes | None]:
        meta = self._find(service, account, False)      # 先只读元数据：能区分「不存在」与「存在但读不出」
        if meta.returncode != 0:
            return ABSENT, None
        got = self._find(service, account, True)
        if got.returncode != 0:
            return UNAVAILABLE, None
        text = got.stdout.strip()
        return (AVAILABLE if _looks_like_key(_decode(text)) else CORRUPT), (_decode(text) or None)

    def write(self, service: str, account: str, value: bytes) -> None:
        state, _ = self.read(service, account)
        if state in (UNAVAILABLE, CORRUPT):
            raise KeyStoreError('钥匙串里已有一条同类记录但读不出来，为保护旧数据拒绝写入', state)
        cmd = ['/usr/bin/security', 'add-generic-password', '-U', '-s', service, '-a', account,
               '-w', _decode(value)]
        done = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
        if done.returncode:
            raise KeyStoreError(f'security add-generic-password 失败 rc={done.returncode}: {done.stderr.strip()[:160]}',
                                UNAVAILABLE)

    def delete(self, service: str, account: str) -> bool:
        done = subprocess.run(['/usr/bin/security', 'delete-generic-password', '-s', service, '-a', account],
                              capture_output=True, timeout=30)
        return done.returncode == 0


class FileBackend:
    """最后一级：0600 私钥文件 + 目录 0700。不做任何保护承诺，只是让程序能继续用。"""

    name = 'file'
    warning = 'macOS 钥匙串不可用，本机登录信息改用文件密钥保护（同机用户可读）'

    def __init__(self, path: str):
        self.path = path

    def read(self, service: str, account: str) -> tuple[str, bytes | None]:
        try:
            raw = open(self.path, 'rb').read()
        except FileNotFoundError:
            return ABSENT, None
        except OSError:
            return UNAVAILABLE, None
        return (AVAILABLE if _looks_like_key(raw) else CORRUPT), (raw or None)

    def write(self, service: str, account: str, value: bytes) -> None:
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        fd = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            os.write(fd, value)
        finally:
            os.close(fd)
        os.chmod(self.path, 0o600)

    def delete(self, service: str, account: str) -> bool:
        try:
            os.remove(self.path)
            return True
        except OSError:
            return False


def _decode(text) -> bytes:
    if isinstance(text, bytes):
        return text
    try:
        return bytes.fromhex(text)
    except ValueError:
        return text.encode('utf-8', 'ignore')


def _looks_like_key(raw) -> bool:
    if raw is None:
        return False
    if isinstance(raw, str):
        raw = raw.encode('utf-8', 'ignore')
    if len(raw) == 64 and all(c in b'0123456789abcdefABCDEF' for c in raw):
        try:
            return len(bytes.fromhex(raw.decode())) == 32
        except ValueError:
            return False
    return len(raw) == 32


class KeyStore:
    """拿主密钥：native → cli → file 逐级降级。返回的 key 永远是 32 字节。"""

    def __init__(self, service: str = SERVICE_DEFAULT, account: str = ACCOUNT_DEFAULT,
                 data_dir: str | None = None, backends=None, log=None, keychain_path: str | None = None):
        self.service, self.account = service, account
        self._log = log or (lambda level, msg: None)
        self._data_dir = data_dir or os.path.expanduser('~/Library/Application Support/VideoDownloader')
        self.keychain_path = keychain_path or os.environ.get('LDM_KEYCHAIN') or None
        self._backends = backends
        self._lock = threading.Lock()
        self._cached: bytes | None = None
        self.state = 'idle'
        self.active = None

    def _chain(self):
        if self._backends is not None:
            return self._backends
        want = os.environ.get('LDM_KEYSTORE', 'auto').strip().lower()
        out = []
        if want in ('auto', 'file'):
            out.append(FileBackend(os.path.join(self._data_dir, '.keystore.fallback')))
        if want in ('auto', 'native'):
            try:
                out.insert(0, NativeBackend(self.keychain_path))
            except (OSError, KeyStoreError) as exc:
                self._log('warn', f'macOS 钥匙串原生接口不可用，改用命令行方式：{exc}')
                if want == 'auto':
                    out.insert(0, CliBackend())
        elif want == 'cli':
            out.insert(0, CliBackend())
        if not out:
            out.append(CliBackend())
            out.append(FileBackend(os.path.join(self._data_dir, '.keystore.fallback')))
        self._backends = out
        return out

    def key(self) -> bytes:
        with self._lock:
            if self._cached:
                return self._cached
            for be in self._chain():
                try:
                    state, raw = be.read(self.service, self.account)
                except Exception as exc:  # noqa: BLE001 单个后端坏掉不算致命，继续降级
                    self._log('warn', f'{be.name} 后端读取失败：{type(exc).__name__}: {exc}')
                    continue
                if state == AVAILABLE:
                    self._cached = raw if len(raw) == 32 else bytes.fromhex(raw.decode())[:32]
                    self.active, self.state = be.name, 'ok'
                    return self._cached
                if state == UNAVAILABLE:
                    self._log('error', f'{be.name} 后端：钥匙串里有记录但读不出来（可能被锁或授权被拒）。'
                                       f'不会新建密钥去覆盖它，否则已保存的登录信息会永久解不开。')
                    continue
                if state == CORRUPT:
                    self._log('error', f'{be.name} 后端：记录内容不是合法密钥，拒绝覆盖')
                    continue
                # ABSENT → 在该后端创建
                fresh = os.urandom(32)
                try:
                    be.write(self.service, self.account, fresh)
                except Exception as exc:  # noqa: BLE001
                    self._log('warn', f'{be.name} 后端无法写入：{exc}')
                    continue
                self._cached = fresh
                self.active, self.state = be.name, 'ok' if be.name != 'file' else 'degraded'
                if be.name == 'file':
                    self._log('warn', FileBackend.warning)
                return fresh
            raise KeyStoreError('所有密钥后端都不可用：无法取得本机凭据加密密钥', UNAVAILABLE)

    def describe(self) -> dict:
        return {'backend': self.active, 'state': self.state,
                'argv_safe': self.active == 'native',
                'service': self.service, 'account': self.account}
