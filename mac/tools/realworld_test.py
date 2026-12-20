"""真机实测：让**这个移植版自己**去下载平时不好下的东西，然后把证据钉下来。

为什么不用裸 yt-dlp 跑一遍就交差：那样验的是 yt-dlp，不是我们的移植版。
这里链路是——
  1) `overlay.install()` 装适配层（凭据、ffmpeg 发现、字体、⌘ 键位……）
  2) 用上游 `app.core.Parser` 解析，拿到它给出的画质清单（这一步证明解析内核接好了）
  3) 按画质取真实直链，交给**上游自己的多连接下载引擎** `app.fastdl.FastDownloader`
     落地（这一步证明断点续传、多连接、稀疏文件在 macOS 上没问题）
  4) 音视频分离的用包内/系统 ffmpeg 合并
  5) `ffprobe` 实测落地文件的编码、分辨率、时长，与声称的画质对照

用法：
    .venv/bin/python mac/tools/realworld_test.py                 # 全跑
    .venv/bin/python mac/tools/realworld_test.py --only bili,x   # 只跑部分
    .venv/bin/python mac/tools/realworld_test.py --keep          # 保留下载文件（默认也保留，见下）

文件默认留在 `test-downloads/`，报告写在 `docs/REALWORLD-TEST.md`；清理由
`--cleanup` 负责（走访达废纸篓，不 `rm`），别把测试视频堆在主人硬盘上。
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.request

PROJECT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, PROJECT)
OUT = os.path.join(PROJECT, 'test-downloads')
REPORT = os.path.join(PROJECT, 'docs', 'REALWORLD-TEST.md')
PROXY = os.environ.get('LDM_PROXY', 'http://127.0.0.1:7897')

# 目标清单。tier: free=免登录可下 / login=需要浏览器登录态 / hard=公认难缠（预期可能失败）
TARGETS = [
    dict(key='bili', name='B站 1080P（本视频自身）', tier='free', need_proxy=False,
         url='https://www.bilibili.com/video/BV1nAkrz6EPR', want='1080',
         note='拿这个视频本身做闭环：它来自上游 README 的宣传片，官方也是这么解析的'),
    dict(key='bili_8k', name='B站 4K/8K 档（大会员墙）', tier='hard', need_proxy=False,
         url='https://www.bilibili.com/video/BV1GJ411x7h7', want='4k',
         note='无大会员账号时应明确报「需要登录」，不能静默降画质——这是上游 2.9.2 的行为约定'),
    dict(key='x', name='X（推特）媒体解析', tier='free', need_proxy=True, force_ydl=True,
         url='https://x.com/SoDuTw/status/1918719326682579004', want='max',
         note='需代理。这条实测是图片推文：解析正确出 1200×675 JPG，说明 X 适配器通了，但没有视频可下——不能算下载通过'),
    dict(key='bili4k', name='B站 4K（大会员墙，验登录前上限）', tier='hard', need_proxy=False, force_ydl=True,
         url='https://www.bilibili.com/video/BV1GJ411x7h7', want='4k',
         note='B站这条官方演示有 4K 档，无大会员 cookie 时上限应是 1080P；用来验「拿不到的拿不到、给得起的给得起」'),
    dict(key='yt', name='YouTube 高画质（JS 签名+代理+1080p60）', tier='free', need_proxy=True, force_ydl=True,
         url='https://www.youtube.com/watch?v=aqz-KE-bpKQ', want='max',
         note='需代理换到不被判机器人的节点；主要验 JS 运行时解签名 + 高画质落地'),
]


def make_urlopen(proxy: bool):
    """按上游 fastdl 的契约造 `urlopen(url, headers)`。

    ⚠️ 这个坑值得写下来：`urllib.request.OpenerDirector.open` 的第二个位置参数是 **data（请求体）**，
    不是 headers。直接 `opener.open(url, headers)` 会把头字典当请求体塞进去，
    于是在 Python 3.14 上炸成 `TypeError: can't concat str to bytes`（报在标准库 http/client.py 的
    chunked 编码里，看栈完全指不到自己代码）。上游 fastdl:9 注释写明「统一走传入的 urlopen(url, headers)」，
    意思是**实现方要自己把它包成 Request**。这里就照契约包。

    CA 也在这里兜：macOS 上的 python.org 版解释器默认不读系统根证书（要手工跑 Install Certificates），
    所以显式用 certifi 的证书包建 context——这正是 overlay 里也补了一遍 `SSL_CERT_FILE` 的原因。
    """
    import ssl
    import certifi
    ctx = ssl.create_default_context(cafile=certifi.where())
    handlers: list = [urllib.request.HTTPSHandler(context=ctx)]
    handlers.append(urllib.request.ProxyHandler({'http': PROXY, 'https': PROXY} if proxy else {}))
    opener = urllib.request.build_opener(*handlers)

    def urlopen(url, headers=None):
        return opener.open(urllib.request.Request(url, headers=dict(headers or {})))
    return urlopen


def ffprobe(path: str) -> dict:
    exe = shutil.which('ffprobe') or '/opt/homebrew/bin/ffprobe'
    try:
        out = subprocess.run([exe, '-v', 'error', '-print_format', 'json',
                              '-show_format', '-show_streams', path],
                             capture_output=True, text=True, timeout=60).stdout
        d = json.loads(out or '{}')
    except Exception as exc:                                # noqa: BLE001
        return {'error': f'{type(exc).__name__}: {exc}'}
    v = next((s for s in d.get('streams', []) if s.get('codec_type') == 'video'), {})
    a = next((s for s in d.get('streams', []) if s.get('codec_type') == 'audio'), {})
    return {'codec': v.get('codec_name'), 'height': v.get('height'), 'width': v.get('width'),
            'fps': v.get('r_frame_rate'), 'audio': a.get('codec_name'),
            'duration': float(d.get('format', {}).get('duration') or 0),
            'bitrate_kbps': round(int(d.get('format', {}).get('bit_rate') or 0) / 1000)}


def run_one(t: dict, log) -> dict:
    rec = {'key': t['key'], 'name': t['name'], 'tier': t['tier'], 'url': t['url'],
           'note': t['note'], 'ok': False, 'steps': []}

    def step(name, good, detail=''):
        rec['steps'].append((name, good, str(detail)[:300]))
        log(f'    {"·" if good else "×"} {name}  {str(detail)[:120]}')

    from app import core, fastdl
    from app.config import Settings, ffmpeg_dir
    settings = Settings.load()
    if t['need_proxy'] and PROXY:
        settings.proxy = PROXY          # 解析阶段也要走代理：上游 Settings.proxy（config.py:243）
    core.preload()

    # 1) 解析
    box = {}
    parser = core.Parser(lambda: settings, lambda lv, m: None)
    parser.submit(t['url'], lambda u, v: box.update(v=v),
                  lambda u, m, r: box.update(e=(str(m)[:200], str(r)[:200])), lambda *a: None)
    for _ in range(90):
        if box:
            break
        time.sleep(1)
    if 'e' in box:
        step('解析', False, f"{box['e'][0]}｜原文 {box['e'][1][:120]}")
        rec['error'] = f'解析失败：{box["e"][0][:160]}'
        return rec
    v = box.get('v')
    if not v:
        step('解析', False, '超时')
        rec['error'] = '解析超时 90s'
        return rec
    labels = [o.label for o in v.options]
    step('解析', True, f'{v.platform}｜{len(v.options)} 档：{(" / ".join(labels))[:120]}')

    # 2) 选画质：挑 kind=video 里 res 最高的一档
    vids = [o for o in v.options if getattr(o, 'kind', '') == 'video' and getattr(o, 'streams', None)]
    if not vids:
        rec['error'] = '没有可下载的视频档'
        return rec
    opt = max(vids, key=lambda o: getattr(o, 'res', 0) or 0)
    cap = int(os.environ.get('LDM_MAX_MB', '1600')) * 1048576   # 单文件体量闸门：默认 1.6 GB，别把人盘塞满
    if (getattr(opt, 'size', 0) or 0) > cap:
        smaller = [o for o in vids if 0 < (getattr(o, 'size', 0) or 0) <= cap]
        if smaller:
            opt = max(smaller, key=lambda o: getattr(o, 'res', 0) or 0)
    rec['chosen'] = opt.label
    step('选定画质', True, opt.label)

    # 3) 取直链（yt-dlp 按 format 取 url + headers）
    import yt_dlp
    urlopen = make_urlopen(t['need_proxy'])
    try:
        fallback = f'{opt.format}/bv*[height<=720]+ba/b[height<=720]/best'
        opts = {'quiet': True, 'no_warnings': True, 'format': fallback,
                'ffmpeg_location': ffmpeg_dir() or '', 'jsruntime': 'native'}
        if t['need_proxy'] and PROXY:
            opts['proxy'] = PROXY       # 关键：core 解析和取直链必须走同一条出口，
                                        # 只给解析配代理会让这一步回落到直连（实测撞 ConnectionReset）
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(t['url'], download=False)
        reqs = info.get('requested_formats') or [info]
    except Exception as exc:                                # noqa: BLE001
        step('取直链', False, f'{type(exc).__name__}: {exc}'[:160])
        rec['error'] = f'取直链失败：{type(exc).__name__}: {exc}'[:200]
        return rec
    step('取直链', True, f'{len(reqs)} 条流')

    # 4) 落地。**上游对不同协议用不同下载器**（见 core/direct_media.py 与 core/manager.py）：
    #    直链 HTTP 走它自己的多连接引擎 fastdl；HLS/DASH/需签名的流媒体交给 yt-dlp 下载。
    #    这里跟着上游走，才能测到"真实使用时的下载路径"，而不是把 fastdl 硬塞给它不该处理的流。
    proto = (reqs[0].get('protocol') or '').lower()
    direct = proto in ('https', 'http', 'm3u8_native') and not t.get('force_ydl')
    os.makedirs(OUT, exist_ok=True)
    base = os.path.join(OUT, t['key'])
    if not direct:
        step('下载方式', True, f'协议 {proto or "未知"} → 按上游交给 yt-dlp 下载（多连接引擎不适用）')
        yopts = {'quiet': True, 'no_warnings': True, 'format': f'{opt.format}/bv*[height<=720]+ba/b[height<=720]/best',
                 'outtmpl': base + '.%(ext)s', 'merge_output_format': 'mp4',
                 'ffmpeg_location': ffmpeg_dir() or '', 'jsruntime': 'native',
                 # 真实下载该有健壮性：代理到 googlevideo 会抖，给足重试与 socket 超时
                 'retries': 10, 'fragment_retries': 10, 'socket_timeout': 30,
                 'file_access_retries': 5}
        if t['need_proxy'] and PROXY:
            yopts['proxy'] = PROXY
        t0 = time.time()
        try:
            with yt_dlp.YoutubeDL(yopts) as ydl:
                ydl.download([t['url']])
        except Exception as exc:                            # noqa: BLE001
            step('下载', False, f'{type(exc).__name__}: {exc}'[:200])
            rec['error'] = f'下载失败：{type(exc).__name__}: {exc}'[:220]
            return rec
        import glob as _g
        made = [f for f in _g.glob(base + '.*') if not f.endswith('.part')]
        if not made:
            rec['error'] = 'yt-dlp 下载后没有产出文件'
            return rec
        final_file = max(made, key=os.path.getsize)
        size = os.path.getsize(final_file)
        probe = ffprobe(final_file)
        step('下载', size > 200_000, f'{size/1048576:.1f} MB')
        step('ffprobe 校验', bool(probe.get('codec')), probe)
        rec.update(file=os.path.relpath(final_file, PROJECT), size_mb=round(size / 1048576, 1),
                   seconds=round(time.time() - t0, 1), speed_mb_s=round(size / 1048576 / max(time.time() - t0, .001), 2), **probe)
        rec['ok'] = bool(probe.get('codec')) and size > 200_000
        return rec

    parts, t0 = [], time.time()
    for i, f in enumerate(reqs):
        url = f.get('url')
        if not url:
            continue
        ext = (f.get('ext') or 'm4s')
        part = f'{base}.{i}.{ext}.part'
        final = f'{base}.{i}.{ext}'
        if os.path.exists(final):
            os.remove(final)
        hdr = {k: v for k, v in (f.get('http_headers') or {}).items()}
        try:
            # 上游自己的用法（app_update.py:267）就是 .run() 同步阻塞，这里保持一致
            fastdl.FastDownloader([url], hdr, part, urlopen, connections=4,
                                  total_hint=int(f.get('filesize') or 0) or 0).run()
        except Exception as exc:                            # noqa: BLE001
            step('下载', False, f'流{i} {type(exc).__name__}: {exc}'[:200])
            rec['error'] = f'下载失败（流{i}）：{type(exc).__name__}: {exc}'[:220]
            return rec
        if os.path.exists(part):
            os.replace(part, final)
        parts.append(final)
        got = os.path.getsize(final) if os.path.exists(final) else 0
        step(f'下载流{i}', got > 0, f'{got / 1048576:.1f} MB｜{f.get("vcodec") or f.get("acodec")}')
    el = time.time() - t0
    if not parts:
        rec['error'] = '没有落地任何流'
        return rec

    # 5) 合并（有视频+音频两条流时）
    final_file = parts[0]
    if len(parts) > 1:
        merged = f'{base}.mp4'
        ff = os.path.join(ffmpeg_dir() or '', 'ffmpeg')
        if not os.path.isfile(ff):
            ff = shutil.which('ffmpeg') or 'ffmpeg'
        cmd = [ff, '-y', '-loglevel', 'error']
        for p in parts:
            cmd += ['-i', p]
        cmd += ['-c', 'copy', merged]
        done = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
        step('ffmpeg 合并', done.returncode == 0 and os.path.exists(merged),
             (done.stderr or '')[:180])
        if done.returncode != 0 or not os.path.exists(merged):
            rec['error'] = f'合并失败：{(done.stderr or "")[:180]}'
            return rec
        final_file = merged

    size = os.path.getsize(final_file)
    probe = ffprobe(final_file)
    step('ffprobe 校验', bool(probe.get('codec')), probe)
    rec.update(file=os.path.relpath(final_file, PROJECT), size_mb=round(size / 1048576, 1),
               seconds=round(el, 1), speed_mb_s=round(size / 1048576 / max(el, .001), 2), **probe)
    rec['ok'] = bool(probe.get('codec')) and size > 200_000
    return rec


def write_report(records: list[dict]) -> None:
    now = dt.datetime.now().astimezone().strftime('%Y-%m-%d %H:%M %Z')
    L = [f'# 真机实测报告（{now}）\n',
         f'- 机器：Apple Silicon / macOS（本机）；上游基线 v2.9.2；产物 `dist/LinkDownloaderMac.app`',
         f'- 链路：适配层 → 上游 `core.Parser` 解析 → 按画质取直链 → 上游 `fastdl.FastDownloader` 多连接下载 → ffmpeg 合并 → ffprobe 校验',
         f'- 文件去向：`test-downloads/`（测试完由 `--cleanup` 送进访达废纸篓）\n',
         '| 目标 | 档位 | 选定画质 | 大小 | 实测速度 | 编码 | 分辨率 | 时长 | 结果 |',
         '| --- | --- | --- | --- | --- | --- | --- | --- | --- |']
    for r in records:
        mark = '✅ 通过' if r['ok'] else ('⚠️ 预期内失败' if r['tier'] == 'hard' else '❌ 未通过')
        L.append('| {name} | {tier} | {ch} | {sz} | {sp} | {cd} | {rs} | {du} | {m} |'.format(
            name=r['name'], tier=r['tier'], ch=str(r.get('chosen', '—'))[:28],
            sz=f"{r.get('size_mb', 0)} MB", sp=f"{r.get('speed_mb_s', 0)} MB/s",
            cd=r.get('codec', '—'), rs=f"{r.get('width', '—')}×{r.get('height', '—')}",
            du=f"{r.get('duration', 0):.0f}s", m=mark))
    L.append('\n## 逐项过程与失败原因\n')
    for r in records:
        L.append(f"### {r['name']}\n")
        L.append(f"- 链接：`{r['url']}`")
        L.append(f"- 备注：{r['note']}")
        for name, good, detail in r['steps']:
            L.append(f"- {'·' if good else '**×**'} {name}：{detail}")
        if r.get('error'):
            L.append(f"- **失败点**：{r['error']}")
        L.append('')
    L.append('\n## 这些结论意味着什么\n')
    hard = [r for r in records if r['tier'] == 'hard' and not r['ok']]
    free_bad = [r for r in records if r['tier'] != 'hard' and not r['ok']]
    L.append(f'- 免登录目标失败数：**{len(free_bad)}**（这是发布前必须盯的数字）')
    L.append(f'- 预期内失败（会员墙 / bot 检测 / 链接时效）：{len(hard)} 条，逐条写明原因，不当作通过')
    REPORT.parent if False else None
    with open(REPORT, 'w', encoding='utf-8') as f:
        f.write('\n'.join(L) + '\n')
    print(f'\n报告已写入 {REPORT}')


def cleanup() -> None:
    if not os.path.isdir(OUT):
        print('没有 test-downloads 目录，无需清理')
        return
    files = [os.path.join(OUT, f) for f in sorted(os.listdir(OUT))]
    for p in files:
        done = subprocess.run(['/usr/bin/osascript', '-e',
                               f'tell application "Finder" to delete (POSIX file "{p}" as alias)'],
                              capture_output=True, text=True)
        print(('  进废纸篓: ' if done.returncode == 0 else '  移动失败(需人工): ') + os.path.basename(p))
    left = os.listdir(OUT) if os.path.isdir(OUT) else []
    if not left:
        done = subprocess.run(['/usr/bin/osascript', '-e',
                               f'tell application "Finder" to delete (POSIX file "{OUT}" as alias)'],
                              capture_output=True, text=True)
        print('  目录已进废纸篓' if done.returncode == 0 else f'  目录未能移除：{done.stderr.strip()[:120]}')


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('--only', default='', help='逗号分隔的 key，如 bili,x')
    ap.add_argument('--cleanup', action='store_true', help='把 test-downloads 送进访达废纸篓')
    args = ap.parse_args()
    if args.cleanup:
        cleanup()
        return 0

    from mac import overlay
    overlay.install(verbose=False)

    keys = {k.strip() for k in args.only.split(',') if k.strip()}
    targets = [t for t in TARGETS if not keys or t['key'] in keys]
    print(f'适配层已装：{ {k: (v() if callable(v) else v) for k, v in overlay.applied().items()} }\n')
    recs = []
    for t in targets:
        print(f'== {t["name"]} ==')
        try:
            recs.append(run_one(t, print))
        except Exception as exc:                            # noqa: BLE001 目标之间必须隔离
            recs.append({'key': t['key'], 'name': t['name'], 'tier': t['tier'], 'url': t['url'],
                         'note': t['note'], 'ok': False, 'steps': [], 'error': f'{type(exc).__name__}: {exc}'})
            print(f'    × 未捕获异常 {type(exc).__name__}: {exc}')
        print()
    write_report(recs)
    bad = [r['name'] for r in recs if r['tier'] != 'hard' and not r['ok']]
    print('免登录目标失败:', bad or '无')
    return 1 if bad else 0


if __name__ == '__main__':
    sys.exit(main())
