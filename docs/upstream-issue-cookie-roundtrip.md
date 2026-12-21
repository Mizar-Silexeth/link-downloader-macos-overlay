# Issue + PR · 已提交上游：issue #70、修复 PR #72（实测通过后，主人授权下由我直接提交，非仅报不改）

- issue：https://github.com/MoyerZhang-Claude/link-downloader/issues/70
- PR：https://github.com/MoyerZhang-Claude/link-downloader/pull/72
- 修复：app/secure_store.py 净 +1/-3（读写两侧一起改），往返实测 3 类用例全 OK，#70 复现脚本对补丁代码 = 0 不一致

目标仓库：`MoyerZhang-Claude/link-downloader`
查重结论：搜 `cookie / 登录 / 导出 / netscape` 命中 16 条 issue/PR，**无一涉及本缺陷**；仓库无
CONTRIBUTING.md、无 issue 模板 → 自由格式。
配套可运行脚本：`mac/tools/repro_cookie_roundtrip.py`（本文件里的取证命令就是它）。

---

## 标题

从浏览器导入的登录态里，**名字为空的 Cookie 在存盘再读回后名字与值互换、值丢失**（`secure_store.py:137` 与 `:153` 撞在同一列上）

## 一、现象

软件把浏览器 Cookie 存成 Netscape 格式再读回时，一条 `name=""`、`value="S3cr3t"` 的 Cookie
会变成 `name="S3cr3t"`、`value=None`。这条 Cookie 事实上作废了。用户侧的表现是「我已经登录过，
过一阵又提示未登录」，于是反复重登、反复扫码——而这条路本身是好的，坏的只是中间那次存读。

## 二、归因

`app/secure_store.py` 两侧对同一列有两种理解：

- 写入侧 `dump_cookies()` 第 153 行：`name, value = (c.name, c.value) if c.value is not None else ('', c.name)`
  —— 为了表达「值为 None」，它把**名字列留空**、值挪到 value 列。
- 读取侧 `parse_cookies()` 第 137-138 行：`if not name: name, value = value, None`
  —— 看到名字列为空，就认定这是「旧浏览器只有值没有名字」的写法。

问题是：**浏览器里 `name=""` 且 `value` 非空的 Cookie 是真实存在的合法记录**（Chrome/Edge 的
`cookies` 表 `name` 列允许空串），它和上面那种"值为 None"的编码落盘后是同一个形状：
7 列、名字列空、值列非空。读取侧无从区分，只能猜，于是每猜对一次就必然猜错另一类。

补充一点：6 列的旧格式（真的没有 value 列）在第 132-133 行已经单独处理了（`parts.append('')`）。
所以 137-138 这个分支在 7 列路径上承担的，正是一个不该由它承担的猜测。

## 三、取证方法（在你自己的机器上，五分钟）

```sh
git clone https://github.com/MoyerZhang-Claude/link-downloader && cd link-downloader
python3 -m venv .v && .v/bin/pip install "yt-dlp[default,curl-cffi]==2026.12.12" PySide6-Essentials requests segno
.v/bin/python - <<'PY'
from http.cookiejar import Cookie
from app import secure_store as ss
def mk(name, value):   # 两条 cookie：一条名字为空、一条值为 None
    return Cookie(0, name, value, None, False, '.example.com', True, True, '/', True,
                  False, None, False, None, None, {'HttpOnly': 'TRUE'})
for label, c in (('名字为空 value 有值', mk('', 'S3cr3t')), ('名字有值 value 为 None', mk('lonely', None))):
    text = ss.dump_cookies([c])
    back = ss.parse_cookies(text)
    row = [l for l in text.splitlines() if l.strip() and not l.startswith('# ')][0]
    print(f'{label}: 写入前 {(c.name, c.value)!r} → 读回后 {(back[0].name, back[0].value)!r}')
    print(f'   落盘行: {row!r}')
PY
```

## 四、证据（我本机实跑输出，macOS 15 / Apple Silicon / Python 3.14）

```
名字为空 value 有值: 写入前 ('', 'S3cr3t') → 读回后 ('S3cr3t', None)   ← 名字与值互换，值丢失
   落盘行: '#HttpOnly_.example.com\tTRUE\t/\tFALSE\t0\t\tS3cr3t'
名字有值 value 为 None: 写入前 ('lonely', None) → 读回后 ('lonely', None)
   落盘行: '#HttpOnly_.example.com\tTRUE\t/\tFALSE\t0\t\tlonely'
```

两条落盘行的**结构完全相同**（名字列空 + 值列非空），差别只在值的内容。这就是歧义的来源：
读取侧看到的形状，无法告诉它原本是哪一类。上面第二个用例"恰好正确"，正是因为它撞进了那个猜测分支——
也就是说，这个函数目前的正确性依赖"输入里不要出现空名字 Cookie"这个未被写下的前提。

**我尚未验证的部分（如实标出）**：我构造的两条是合成数据。我确实在 macOS 上用只读方式解出过
本机 Chrome（272 条）与 Edge（1210 条）的真实 v10 Cookie，但**没有单独统计过这些真实 profile 里
`name=""` 的记录有几条**。所以我能证明的是"格式有歧义 + 往返会坏"，不能声称"大量真实用户已受影响"。
若你手上有真实导出的 `cookies.txt`，统计名字列为空的行数即可定量（Netscape 7 列里名字是第 6 列，
该列为空即两个制表符相邻）：`awk -F'\t' 'NF==7 && $6==""' cookies.txt | wc -l`。

## 五、建议修法（按风险分级，你可以只取第 1 条）

**修法 1（零行为风险，只影响今后新写入的文件）**：写入侧不要用「名字列留空」去编码「值为 None」。
`value is None` 的 Cookie 本就没有传输意义，直接跳过不写；要保留的话就写 `name=<真名>`、value 列留空，
读回时按 `value=''` 处理。这样 7 列 + 名字列为空，就只剩「名字确实为空」这一种含义。

**修法 2（低风险，需要配合修法 1）**：读取侧把 137-138 的猜测限定到 6 列旧格式（那部分 132-133 已经做了），
7 列时原样保留 `name=""`。历史文件里"名字空 + 值非空"的行会按空名解析，与今天的写入侧不再冲突。

**修法 3（有行为变更，风险请你自己判断）**：UI 上把名字为空的 Cookie 显示成「(无名)」，
避免用户以为登录信息损坏而反复重登。这条我不动，等你定。

如果你担心的是「改了 dump 之后老用户的存档读不出来」：修法 1 只影响**今后**写入的文件，
历史文件仍按现有分支读取；真要干净切换，可以先读旧格式再在下次保存时以新格式落盘（软件本来就有
`VDS0 → VDS1` 的迁移先例，`available()` 返回 True 时会顺手重加密）。

## 六、我做不到的部分

1. 我没有 Windows 真机，无法验证 DPAPI 路径下这条链是否有额外表现差异。
2. 我没有大会员 / 各网盘会员账号，无法量化"少掉一条无名 Cookie"在真实站点的登录判定里是否致命
   （多数站点不会用到无名 Cookie，但百度系的历史格式我没法穷举）。
3. 归因我只做到"这两行代码共用了一个列形状"，至于当初为什么选这个编码，只有你知道；如果是有意的取舍，
   那这贴可以关掉，我在我们这侧标注避开即可。

## 七、我们这侧已经做了什么（不是只报不改）

我们在做一个不改上游一字节的 macOS 适配层（`set_backend()` 正门 + runtime hook），这个缺陷在我们这儿
会一样撞上，所以处理是：读浏览器 Cookie 时把 `name=""` 的记录**保留原样**，并在写盘前用一条断言检查
往返一致性（`.venv/bin/python mac/tools/repro_cookie_roundtrip.py --strict` 在你修好这个缺陷后会由 exit 1 转为 exit 0，可作验收）。
等上游定案，我们直接跟，不自建私有格式——那样以后用户换到官方版还得回迁。

---

*（提交前需要主人点头：这是对外公开署名行为，按本项目纪律我不代做。发布前还会做一次全文脱敏检查，
确认里面没有夹带任何真实站点 Cookie 值、账号名或本机路径之外的隐私。）*
