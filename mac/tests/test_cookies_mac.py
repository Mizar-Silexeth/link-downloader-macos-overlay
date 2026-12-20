"""mac/cookies_mac.py 的可证伪测试：不需要真实浏览器、不碰真实 Keychain。

做法：在 `tempfile.mkdtemp()` 里造一个假的浏览器目录（`<tmp>/Default/Cookies`），表名 `cookies`、
列名与顺序照本机真实 Chrome 的 cookies 表抄（`pragma table_info(cookies)` 的真实输出），用与实现
同一套算法（PBKDF2-HMAC-SHA1(b'peanuts',1003,16) + AES-128-CBC(IV=16 空格) + `v10` 前缀 + PKCS#7）
把已知明文加密成 blob 写进去，再把 `cookies_mac.get_keychain_password` 换成返回固定口令，断言解出来
的明文 / 域名 / 路径 / 过期时间与注入值逐项一致。

跑法（两种都行）：
    .venv/bin/python -m pytest mac/tests/test_cookies_mac.py -q
    .venv/bin/python mac/tests/test_cookies_mac.py
"""
from __future__ import annotations

import contextlib
import hashlib
import os
import shutil
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1].parent          # 项目根（mac/tests 往上两层）
sys.path.insert(0, str(ROOT / 'mac'))

import cookies_mac as cm                                    # noqa: E402

PASSWORD = 'not-a-real-keychain-secret-1234'
KEY = cm.derive_key(PASSWORD)
CREATION0 = 13350000000000000
EXPIRES_UNIX = 1_780_000_000
OTHER_UNIX = 1_770_000_000

# 列名/类型照本机真实 Chrome（Last Version 159.0.8154.110）的 cookies 表
SCHEMA = """
CREATE TABLE cookies (
    creation_utc INTEGER NOT NULL,
    host_key TEXT NOT NULL,
    top_frame_site_key TEXT NOT NULL DEFAULT '',
    name TEXT NOT NULL,
    value TEXT NOT NULL,
    encrypted_value BLOB NOT NULL DEFAULT X'',
    path TEXT NOT NULL,
    expires_utc INTEGER NOT NULL,
    is_secure INTEGER NOT NULL,
    is_httponly INTEGER NOT NULL,
    last_access_utc INTEGER NOT NULL,
    has_expires INTEGER NOT NULL DEFAULT 1,
    is_persistent INTEGER NOT NULL DEFAULT 1,
    priority INTEGER NOT NULL DEFAULT 1,
    samesite INTEGER NOT NULL DEFAULT -1,
    source_scheme INTEGER NOT NULL DEFAULT 0,
    source_port INTEGER NOT NULL DEFAULT -1,
    last_update_utc INTEGER NOT NULL DEFAULT 0,
    source_type INTEGER NOT NULL DEFAULT 0,
    has_cross_site_ancestor INTEGER NOT NULL DEFAULT 0
);
"""
_INSERT = """insert into cookies (creation_utc, host_key, name, value, encrypted_value, path,
    expires_utc, is_secure, is_httponly, last_access_utc, samesite, source_scheme, source_port)
    values (?,?,?,?,?,?,?,?,?,?,?,?,?)"""


def utc(unix: float) -> int:
    """unix 秒 → Chrome 的 expires_utc（1601 起微秒）。"""
    return int((unix + cm.CHROME_EPOCH_DELTA) * 1_000_000)


EXPIRES_UTC = utc(EXPIRES_UNIX)


def row(name: str, host_key: str, *, plaintext: bytes = b'', blob: bytes | None = None,
        plain_column: str = '', path: str = '/', expires_utc: int = EXPIRES_UTC,
        secure: int = 0, httponly: int = 0, samesite: int = 2, source_scheme: int = 1,
        source_port: int = 443, creation: int = CREATION0):
    """一行 cookie 记录：plaintext 会被加密成 v10 blob；blob 用于直接塞任意字节（坏前缀等）。"""
    enc = blob if blob is not None else (cm.encrypt_v10(plaintext, KEY) if plaintext else b'')
    return (creation, host_key, name, plain_column, enc, path, expires_utc, secure, httponly,
            creation, samesite, source_scheme, source_port)


@contextlib.contextmanager
def fake_browser(rows=(), profile: str = 'Default'):
    """临时目录里造一个浏览器用户数据目录，yield 用户数据目录；退出时整个删掉。"""
    tmp = tempfile.mkdtemp(prefix='ld-mac-test-')
    try:
        os.makedirs(os.path.join(tmp, profile), exist_ok=True)
        con = sqlite3.connect(os.path.join(tmp, profile, 'Cookies'))
        con.executescript(SCHEMA)
        rows = list(rows)
        if rows:
            con.executemany(_INSERT, rows)
        con.commit()
        con.close()
        yield tmp
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


@contextlib.contextmanager
def fake_keychain(password: str = PASSWORD, calls: list | None = None):
    """把 Keychain 取值函数换成返回固定口令（顺手记录被问的 service / account）。"""
    original = cm.get_keychain_password

    def fake(service, account=None):
        if calls is not None:
            calls.append((service, account))
        return password

    cm.get_keychain_password = fake
    try:
        yield
    finally:
        cm.get_keychain_password = original


@contextlib.contextmanager
def no_subprocess():
    """谁真的去跑 /usr/bin/security 就让测试立刻失败（保证用例不碰真 Keychain）。"""
    original = cm.subprocess.run

    def forbidden(args, **kw):
        raise AssertionError(f'测试里不该起真 Keychain 进程：{args}')
    cm.subprocess.run = forbidden
    try:
        yield
    finally:
        cm.subprocess.run = original


def read(data_dir, profile='Default', domains=None):
    """走真实调用路径（Keychain 由 fake_keychain 提供），只把用户数据目录指到临时目录。"""
    return cm.read_profile_cookies('Chrome', profile, domains, user_data_dir=data_dir)


# ---------------------------------------------------------------- 用例
def test_plain_cookie_roundtrip():
    """普通 cookie（旧版：明文直接是值、没有校验头）：逐项对上注入值。"""
    rows = [row('SID', '.example.com', plaintext=b'abcdef-123456', path='/app',
                secure=1, httponly=1, samesite=2, source_scheme=1, source_port=443)]
    with fake_browser(rows) as d, fake_keychain(), no_subprocess():
        got = read(d)
    assert len(got) == 1, got
    c = got[0]
    assert c['name'] == 'SID'
    assert c['value'] == 'abcdef-123456', c['value']
    assert c['domain'] == '.example.com'
    assert c['path'] == '/app'
    assert c['expires'] == float(EXPIRES_UNIX), c['expires']
    assert c['session'] is False
    assert c['secure'] is True and c['httpOnly'] is True
    assert c['sameSite'] == 'Lax'
    assert c['sourceScheme'] == 'Secure' and c['sourcePort'] == 443
    assert c['chrome']['domain_check'] == 'none'
    assert cm.get_last_error() == '', cm.get_last_error()
    assert cm.get_last_stats()['returned'] == 1


def test_cookie_with_verified_domain_check_header():
    """带 32 字节域名校验头（新版 Chrome）：头 = SHA256(域名)，裁掉后值必须完全对上。"""
    for host_key, domain in (('.example.com', 'example.com'), ('.bilibili.com', 'bilibili.com')):
        head = hashlib.sha256(domain.encode()).digest()
        rows = [row('SESSDATA', host_key, plaintext=head + b'token-XYZ-0001')]
        with fake_browser(rows) as d, fake_keychain(), no_subprocess():
            got = read(d)
        assert len(got) == 1, got
        assert got[0]['value'] == 'token-XYZ-0001', got[0]['value']
        assert got[0]['domain'] == host_key
        assert got[0]['chrome']['domain_check'] == 'verified'
        assert cm.get_last_stats()['domain_check_unverified'] == 0
        assert cm.get_last_error() == '', cm.get_last_error()


def test_cookie_with_main_domain_header_and_unverified_strip():
    """头是「主域名」的 SHA256（多级后缀）要能对上；对不上但头明显是二进制摘要时照裁。"""
    rows = [
        row('login_ticket', 'login.passport.example.co.uk',
            plaintext=hashlib.sha256(b'example.co.uk').digest() + b'uk-ticket-1'),
        row('other', '.example.com', plaintext=bytes(range(0x80, 0xA0)) + b'plain-tail-2'),
    ]
    with fake_browser(rows) as d, fake_keychain(), no_subprocess():
        got = read(d)
    by = {c['name']: c for c in got}
    assert set(by) == {'login_ticket', 'other'}, set(by)
    assert by['login_ticket']['value'] == 'uk-ticket-1'
    assert by['login_ticket']['chrome']['domain_check'] == 'verified'
    assert by['other']['value'] == 'plain-tail-2'
    assert by['other']['chrome']['domain_check'] == 'stripped'
    assert cm.get_last_stats()['domain_check_unverified'] == 1


def test_unknown_prefix_is_reported_not_guessed():
    """未知前缀（v20 / App-Bound）：不能变成垃圾值，要报「格式不认识」；同库的好数据照常返回。"""
    rows = [
        row('good', '.example.com', plaintext=b'good-value'),
        row('bad20', '.example.com', blob=b'v20' + bytes(range(32))),
        row('badzz', '.example.com', blob=b'zzz' + bytes(range(32))),
    ]
    with fake_browser(rows) as d, fake_keychain(), no_subprocess():
        got = read(d)
    assert [c['name'] for c in got] == ['good'], got
    assert got[0]['value'] == 'good-value'
    err = cm.get_last_error()
    assert '格式不认识' in err, err
    assert 'v20' in err and 'zzz' in err, err
    stats = cm.get_last_stats()
    assert stats['unsupported'] == {'v20': 1, 'zzz': 1}, stats
    assert stats['total'] == 3 and stats['returned'] == 1, stats      # 表里 3 条，只交出能解的 1 条


def test_empty_table_returns_empty_without_error():
    """空表：返回空列表，但不算失败（last_error 保持空）。"""
    with fake_browser([]) as d, fake_keychain(), no_subprocess():
        got = read(d)
    assert got == []
    assert cm.get_last_error() == '', cm.get_last_error()
    assert cm.get_last_stats()['total'] == 0


def test_session_cookie_and_expiry_conversion():
    """expires_utc=0 是会话 cookie（CDP：expires=-1、session=True）；有过期时间的换算精确对上。"""
    rows = [
        row('sess', '.example.com', plaintext=b'v-sess', expires_utc=0),
        row('fixed', '.example.com', plaintext=b'v-fixed', expires_utc=utc(OTHER_UNIX)),
    ]
    with fake_browser(rows) as d, fake_keychain(), no_subprocess():
        got = read(d)
    by = {c['name']: c for c in got}
    assert by['sess']['session'] is True and by['sess']['expires'] == -1.0
    assert by['fixed']['session'] is False
    assert by['fixed']['expires'] == float(OTHER_UNIX), by['fixed']['expires']


def test_domain_filter_matches_upstream_semantics():
    """domains 过滤按上游 login_check.match 语义：自身 + 子域，别的一律不要。"""
    rows = [
        row('a', '.example.com', plaintext=b'1'),
        row('b', 'cdn.example.com', plaintext=b'2'),
        row('c', '.notexample.com', plaintext=b'3'),
        row('d', '.example.com.evil.net', plaintext=b'4'),
    ]
    with fake_browser(rows) as d, fake_keychain(), no_subprocess():
        assert {c['name'] for c in read(d, domains=['example.com'])} == {'a', 'b'}
        assert {c['name'] for c in read(d, domains=['.notexample.com'])} == {'c'}
        assert {c['name'] for c in read(d, domains=['nomatch.example'])} == set()
        assert {c['name'] for c in read(d, domains=None)} == {'a', 'b', 'c', 'd'}


def test_plaintext_value_column_used_when_nothing_encrypted():
    """encrypted_value 空、value 列有明文时直接用 value（老数据 / 未加密的 cookie）。"""
    rows = [row('plaincol', '.example.com', plain_column='clear-text-value')]
    with fake_browser(rows) as d, fake_keychain(), no_subprocess():
        got = read(d)
    assert len(got) == 1 and got[0]['value'] == 'clear-text-value'
    assert got[0]['chrome']['encrypted'] is False


def test_wrong_password_reports_undecryptable():
    """Keychain 口令不对：不能返回垃圾，要说清「口令对不上」并返回空列表。"""
    rows = [row('SID', '.example.com', plaintext=b'abcdef')]
    with fake_browser(rows) as d, fake_keychain('the-wrong-secret'), no_subprocess():
        got = read(d)
    assert got == []
    err = cm.get_last_error()
    assert '解不开' in err and 'Keychain 口令' in err, err
    stats = cm.get_last_stats()
    assert 'key' not in stats, stats                    # 一个密钥候选都没通过
    assert stats['returned'] == 0


def test_key_derivation_candidates_including_saltysalt():
    """本机实测（Chrome 159 / Edge）的 v10 是 PBKDF2(saltysalt,1003,sha1,16)，不是文档里的 peanuts：
    两种派生都要能读出来，并在 stats 里如实记实际用了哪一组。放 4 条样本，让密钥判定不能靠运气。"""
    for salt in (b'peanuts', b'saltysalt'):
        key = cm.derive_key(PASSWORD, salt, 1003, 'sha1', 16)
        rows = []
        for i in range(4):
            host = f'e{i}.example.com'
            plain = hashlib.sha256(host.encode()).digest() + b'v-' + salt + str(i).encode()
            rows.append(row(f'k{i}', '.' + host, blob=cm.encrypt_v10(plain, key)))
        with fake_browser(rows) as d, fake_keychain(), no_subprocess():
            got = read(d)
        assert len(got) == 4, (salt, cm.get_last_error())
        assert got[0]['value'] == (b'v-' + salt + b'0').decode(), got[0]['value']
        st = cm.get_last_stats()
        assert st['key']['salt'] == salt.decode(), st
        assert st['key']['probes'] == 3, st                      # 抽 3 条当判据


def test_keychain_failure_returns_empty_with_reason_and_right_service():
    """Keychain 取不到：空列表 + 原因；问的 service / account 要和浏览器对得上。"""
    calls: list = []
    rows = [row('SID', '.example.com', plaintext=b'abcdef')]
    original = cm.get_keychain_password

    def boom(service, account=None):
        calls.append((service, account))
        raise RuntimeError('用户点了拒绝')

    cm.get_keychain_password = boom
    try:
        with fake_browser(rows) as d:
            got = read(d)
    finally:
        cm.get_keychain_password = original
    assert got == []
    assert 'Keychain' in cm.get_last_error() and '拒绝' in cm.get_last_error(), cm.get_last_error()
    assert calls == [('Chrome Safe Storage', 'Chrome')], calls
    with fake_keychain(calls=calls):
        assert cm.get_keychain_password('Microsoft Edge Safe Storage', 'Edge') == PASSWORD
        assert cm.get_keychain_password('Brave Safe Storage', 'Brave') == PASSWORD
    assert calls[-2] == ('Microsoft Edge Safe Storage', 'Edge'), calls
    assert calls[-1] == ('Brave Safe Storage', 'Brave'), calls


def test_keychain_reads_stdout_only_never_argv():
    """口令只从 stdout 读：argv 里只能有 service / account，绝不能出现口令；必须带 -w。"""
    seen: list = []
    original = cm.subprocess.run

    def fake_run(args, **kw):
        seen.append(list(args))

        class R:
            returncode = 0
            stdout = b'secret-from-keychain\n'
            stderr = b''
        return R()

    cm.subprocess.run = fake_run
    try:
        assert cm.get_keychain_password('Chrome Safe Storage', 'Chrome') == 'secret-from-keychain'
    finally:
        cm.subprocess.run = original
    argv = seen[0]
    assert argv[0] == '/usr/bin/security' and argv[1] == 'find-generic-password'
    assert '-w' in argv and '-s' in argv and 'Chrome Safe Storage' in argv and 'Chrome' in argv
    assert 'secret-from-keychain' not in ' '.join(argv), argv


def test_keychain_retry_is_bounded_and_falls_back_to_service_only():
    """account 查不到时只重试一次（改成只按 service 查）；不会无限重问授权框。"""
    calls: list = []
    original = cm.subprocess.run

    def fake_run(args, **kw):
        calls.append(list(args))

        class R:
            returncode = 128
            stdout = b''
            stderr = b'security: SecKeychainSearchCopyNext: The specified item could not be found in the keychain.'
        return R()

    cm.subprocess.run = fake_run
    try:
        try:
            cm.get_keychain_password('Chrome Safe Storage', 'Chrome')
            raised = ''
        except RuntimeError as e:
            raised = str(e)
    finally:
        cm.subprocess.run = original
    assert len(calls) == 2, calls
    assert any('-a' in c for c in calls[:1]) and not any('-a' in c for c in calls[1:]), calls
    assert 'Keychain' in raised and 'Chrome Safe Storage' in raised, raised


def test_detect_profiles_and_browser_aliases():
    """detect_profiles 认得出 profile 目录；浏览器名大小写 / 应用名都认。"""
    with fake_browser([row('a', '.example.com', plaintext=b'1')]) as d, fake_keychain(), no_subprocess():
        assert cm.detect_profiles(d) == ['Default']
        assert cm.detect_profiles(os.path.join(d, 'nope')) == []
        assert len(cm.read_profile_cookies('google chrome', 'Default', None, user_data_dir=d)) == 1
        assert len(cm.read_profile_cookies('CHROME', 'Default', None, user_data_dir=d)) == 1


def test_missing_profile_and_unknown_browser_report_reason():
    """profile 里没有 Cookies / 浏览器名不认识 / profile 想跑到目录外面：空列表 + 说清原因，不抛异常。"""
    with fake_browser([]) as d, no_subprocess():
        assert cm.read_profile_cookies('Chrome', 'Profile 9', None, user_data_dir=d,
                                       keychain_password=PASSWORD) == []
        assert '没有 Cookies 数据库' in cm.get_last_error(), cm.get_last_error()
        # 名字不认识又没有目录可注入：直接说不认识的浏览器
        assert cm.read_profile_cookies('Internet Explorer', 'Default', None) == []
        assert '不认识的浏览器' in cm.get_last_error(), cm.get_last_error()
        # 名字不认识但给了目录：还差一条 Keychain 服务名，也说清楚
        assert cm.read_profile_cookies('Internet Explorer', 'Default', None, user_data_dir=d) == []
        assert 'Keychain' in cm.get_last_error(), cm.get_last_error()
        assert cm.read_profile_cookies('Chrome', '../../etc', None, user_data_dir=d,
                                       keychain_password=PASSWORD) == []
        assert '越界' in cm.get_last_error(), cm.get_last_error()


def test_corrupt_blob_and_changed_schema_are_reported():
    """坏密文 / cookies 表结构被换掉：如实报，不返回垃圾，也不把坏数据甩锅成「口令不对」。"""
    rows = [row('broken', '.example.com', blob=b'v10' + b'A' * 13),        # 去前缀后不是 16 的倍数
            row('good', '.example.com', plaintext=b'ok-value')]
    with fake_browser(rows) as d, fake_keychain(), no_subprocess():
        got = read(d)
    assert [c['name'] for c in got] == ['good'], got
    assert got[0]['value'] == 'ok-value'
    st = cm.get_last_stats()
    assert st['undecryptable'] == 1 and st['key']['salt'] == 'peanuts', st
    assert '解不开' in cm.get_last_error(), cm.get_last_error()

    # 整库都是坏长度：报「数据/格式坏了」，不赖给 Keychain 口令
    with fake_browser([row('broken', '.example.com', blob=b'v10' + b'A' * 13)]) as d, \
            fake_keychain(), no_subprocess():
        assert read(d) == []
        err = cm.get_last_error()
        assert '长度不合法' in err and 'Keychain 口令' not in err, err

    tmp = tempfile.mkdtemp(prefix='ld-mac-test-')
    try:
        os.makedirs(os.path.join(tmp, 'Default'))
        con = sqlite3.connect(os.path.join(tmp, 'Default', 'Cookies'))
        con.execute('create table cookies (whatever integer)')
        con.commit()
        con.close()
        assert cm.read_profile_cookies('Chrome', 'Default', None, user_data_dir=tmp,
                                      keychain_password=PASSWORD) == []
        assert '表结构变了' in cm.get_last_error(), cm.get_last_error()
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_upstream_field_contract_to_cookie_and_netscape():
    """对齐上游契约：把结果喂给 vendor 的 site_login._to_cookie 与 secure_store.dump_cookies，
    cookiejar 字段、Netscape 文本、回读结果都要对上（vendor 不在时算跳过，不算通过）。"""
    vendor = ROOT / 'vendor' / 'link-downloader'
    if not (vendor / 'app' / 'site_login.py').is_file():
        raise unittest.SkipTest(f'没找到 vendor 代码：{vendor}')
    tmp = tempfile.mkdtemp(prefix='ld-mac-vendor-')
    old_env = os.environ.get('APPDATA')
    os.environ['APPDATA'] = tmp                 # 让上游 config.DATA 落进临时目录，不碰 ~/VideoDownloader
    rows = [
        row('SESSDATA', '.example.com', plaintext=hashlib.sha256(b'example.com').digest() + b'tok-1',
            secure=1, httponly=1),
        row('st', '.example.com', plaintext=b's-tok', expires_utc=0),
    ]
    try:
        sys.path.insert(0, str(vendor))
        try:
            from app import secure_store, site_login
        except Exception as e:                                   # noqa: BLE001 - 上游导不进来就跳过，不算失败
            raise unittest.SkipTest(f'导入上游模块失败：{type(e).__name__}: {e}') from None
        with fake_browser(rows) as d, fake_keychain(), no_subprocess():
            cookies = read(d)
        jars = [site_login._to_cookie(c) for c in cookies]
        assert [j.name for j in jars] == ['SESSDATA', 'st']
        assert jars[0].value == 'tok-1' and jars[0].domain == '.example.com'
        assert jars[0].expires == EXPIRES_UNIX and jars[0].path == '/'
        assert jars[0].secure and jars[0].has_nonstandard_attr('HttpOnly')
        assert jars[1].expires is None and jars[1].discard is True            # 会话 cookie
        assert jars[1].value == 's-tok' and not jars[1].has_nonstandard_attr('HttpOnly')
        text = secure_store.dump_cookies(jars)
        assert text.startswith(secure_store._HEADER), text
        assert '#HttpOnly_.example.com\tTRUE\t/\tTRUE\t%d\tSESSDATA\ttok-1\n' % EXPIRES_UNIX in text, text
        back = secure_store.parse_cookies(text)
        assert {c.name for c in back} == {'SESSDATA', 'st'}
        assert next(c for c in back if c.name == 'SESSDATA').value == 'tok-1'
    finally:
        if old_env is None:
            os.environ.pop('APPDATA', None)
        else:
            os.environ['APPDATA'] = old_env
        shutil.rmtree(tmp, ignore_errors=True)


def test_reader_does_not_touch_the_browser_directory():
    """只读约束：读完之后数据库的大小与 mtime 不变，目录里也不留临时文件。"""
    rows = [row('SID', '.example.com', plaintext=b'abcdef')]
    with fake_browser(rows) as d:
        db = os.path.join(d, 'Default', 'Cookies')
        before = (os.stat(db).st_size, os.stat(db).st_mtime)
        listed = sorted(os.listdir(os.path.dirname(db)))
        with fake_keychain(), no_subprocess():
            assert len(read(d)) == 1
        assert (os.stat(db).st_size, os.stat(db).st_mtime) == before
        assert sorted(os.listdir(os.path.dirname(db))) == listed
        assert [p for p in os.listdir(d) if p.startswith('ld-cookies-')] == []


def test_locked_wal_database_is_read_via_copy():
    """浏览器持锁（WAL + 独占事务）时：靠复制到临时目录读到内容，读完把临时目录删干净。"""
    with fake_browser([row('committed', '.example.com', plaintext=b'wal-value')]) as d:
        db = os.path.join(d, 'Default', 'Cookies')
        con = sqlite3.connect(db)
        con.execute('pragma journal_mode=wal')
        con.execute('insert into cookies (creation_utc, host_key, name, value, encrypted_value, path,'
                    ' expires_utc, is_secure, is_httponly, last_access_utc)'
                    ' values (?,?,?,?,?,?,?,?,?,?)',
                    (CREATION0 + 1, '.wal.example', 'walname', '', cm.encrypt_v10(b'from-wal', KEY),
                     '/', EXPIRES_UTC, 0, 0, CREATION0))
        con.commit()
        con.execute('pragma locking_mode=exclusive')
        con.execute('begin exclusive')            # 模拟 Chrome 正锁着这个库
        try:
            with fake_keychain(), no_subprocess():
                got = read(d)
            by = {c['name']: c for c in got}
            assert 'walname' in by, (set(by), cm.get_last_error())
            assert by['walname']['value'] == 'from-wal'
            assert cm.get_last_stats()['opened'] == 'copy', cm.get_last_stats()
        finally:
            con.rollback()
            con.close()
        assert [p for p in os.listdir(d) if p.startswith('ld-cookies-')] == []


# ---------------------------------------------------------------- 自带入口（没装 pytest 也能跑）
def _run_all() -> int:
    import traceback
    tests = [(n, f) for n, f in sorted(globals().items()) if n.startswith('test_') and callable(f)]
    passed = failed = skipped = 0
    for name, fn in tests:
        try:
            fn()
            passed += 1
            print(f'PASS  {name}')
        except unittest.SkipTest as e:
            skipped += 1
            print(f'SKIP  {name}: {e}')
        except BaseException as e:                                  # noqa: BLE001 - 逐条报，别一崩就停
            failed += 1
            print(f'FAIL  {name}: {type(e).__name__}: {e}')
            traceback.print_exc()
    print(f'\n{passed} passed, {failed} failed, {skipped} skipped（共 {len(tests)} 条）')
    return 1 if failed else 0


if __name__ == '__main__':
    raise SystemExit(_run_all())
