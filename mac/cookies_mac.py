"""macOS 浏览器 Cookie 读取（overlay 层，不依赖也不修改 vendor）。

对齐上游 app/browser.py 的对外契约
-----------------------------------
上游在 Windows 上走「启动浏览器 + 调试端口 + CDP Storage.getCookies」，本模块在 macOS 上直接读
浏览器自己的 Cookie 数据库并自己解密，但**交出的数据形状与 CDP 一致**：

    read_cookies(name='') -> list[dict]
        每条：name / value / domain / path / expires / secure / httpOnly / session
              （附加 sameSite / sourceScheme / sourcePort，以及原始列放在 'chrome' 子字典）
    find_browser(name='') -> (可执行文件路径, 名字)；没装 -> (None, '')
    installed()            -> [(名字, 可执行文件路径)]
    available()            -> bool

字段对齐依据（vendor 侧只读，不改）：
- `app/site_login.py:149` `_to_cookie()` 只读 name / value / domain / path / expires / secure /
  httpOnly / session；expires 是数字秒、`session=True` 表示会话 cookie。
- `app/sniffer.py:498` 与 `app/login_check` 的域名筛选只读 domain / name / value。
- `app/browser.py:267` `Browser.cookies()` 返回 CDP 的 `Storage.getCookies` 原始 dict 列表。
所以那 8 个字段是硬契约，其余是上游会忽略的附加信息。

加密格式（macOS Chrome 系：Chrome / Edge / Brave / Arc / Chromium）
-----------------------------------------------------------------
1. Keychain 取口令：`/usr/bin/security find-generic-password -s <service> -a <account> -w`。
   口令只从子进程 stdout 读，绝不进 argv、绝不写日志、绝不 print。
2. `key = PBKDF2-HMAC(口令, salt, iterations, 16)`。文档上的 macOS 参数是 (b'peanuts', 1003, sha1)；
   本机实测 Chrome 159.0.8154.110 与 Edge 的 v10 密文用的是 **b'saltysalt'**（1003 轮、sha1、16 字节），
   所以 `KEY_CANDIDATES` 两组都试，用「样本能解开 + 填充合法 + 明文可读」当判据挑一组，实际用了哪组
   写进 `get_last_stats()['key']`。一个候选都不通过 → 整体报「口令对不上 / 参数变了」，不硬解。
3. 密文以 3 字节 ASCII `v10` 开头；去掉前缀后是 AES-128-CBC，IV = b' ' * 16，PKCS#7 填充。
4. 明文 = 32 字节域名校验头 + cookie 值。头是 cookie 域名（host_key / 去点 / 主域名等候选）的
   SHA256：对得上就精确裁 32 字节（`domain_check='verified'`）；对不上但头明显是二进制摘要、后面
   可读时照裁（`'stripped'`）；整段可读时按旧版无头处理（`'none'`）。本机 Chrome 272 条、Edge
   1210 条全部是 `verified`。都不像 → 报「格式不认识」，不返回垃圾。
5. 前缀不是 `v10`（例如 `v20` / App-Bound Encryption）→ 该条跳过并按前缀计数报 unsupported。

只读约束：数据库一律只读打开，三级降级 —— `mode=ro` → 复制一份到 `tempfile.mkdtemp()` 读副本 →
`mode=ro&immutable=1`。复制排在 immutable 前面：`immutable=1` 不读 WAL，可能少掉浏览器还没落盘的
最新 cookie；浏览器在跑时本机实际走的是「复制」这一级（`get_last_stats()['opened']`）。临时副本读完
立即删除，对浏览器目录不写、不删、不改。
"""
from __future__ import annotations

import hashlib
import os
import shutil
import sqlite3
import subprocess
import tempfile
import urllib.parse

__all__ = [
    'get_last_error', 'get_last_stats', 'detect_browsers', 'detect_profiles', 'installed',
    'find_browser', 'available', 'get_keychain_password', 'derive_key', 'encrypt_v10',
    'select_key', 'read_profile_cookies', 'read_cookies',
]

SECURITY_BIN = '/usr/bin/security'
KEY_LEN = 16
IV = b' ' * 16
PREFIX = b'v10'
DOMAIN_CHECK_LEN = 32
CHROME_EPOCH_DELTA = 11644473600          # 1601-01-01 → 1970-01-01 的秒差
FORMAT_CHANGED = 'Cookie 加密格式不认识（版本变了，需要重新核对格式）'
# PBKDF2 参数：文档上的 macOS Chrome 是 (b'peanuts', 1003, sha1, 16)。本机实测（Chrome 159.0.8154.110
# 的 60 条 + Edge 的 60 条 v10 密文，用各自 Keychain 口令）：b'peanuts' 一组都解不出，b'saltysalt'
# 60/60 通过 PKCS#7。所以按候选逐个试、拿「解得开且明文可读」当判据，实际用了哪组写进 stats。
PBKDF2_SALT = b'peanuts'
PBKDF2_ROUNDS = 1003
KEY_CANDIDATES = (
    (PBKDF2_SALT, PBKDF2_ROUNDS, 'sha1', KEY_LEN),
    (b'saltysalt', PBKDF2_ROUNDS, 'sha1', KEY_LEN),
)
# 第一次访问 Keychain 会弹系统授权框，要等人点「允许」；超时可用环境变量覆盖
KEYCHAIN_TIMEOUT = float(os.environ.get('LD_MAC_KEYCHAIN_TIMEOUT', '60'))
_BUSY_MS = 0                              # 浏览器在跑：宁可马上失败，也别卡住上层
_APP_SUPPORT = os.path.expanduser('~/Library/Application Support')

# 名字, 候选用户数据目录（相对 ~/Library/Application Support，按顺序试）, Keychain service,
# Keychain account, .app 名字, 可执行文件名。
# Edge 的账号名本机实测是 "Microsoft Edge"（不是 "Edge"）；查不到时 get_keychain_password 会
# 再按 service 单查一次。
SPECS = (
    ('Chrome', ('Google/Chrome',), 'Chrome Safe Storage', 'Chrome', 'Google Chrome', 'Google Chrome'),
    ('Edge', ('Microsoft Edge',), 'Microsoft Edge Safe Storage', 'Microsoft Edge',
     'Microsoft Edge', 'Microsoft Edge'),
    ('Brave', ('BraveSoftware/Brave-Browser',), 'Brave Safe Storage', 'Brave', 'Brave Browser', 'Brave Browser'),
    # Arc 的 profile 可能在 Arc/User Data 或直接在 Arc 下；Keychain 复用 Chrome 的那条口令
    ('Arc', ('Arc/User Data', 'Arc'), 'Chrome Safe Storage', 'Chrome', 'Arc', 'Arc'),
    ('Chromium', ('Chromium',), 'Chromium Safe Storage', 'Chromium', 'Chromium', 'Chromium'),
)

last_error = ''
_last_stats: dict = {}


class UnsupportedPrefix(ValueError):
    """Cookie 值的加密前缀不是 v10：新版换了格式，不能猜。"""

    def __init__(self, prefix: bytes):
        self.prefix = bytes(prefix or b'')
        shown = self.prefix.decode('latin1', 'replace') or '空'
        super().__init__(f'{FORMAT_CHANGED}：加密前缀 {shown!r}，本模块只支持 v10')


# ---------------------------------------------------------------- 失败原因 / 计数
def get_last_error() -> str:
    """最近一次读取的失败原因（中文）；全成功时是空串。"""
    return last_error


def get_last_stats() -> dict:
    """最近一次读取的计数：total / returned / undecryptable / unsupported / opened / database。"""
    return dict(_last_stats)


def _set_error(text: str) -> None:
    global last_error
    last_error = text


def _set_stats(**kw) -> None:
    _last_stats.clear()
    _last_stats.update(kw)


# ---------------------------------------------------------------- 找浏览器 / profile
def _spec(name: str):
    key = (name or '').strip().lower()
    for spec in SPECS:
        if spec[0].lower() == key or spec[4].lower() == key:
            return spec
    return None


def _user_data_dir(name: str) -> str:
    """浏览器自己的用户数据目录；本机没有返回空串。"""
    spec = _spec(name)
    if not spec:
        return ''
    for rel in spec[1]:
        p = os.path.join(_APP_SUPPORT, rel)
        if os.path.isdir(p):
            return p
    return ''


def detect_browsers() -> list[tuple[str, str]]:
    """本机可用的 Chromium 系浏览器：[(名字, 用户数据目录)]，覆盖 Chrome / Edge / Brave / Arc。"""
    out = []
    for spec in SPECS:
        d = _user_data_dir(spec[0])
        if d:
            out.append((spec[0], d))
    return out


def detect_profiles(user_data_dir: str) -> list[str]:
    """用户数据目录下带 Cookies 数据库的 profile 名（Default / Profile 1 …）。"""
    out = []
    try:
        entries = sorted(os.listdir(user_data_dir))
    except OSError:
        return out
    for e in entries:
        if e in ('System Profile', 'Guest Profile'):
            continue
        if os.path.isfile(os.path.join(user_data_dir, e, 'Cookies')):
            out.append(e)
    return out


def installed() -> list[tuple[str, str]]:
    """装了哪些：[(名字, 可执行文件路径)]，找 /Applications 与 ~/Applications。"""
    out = []
    for spec in SPECS:
        for root in ('/Applications', os.path.expanduser('~/Applications')):
            p = os.path.join(root, f'{spec[4]}.app', 'Contents', 'MacOS', spec[5])
            if os.path.isfile(p):
                out.append((spec[0], p))
                break
    return out


def find_browser(name: str = '') -> tuple[str | None, str]:
    """与上游 `app.browser.find_browser()` 同形状：返回 (可执行文件路径, 名字)，没装 (None, '')。"""
    have = installed()
    spec = _spec(name)
    if spec:
        return next(((p, n) for n, p in have if n == spec[0]), (None, ''))
    return (have[0][1], have[0][0]) if have else (None, '')


def available() -> bool:
    """这台机器上能不能读到浏览器 Cookie（有浏览器且有用户数据目录）。"""
    return bool(detect_browsers())


# ---------------------------------------------------------------- Keychain 口令
def get_keychain_password(service: str, account: str | None = None) -> str:
    """从 Keychain 取浏览器的加密口令。

    service / account 是公开的服务名与账号名，允许出现在 argv；口令只从子进程 stdout 读，
    不进 argv、不进日志、不 print。account 查不到时重试一次（只按 service 查），这是唯一一次
    重试——用户在系统授权框点「拒绝」不会再问第二遍。
    """
    attempts = [[SECURITY_BIN, 'find-generic-password', '-s', service, '-a', account, '-w'],
                [SECURITY_BIN, 'find-generic-password', '-s', service, '-w']] if account else \
               [[SECURITY_BIN, 'find-generic-password', '-s', service, '-w']]
    err = ''
    for args in attempts:
        try:
            r = subprocess.run(args, capture_output=True, timeout=KEYCHAIN_TIMEOUT)
        except subprocess.TimeoutExpired:
            raise RuntimeError('Keychain 授权超时（系统授权框没人点，或被系统拦住）') from None
        except OSError as e:
            raise RuntimeError(f'Keychain 命令跑不起来：{type(e).__name__}') from None
        if r.returncode == 0:
            return (r.stdout or b'').rstrip(b'\r\n').decode('utf-8', 'surrogateescape')
        err = (r.stderr or b'').decode('utf-8', 'replace').strip()[:200]
    if 'could not be found' in err or 'cannot find' in err.lower():
        raise RuntimeError(f'Keychain 里没有服务名为 "{service}" 的口令（{err}）')
    raise RuntimeError(f'Keychain 取口令失败：{err or "系统拒绝访问（授权框点了拒绝，或没有权限）"}')


# ---------------------------------------------------------------- AES-128-CBC
def _aes_new(key: bytes):
    """AES-128-CBC(IV=16 空格) 的加解密句柄：优先 pycryptodomex（本项目 .venv 已有），退 cryptography。"""
    if len(key) != KEY_LEN:
        raise ValueError(f'AES-128 密钥必须是 {KEY_LEN} 字节，拿到 {len(key)} 字节')
    try:
        from Cryptodome.Cipher import AES
        return AES.new(key, AES.MODE_CBC, IV)
    except ImportError:
        pass
    try:
        from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
    except ImportError:
        raise RuntimeError('没有可用的 AES 库：需要在 .venv 里装 pycryptodomex 或 cryptography') from None

    class _Ctx:
        def __init__(self):
            algo, mode = algorithms.AES(key), modes.CBC(IV)
            self._d = Cipher(algo, mode).decryptor()
            self._e = Cipher(algo, mode).encryptor()

        def decrypt(self, data: bytes) -> bytes:
            return self._d.update(data) + self._d.finalize()

        def encrypt(self, data: bytes) -> bytes:
            return self._e.update(data) + self._e.finalize()

    return _Ctx()


def derive_key(password: str | bytes, salt: bytes = PBKDF2_SALT, iterations: int = PBKDF2_ROUNDS,
               digest: str = 'sha1', key_len: int = KEY_LEN) -> bytes:
    """Keychain 口令 → AES 密钥：PBKDF2-HMAC(口令, salt, iterations, key_len)。

    默认参数是文档上的 macOS Chrome 组合 (b'peanuts', 1003, sha1, 16)；本机实测有版本用
    b'saltysalt'（见 `KEY_CANDIDATES` 的注释），所以参数可传，实际用哪组由 `select_key` 判定。
    """
    raw = password.encode('utf-8', 'surrogateescape') if isinstance(password, str) else bytes(password)
    return hashlib.pbkdf2_hmac(digest, raw, salt, iterations, key_len)


def _pkcs7_pad(data: bytes) -> bytes:
    n = 16 - (len(data) % 16)
    return data + bytes([n]) * n


def _pkcs7_unpad(data: bytes) -> bytes:
    if not data or len(data) % 16:
        raise ValueError('密文长度不是 16 的整数倍')
    n = data[-1]
    if not 1 <= n <= 16 or data[-n:] != bytes([n]) * n:
        raise ValueError('PKCS#7 填充不合法（Keychain 口令不对，或数据坏了）')
    return data[:-n]


def encrypt_v10(plaintext: bytes, key: bytes) -> bytes:
    """自检 / 测试用：按 Chrome macOS 的格式加密（`v10` + AES-128-CBC(IV=16 空格) + PKCS#7）。"""
    return PREFIX + _aes_new(key).encrypt(_pkcs7_pad(bytes(plaintext)))


def _decrypt_blob(blob: bytes, key: bytes) -> bytes:
    """去 `v10` 前缀 → AES-128-CBC 解密 → 去 PKCS#7 填充；返回还没裁头的明文。"""
    raw = bytes(blob)
    if len(raw) < len(PREFIX):
        raise ValueError('密文太短，不像 v10 结构')
    if raw[:3] != PREFIX:
        raise UnsupportedPrefix(raw[:3])
    body = raw[3:]
    if not body:
        raise ValueError('密文只有前缀，没有数据')
    return _pkcs7_unpad(_aes_new(key).decrypt(body))


# ---------------------------------------------------------------- 32 字节域名校验头
# Chrome 写的是 cookie 域名的 SHA256，但 host_key 的形态不止一种（带前导点 / 不带 / 分区键前缀），
# 所以先按候选逐个精确比对；比不中再用「头是不是二进制摘要」兜底判定有没有这个头。
_TWO_LEVEL = ('com.cn', 'net.cn', 'org.cn', 'gov.cn', 'edu.cn', 'co.uk', 'org.uk', 'ac.uk',
              'co.jp', 'ne.jp', 'or.jp', 'co.kr', 'com.br', 'com.au', 'net.au', 'org.au',
              'co.in', 'com.hk', 'com.tw', 'com.sg', 'co.nz', 'com.mx', 'co.za', 'com.tr',
              'com.ru', 'com.ua', 'com.ar', 'com.pl', 'co.il', 'com.sa')


def _main_domain(host: str) -> str:
    parts = (host or '').lower().strip('.').split('.')
    if len(parts) >= 3 and '.'.join(parts[-2:]) in _TWO_LEVEL:
        return '.'.join(parts[-3:])
    return '.'.join(parts[-2:]) if len(parts) >= 3 else (host or '').lower()


def _domain_candidates(host_key: str) -> list[str]:
    host = (host_key or '')
    for junk in ('https://', 'http://'):
        if host.startswith(junk):
            host = host[len(junk):]
    bare = host.lstrip('.')
    out, seen = [], set()
    for cand in (host, bare, _main_domain(bare), '.' + _main_domain(bare)):
        if cand and cand not in seen:
            seen.add(cand)
            out.append(cand)
    return out


def _printable(data: bytes) -> bool:
    return all(0x20 <= b < 0x7F for b in data)


def _strip_domain_check(plain: bytes, host_key: str) -> tuple[bytes, str]:
    """裁掉 32 字节域名校验头。返回 (cookie 值字节, 判定方式 verified|stripped|none)。"""
    if len(plain) >= DOMAIN_CHECK_LEN:
        digests = {hashlib.sha256(c.encode('utf-8', 'replace')).digest() for c in _domain_candidates(host_key)}
        if plain[:DOMAIN_CHECK_LEN] in digests:
            return plain[DOMAIN_CHECK_LEN:], 'verified'
    head = plain[:DOMAIN_CHECK_LEN]
    tail = plain[DOMAIN_CHECK_LEN:]
    if len(plain) >= DOMAIN_CHECK_LEN and not _printable(head) and _printable(tail):
        return tail, 'stripped'          # 头是二进制摘要、后面可读：新版带校验头的格式
    if _printable(plain):
        return plain, 'none'             # 整段可读：旧版没有校验头
    if len(plain) > DOMAIN_CHECK_LEN and _printable(tail):
        return tail, 'stripped'
    raise ValueError(f'{FORMAT_CHANGED}：明文既不匹配域名校验头，也不是可读文本')


def select_key(blobs: list[bytes], password: str | bytes) -> tuple[bytes, dict] | None:
    """从 `KEY_CANDIDATES` 里挑出能真正解开这批密文的密钥参数。

    判据不是「猜一个」：候选密钥必须把抽到的样本全部解开、PKCS#7 填充合法、且明文裁掉头之后
    是可读文本，才算通过（错的密钥大约 0.4% 概率蒙对一条，三条样本同时对几乎不可能）。
    blobs 是 `usable_blob()` 通过后的 v10 密文（取前 3 条当样本）；一个候选都不通过返回 None，
    上层据此报口令/格式问题，不会拿错钥硬解出垃圾。返回的第二个值是实际用的参数，进
    `get_last_stats()['key']`。
    """
    samples = [bytes(b) for b in blobs if usable_blob(b)][:3]
    if not samples:
        return None
    for salt, rounds, digest, klen in KEY_CANDIDATES:
        key = derive_key(password, salt, rounds, digest, klen)
        for blob in samples:
            try:
                _strip_domain_check(_decrypt_blob(blob, key), '')
            except (ValueError, TypeError):
                break
        else:
            shown = salt.decode('latin1', 'replace')
            return key, {'salt': shown, 'iterations': rounds, 'digest': digest, 'key_len': klen,
                         'probes': len(samples)}
    return None


def usable_blob(blob) -> bool:
    """密文结构上可用：v10 前缀 + 去掉前缀后是非空、16 整数倍的密文。"""
    raw = bytes(blob or b'')
    return raw[:3] == PREFIX and len(raw) >= 3 + 16 and (len(raw) - 3) % 16 == 0


# ---------------------------------------------------------------- 只读打开数据库
def _dsn(path: str, params: str = '') -> str:
    quoted = urllib.parse.quote(os.path.abspath(path), safe='/~@+-._')
    return f'file:{quoted}' + (f'?{params}' if params else '')


def _probe(con: sqlite3.Connection) -> None:
    """确认这份数据库里读得到 cookies 表（读不了就抛，让上层换下一种打开方式）。"""
    con.execute('select count(*) from cookies').fetchone()


def _open_ro(db_path: str) -> tuple[sqlite3.Connection, str, str | None]:
    """只读打开 Cookie 数据库。返回 (连接, 打开方式, 临时目录或 None)；对浏览器目录不写、不删。

    浏览器在跑时它的 Cookie 库是被锁着的，三级降级：
    1. `mode=ro`（超时 0，锁住就马上失败）——最正确：认 WAL / 日志，读得到最新写入。
    2. 复制一份到 `tempfile.mkdtemp()` 再读副本（连 -wal / -shm / -journal 一起复制，让 SQLite
       自己回放）——绕开锁，内容仍然是最新的。
    3. `mode=ro&immutable=1`——完全不加锁的最后手段：它**不读 WAL**，可能少掉浏览器还没落盘的
       最新 cookie，所以排在复制之后，而不是像常见做法那样排在最前。
    返回的打开方式会进 `get_last_stats()['opened']`，方便上层看出这次读的是不是可能偏旧。
    """
    errs = []

    def try_uri(params: str, how: str):
        try:
            con = sqlite3.connect(_dsn(db_path, params), timeout=_BUSY_MS / 1000.0)
        except sqlite3.Error as e:
            errs.append(f'{how}: {type(e).__name__}')
            return None
        try:
            _probe(con)
            return con, how, None
        except sqlite3.Error as e:
            con.close()
            errs.append(f'{how}: {type(e).__name__}')
            return None

    got = try_uri('mode=ro', 'ro')
    if got:
        return got
    tmp = tempfile.mkdtemp(prefix='ld-cookies-')
    try:
        for suffix in ('', '-wal', '-shm', '-journal'):
            src = db_path + suffix
            if os.path.isfile(src):
                shutil.copy2(src, os.path.join(tmp, os.path.basename(src)))
        copy = os.path.join(tmp, os.path.basename(db_path))
        # 副本在本次独有的临时目录里：以可写方式打开，让 SQLite 回放没落盘的日志；
        # 源文件自始至终只被读（上面 mode=ro 与下面的 immutable 都不写）。
        con = sqlite3.connect(copy, timeout=2.0)
        _probe(con)
        return con, 'copy', tmp
    except sqlite3.Error as e:
        errs.append(f'copy: {type(e).__name__}')
        shutil.rmtree(tmp, ignore_errors=True)
    got = try_uri('mode=ro&immutable=1', 'ro+immutable')
    if got:
        return got
    raise sqlite3.OperationalError('打不开 Cookie 数据库：' + '；'.join(errs) + f'（{db_path}）')


_COLUMNS = ('host_key', 'name', 'value', 'path', 'expires_utc', 'is_secure', 'is_httponly',
            'samesite', 'source_scheme', 'source_port', 'priority', 'top_frame_site_key',
            'creation_utc', 'has_expires')
_SAMESITE = {-1: '', 0: 'None', 1: 'Strict', 2: 'Lax', 3: 'Extended'}
_SOURCE_SCHEME = {0: 'Unset', 1: 'Secure', 2: 'NonSecure'}


def _int_or(value, default: int) -> int:
    """列值可能是 None / int / str：只有 None 才回落默认值（0 是合法枚举值，不能当假值）。"""
    if value is None:
        return default
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _domain_match(cookie_domain: str, domain: str) -> bool:
    """上游 `login_check.match()` 的语义：域名相等，或是它的子域。"""
    host = (cookie_domain or '').lower().lstrip('.')
    want = (domain or '').lower().lstrip('.')
    return bool(want) and (host == want or host.endswith('.' + want))


def _chrome_time_to_unix(expires_utc) -> tuple[float, bool]:
    """Chrome 的 expires_utc（1601-01-01 起微秒）→ (unix 秒, 是不是会话 cookie)。

    会话 cookie 给 -1 并置 session=True，与 CDP `Storage.getCookies` 一致：上游
    `site_login._to_cookie` 按「expires 是正数且不是 session」才当有过期时间用。
    """
    v = _int_or(expires_utc, 0)
    if v <= 0:
        return -1.0, True
    return v / 1_000_000.0 - CHROME_EPOCH_DELTA, False


# ---------------------------------------------------------------- 主入口
def read_profile_cookies(browser: str, profile: str = 'Default',
                         domains: list[str] | None = None, *,
                         user_data_dir: str | None = None,
                         keychain_service: str | None = None,
                         keychain_account: str | None = None,
                         keychain_password: str | bytes | None = None) -> list[dict]:
    """读某个浏览器某个 profile 的全部 Cookie，字段与上游 CDP 一致。

    browser：Chrome / Edge / Brave / Arc / Chromium（应用名也认，大小写随意）。
    profile：Default / Profile 1 …（用户数据目录下的子目录名）。
    domains：只留这些域名及其子域的 cookie；None / 空 = 全留。
    user_data_dir / keychain_service / keychain_account / keychain_password：给测试和特殊安装
    位置用的注入点，平时不填（按 browser 自动推）。
    失败返回空列表并把原因写进 last_error（读 `get_last_error()`）；本函数不往外抛异常。
    """
    global last_error
    last_error = ''
    _set_stats()
    spec = _spec(browser)
    data_dir = user_data_dir or _user_data_dir(browser)
    if not data_dir:
        if spec:
            _set_error(f'没有找到 {spec[0]} 的用户数据目录（浏览器没装，或从没运行过）')
        else:
            _set_error(f'不认识的浏览器：{browser!r}（支持 Chrome / Edge / Brave / Arc / Chromium）')
        return []
    root = os.path.realpath(data_dir)
    target = os.path.realpath(os.path.join(data_dir, profile or 'Default'))
    if not target.startswith(root + os.sep):
        _set_error(f'profile 目录越界：{profile!r} 不在 {data_dir} 里面')
        return []
    db_path = os.path.join(target, 'Cookies')
    if not os.path.isfile(db_path):
        _set_error(f'{browser} 的 {profile} 里没有 Cookies 数据库：{db_path}')
        return []
    service = keychain_service or (spec[2] if spec else '')
    account = keychain_account if keychain_account is not None else (spec[3] if spec else None)
    if not service and keychain_password is None:
        _set_error(f'{browser} 不知道去 Keychain 取哪条口令（需要 keychain_service 或 keychain_password）')
        return []
    if keychain_password is not None:
        password = keychain_password
    else:
        try:
            password = get_keychain_password(service, account)
        except (RuntimeError, OSError) as e:
            _set_error(f'{browser} 取 Keychain 口令失败：{e}')
            return []
    try:
        con, how, tmp = _open_ro(db_path)
    except sqlite3.Error as e:
        _set_error(f'{browser} 打开 Cookie 数据库失败：{e}')
        return []

    cookies: list[dict] = []
    stats = {'total': 0, 'returned': 0, 'undecryptable': 0, 'unsupported': {},
             'domain_check': {'verified': 0, 'stripped': 0, 'none': 0},
             'domain_check_unverified': 0, 'opened': how, 'database': db_path}
    first_bad = ''
    try:
        have = {str(r[1]).lower() for r in con.execute('pragma table_info(cookies)').fetchall()}
        if not {'host_key', 'name'} <= have:
            _set_error(f'{browser} 的 cookies 表没有 host_key / name 列（表结构变了，需要重新核对格式）')
            _set_stats(**stats)
            return []
        enc_col = next((c for c in ('encrypted_value', 'value_encrypted') if c in have), None)
        want = [c for c in _COLUMNS if c in have]
        names = want + ([enc_col] if enc_col else [])
        cols = [f'"{c}"' for c in names]
        sql = f'select {", ".join(cols)} from cookies order by creation_utc'
        records = [dict(zip(names, row)) for row in con.execute(sql)]
        stats['total'] = len(records)
        # 密钥参数由实际密文判定（本机 Chrome/Edge 实测用 b'saltysalt'，文档上写 b'peanuts'）；
        # 判不出来就整体报错，不拿错的密钥硬解出垃圾
        blobs = [r[enc_col] for r in records if enc_col and r.get(enc_col)]
        usable = [b for b in blobs if usable_blob(b)]
        if blobs and not usable:
            _set_error(f'{browser} 的 Cookie 密文长度不合法（{len(blobs)} 条：数据坏了，或者格式已经不是 '
                       f'v10/AES-128-CBC，需要重新核对格式）')
            _set_stats(**stats)
            return []
        if usable:
            picked = select_key(usable, password)
            if picked is None:
                _set_error(f'{browser} 的 Cookie 解不开：Keychain 口令与这份数据库对不上，'
                           f'或加密参数已经变了（试过 ' + '、'.join(
                               f'{s.decode("latin1")}/{i}/{h}/{k}' for s, i, h, k in KEY_CANDIDATES) + '）')
                _set_stats(**stats)
                return []
            key, stats['key'] = picked
        del password
        for rec in records:
            host_key = str(rec.get('host_key') or '')
            enc = rec.get(enc_col) if enc_col else None
            how_head = 'none'
            try:
                if enc:
                    plain = _decrypt_blob(bytes(enc), key)
                    value_bytes, how_head = _strip_domain_check(plain, host_key)
                    stats['domain_check'][how_head] += 1
                    if how_head != 'verified':
                        stats['domain_check_unverified'] += 1
                    value = value_bytes.decode('utf-8', 'replace')
                elif rec.get('value'):
                    raw = rec['value']
                    value = bytes(raw).decode('utf-8', 'replace') if isinstance(raw, (bytes, bytearray)) else str(raw)
                else:
                    value = ''
            except UnsupportedPrefix as e:
                # 前缀不认识：只按前缀计数，收口处给汇总（哪个前缀、几条），不写 first_bad
                shown = e.prefix.decode('latin1', 'replace') or '空'
                stats['unsupported'][shown] = stats['unsupported'].get(shown, 0) + 1
                continue
            except (ValueError, TypeError) as e:
                stats['undecryptable'] += 1
                if not first_bad:
                    first_bad = f'{browser} 有 Cookie 解不开：{e}'
                continue
            expires, session = _chrome_time_to_unix(rec.get('expires_utc'))
            item = {
                'name': str(rec.get('name') or ''),
                'value': value,
                'domain': host_key,
                'path': str(rec.get('path') or '/'),
                'expires': expires,
                'session': session,
                'secure': bool(rec.get('is_secure')),
                'httpOnly': bool(rec.get('is_httponly')),
                'sourceScheme': _SOURCE_SCHEME.get(_int_or(rec.get('source_scheme'), 0), 'Unset'),
                'sourcePort': _int_or(rec.get('source_port'), 0),
                'chrome': {'browser': spec[0] if spec else browser, 'profile': profile,
                           'host_key': host_key, 'encrypted': bool(enc),
                           'domain_check': how_head,
                           'samesite_raw': _int_or(rec.get('samesite'), -1),
                           'priority_raw': _int_or(rec.get('priority'), 0),
                           'creation_utc': _int_or(rec.get('creation_utc'), 0)},
            }
            same = _SAMESITE.get(_int_or(rec.get('samesite'), -1), '')
            if same:
                item['sameSite'] = same
            cookies.append(item)

        wanted = [str(d) for d in (domains or []) if d]
        got = [c for c in cookies if any(_domain_match(c['domain'], d) for d in wanted)] if wanted else cookies
        notes = []
        if stats['unsupported']:
            notes.append(FORMAT_CHANGED + '：' + '，'.join(
                f'前缀 {k!r} 有 {v} 条被跳过' for k, v in stats['unsupported'].items()))
        if stats['undecryptable']:
            notes.append(first_bad or f'有 {stats["undecryptable"]} 条 Cookie 解不开（已跳过）')
        if notes:
            _set_error('；'.join(notes))
        stats['returned'] = len(got)
        _set_stats(**stats)
        return got
    except sqlite3.Error as e:
        _set_error(f'{browser} 读 cookies 表出错：{type(e).__name__}: {e}')
        _set_stats(**stats)
        return []
    finally:
        try:
            con.close()
        except sqlite3.Error as close_err:
            # 只读连接关不上只是浪费一个文件描述符，不能盖掉真正的失败原因
            del close_err
        if tmp:
            shutil.rmtree(tmp, ignore_errors=True)


def read_cookies(name: str = '', profile: str = 'Default',
                 domains: list[str] | None = None) -> list[dict]:
    """上游 `app.browser.read_cookies(name)` 的 macOS 版：给出该浏览器 profile 的全部 Cookie。

    语义差别要说清：上游读的是软件自己的独立配置目录（`browser.profile_dir()`，Cookie 由浏览器
    自己解密）；这里读的是用户浏览器自己的 profile（本模块自己解密）。上层想读「软件自己的」
    profile 时，把 `user_data_dir` 用 `read_profile_cookies(...)` 传进去就行。
    """
    have = find_browser(name)[1]
    if name and have != name:
        _set_error(f'没有安装 {name}')
        return []
    if not have and not name:
        _set_error('这台机器上没找到任何 Chromium 系浏览器')
        return []
    return read_profile_cookies(have or name, profile, domains)
