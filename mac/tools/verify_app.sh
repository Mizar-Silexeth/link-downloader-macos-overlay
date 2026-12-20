#!/bin/bash
# 链接解析下载器 macOS 产物 —— 独立验收脚本
#
#   用法：mac/tools/verify_app.sh [产物目录，默认 <项目根>/dist]
#
# 只做只读检查（外加临时挂载 dmg / 跑 ffmpeg -version 这类不动磁盘内容的动作）。
# 每项失败都打 [FAIL] 并计数，任何一项失败 exit 非 0。

set -uo pipefail

TOOLS_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "$TOOLS_DIR/../.." && pwd)"
DIST="${1:-$ROOT/dist}"
APP_NAME="LinkDownloaderMac"
BUNDLE="$DIST/$APP_NAME.app"
CHECKSUMS="$DIST/CHECKSUMS.txt"

fails=0
pass() { printf '[PASS] %s\n' "$1"; }
fail() { printf '[FAIL] %s\n' "$1"; fails=$((fails + 1)); }
info() { printf '       %s\n' "$1"; }
head_() { printf '\n## %s\n' "$1"; }

cd "$ROOT" || exit 1

head_ "验收对象"
info "项目根：$ROOT"
info "产物目录：$DIST"

# ---------------------------------------------------------------- 1. 结构
head_ "1. .app 结构"
if [ -d "$BUNDLE" ]; then
    pass "bundle 目录存在：$BUNDLE"
else
    fail "bundle 目录不存在：$BUNDLE"
    printf '\n结构缺到底，后面无从检查。\n'
    exit 1
fi
for f in "Contents/Info.plist" "Contents/MacOS/$APP_NAME" "Contents/Resources"; do
    if [ -e "$BUNDLE/$f" ]; then pass "在位：$f"; else fail "缺失：$f"; fi
done
if [ -e "$BUNDLE/Contents/Frameworks" ]; then pass "在位：Contents/Frameworks"; else fail "缺失：Contents/Frameworks"; fi

# ---------------------------------------------------------------- 2. Info.plist
head_ "2. Info.plist"
if plutil -lint "$BUNDLE/Contents/Info.plist" >/dev/null 2>&1; then
    pass "plutil -lint 通过"
else
    fail "plutil -lint 不通过"
    plutil -lint "$BUNDLE/Contents/Info.plist" 2>&1 | sed 's/^/       /'
fi
want_keys=(CFBundleName CFBundleDisplayName CFBundleIdentifier CFBundleShortVersionString
           CFBundleVersion CFBundleExecutable CFBundleIconFile LSMinimumSystemVersion
           NSHighResolutionCapable)
for k in "${want_keys[@]}"; do
    v="$(plutil -extract "$k" raw -o - "$BUNDLE/Contents/Info.plist" 2>/dev/null)"
    if [ -n "$v" ]; then pass "$k = $v"; else fail "$k 缺失或空"; fi
done
ident="$(plutil -extract CFBundleIdentifier raw -o - "$BUNDLE/Contents/Info.plist" 2>/dev/null)"
if [ "$ident" = "com.mizar.linkdownloader.mac" ]; then
    pass "CFBundleIdentifier 是本移植层专用标识（未复用上游）"
else
    fail "CFBundleIdentifier 不是 com.mizar.linkdownloader.mac，实际：$ident"
fi
hi="$(plutil -extract NSHighResolutionCapable raw -o - "$BUNDLE/Contents/Info.plist" 2>/dev/null)"
if [ "$hi" = "true" ] || [ "$hi" = "YES" ] || [ "$hi" = "1" ]; then
    pass "NSHighResolutionCapable 为真（实际：$hi）"
else
    fail "NSHighResolutionCapable 不为真，实际：$hi"
fi
if [ -f "$BUNDLE/Contents/Resources/$ident".icns ] 2>/dev/null; then :; fi
icon_file="$(plutil -extract CFBundleIconFile raw -o - "$BUNDLE/Contents/Info.plist" 2>/dev/null)"
case "$icon_file" in *.icns) icon_base="$icon_file";; *) icon_base="$icon_file.icns";; esac
if [ -f "$BUNDLE/Contents/Resources/$icon_base" ]; then
    pass "图标文件在位：Contents/Resources/$icon_base"
else
    fail "图标文件缺失：Contents/Resources/$icon_base（CFBundleIconFile=$icon_file）"
    ls "$BUNDLE/Contents/Resources"/*.icns 2>/dev/null | sed 's/^/       实际有：/'
fi
# 上游标识不能出现在任何 plist 里
if grep -qa "com.mizar.linkdownloader\"" "$BUNDLE/Contents/Info.plist" 2>/dev/null; then
    info "（提示：plist 里出现了疑似上游标识，请人工核对）"
fi

# ---------------------------------------------------------------- 3. 架构
head_ "3. Mach-O 架构"
main_bin="$BUNDLE/Contents/MacOS/$APP_NAME"
archs="$(lipo -archs "$main_bin" 2>/dev/null)"
if [ -z "$archs" ]; then
    fail "lipo 读不出主程序架构：$main_bin"
else
    info "主程序架构：$archs"
    case " $archs " in
        *" arm64 "*|*"-arm64-"*) pass "主程序含 arm64" ;;
        *) fail "主程序不含 arm64，实际：$archs" ;;
    esac
    case " $archs " in
        *" arm64 "**" x86_64 "*|*" x86_64 "**" arm64 "*) info "是 universal（arm64 + x86_64）" ;;
    esac
fi

# ---------------------------------------------------------------- 4. 外链依赖
head_ "4. 绝对依赖外链（不许指向 /opt/homebrew、/usr/local、/Users）"
# 逐个扫 bundle 里每一个 Mach-O（用 file 判定，不靠文件名猜）
all_files=()
while IFS= read -r -d '' f; do all_files+=("$f"); done < <(find "$BUNDLE" -type f -print0 2>/dev/null)
scanned=0; leaked=0; leaked_list=""
for f in "${all_files[@]:-}"; do
    [ -f "$f" ] || continue
    case "$(file -b "$f" 2>/dev/null)" in *"Mach-O"*) ;; *) continue ;; esac
    scanned=$((scanned + 1))
    bad="$(otool -L "$f" 2>/dev/null | sed -n 's/^[[:space:]]\{1,\}\([^[:space:]]*\).*/\1/p' \
           | grep -E '^(/opt/homebrew/|/usr/local/|/Users/)' || true)"
    if [ -n "$bad" ]; then
        leaked=$((leaked + 1))
        leaked_list="${leaked_list}${f#"$ROOT"/}\n$(printf '%s\n' "$bad" | sed 's/^/         /')\n"
    fi
done
if [ "$scanned" -eq 0 ]; then
    fail "一个 Mach-O 都没扫到，扫描条件不对"
elif [ "$leaked" -eq 0 ]; then
    pass "全部 $scanned 个 Mach-O 的 otool -L 里没有指向 /opt/homebrew、/usr/local、/Users 的绝对依赖"
else
    printf '%b' "$leaked_list"
    fail "$leaked / $scanned 个 Mach-O 残留外部绝对依赖（见上）"
fi
# 主程序自身的架构与 @rpath 落点
main_archs="$(lipo -archs "$BUNDLE/Contents/MacOS/$APP_NAME" 2>/dev/null)"
info "主程序：${main_archs:-读不出} ；LC_RPATH $(otool -l "$BUNDLE/Contents/MacOS/$APP_NAME" 2>/dev/null | grep -c 'path @') 条（PyInstaller 引导器自己算绝对路径，0 条属正常）"

# ---------------------------------------------------------------- 5. ffmpeg 在包里且可用
head_ "5. 内置 ffmpeg"
ffdir="$BUNDLE/Contents/Resources/ffmpeg"
for b in "$ffdir/ffmpeg" "$ffdir/ffprobe" "$ffdir/ffmpeg.exe" "$ffdir/ffprobe.exe"; do
    if [ -x "$b" ]; then pass "可执行在位：${b#"$ROOT"/}"; else fail "缺可执行：${b#"$ROOT"/}"; fi
    t="$(file -b "$b" 2>/dev/null)"
    case "$t" in *"Mach-O"*) pass "file 认得出 Mach-O：${b##*/} = $t";; *) fail "file 不认 ${b##*/}：$t";; esac
done
# 当前 vendor 快照按字面量找可执行：app/config.py:364 的 ffmpeg_dir() 只认 ffmpeg.exe，
# 另有 danmaku.py / gif.py / library_ui.py / core/manager.py / core/options.py 共 10 处按 .exe 拼路径
if [ -f "$ffdir/ffmpeg.exe" ] && [ -f "$ffdir/ffprobe.exe" ]; then
    pass "上游契约名 ffmpeg.exe / ffprobe.exe 在位（否则 ffmpeg_dir() 返回 None，合并/转码全瞎）"
else
    fail "缺 ffmpeg.exe / ffprobe.exe —— app.config.ffmpeg_dir() 会返回 None"
fi
if [ -x "$ffdir/ffmpeg" ]; then
    out="$("$ffdir/ffmpeg" -hide_banner -version 2>&1 | head -2)"; rc=$?
    if [ $rc -eq 0 ]; then pass "bundle 内 ffmpeg -version 跑通"; info "$(printf '%s' "$out" | head -1)"; else fail "bundle 内 ffmpeg -version 退出码 $rc"; printf '%s\n' "$out" | sed 's/^/         /'; fi
fi
if [ -x "$ffdir/ffprobe" ]; then
    out="$("$ffdir/ffprobe" -hide_banner -version 2>&1 | head -1)"; rc=$?
    if [ $rc -eq 0 ]; then pass "bundle 内 ffprobe -version 跑通"; else fail "bundle 内 ffprobe -version 退出码 $rc"; fi
fi
# 真跑一次转码：证明 @rpath 依赖闭包在包内是真通的，不只是 -version 能打
tmpv="$(mktemp -t ldmacXXXX).mp4"
"$ffdir/ffmpeg.exe" -v error -y -f lavfi -i testsrc=size=64x64:rate=5 -frames:v 5 "$tmpv" >/tmp/ld_ffcheck.txt 2>&1
rc=$?
if [ $rc -eq 0 ] && [ -s "$tmpv" ]; then
    pass "ffmpeg.exe 实跑一次转码：lavfi testsrc → 64x64 mp4，$(wc -c < "$tmpv" | tr -d ' ') 字节"
else
    fail "ffmpeg.exe 转码实测失败（退出码 $rc）：$(head -3 /tmp/ld_ffcheck.txt | tr '\n' ' ')"
fi
"$ffdir/ffprobe.exe" -v error -show_entries stream=codec_name,width,height -of csv=p=0 "$tmpv" >/tmp/ld_prcheck.txt 2>&1 \
    && pass "ffprobe.exe 读回转码结果：$(head -1 /tmp/ld_prcheck.txt)" \
    || fail "ffprobe.exe 读回转码结果失败"
rm -f "$tmpv"
n_libs="$(ls "$ffdir/lib" 2>/dev/null | wc -l | tr -d ' ')"
if [ "${n_libs:-0}" -gt 0 ]; then pass "依赖闭包随包：ffmpeg/lib 里 $n_libs 个 dylib"; else fail "ffmpeg/lib 空，依赖没进包（换机必挂）"; fi
# app.config.ffmpeg_dir() 的第二条候选（_MEIPASS 侧）也要命中
if [ -f "$BUNDLE/Contents/Frameworks/ffmpeg/ffmpeg.exe" ]; then
    pass "_MEIPASS 侧（Contents/Frameworks/ffmpeg）命中 ffmpeg.exe"
else
    fail "Contents/Frameworks/ffmpeg/ffmpeg.exe 读不到 —— ffmpeg_dir() 的第二条候选会落空"
fi
if [ -f "$BUNDLE/Contents/Resources/ytdlp_version.txt" ] || [ -f "$BUNDLE/Contents/Frameworks/ytdlp_version.txt" ]; then
    pass "ytdlp_version.txt 在位（core_update.py:76 读 _MEIPASS 下同名文件）：$(cat "$BUNDLE/Contents/Resources/ytdlp_version.txt" 2>/dev/null)"
else
    fail "ytdlp_version.txt 不在包里 —— 在线换内核的版本比对会失效"
fi
if [ -f "$BUNDLE/Contents/Resources/bundled_deps.json" ]; then
    pass "bundled_deps.json 在位（core_update.py:392）"
else
    fail "bundled_deps.json 不在包里"
fi
if [ -f "$BUNDLE/Contents/Resources/notices/common.txt" ]; then
    pass "notices 随包（settings_dialog.py:1187 的「随包许可原文」）"
else
    fail "notices 没进包，设置页会弹「随包许可文件不完整」"
fi

# ---------------------------------------------------------------- 5b. 随包数据（上游按 _MEIPASS 读的那些）
head_ "5b. 随包数据"
rs="$BUNDLE/Contents/Resources"; fw="$BUNDLE/Contents/Frameworks"
n_fonts="$(ls "$rs/app/fonts"/*.ttf 2>/dev/null | wc -l | tr -d ' ')"
if [ "${n_fonts:-0}" -ge 5 ]; then pass "界面字体随包：app/fonts 里 $n_fonts 个 ttf（theme.py:178 读 _MEIPASS/app/fonts）"; else fail "app/fonts 只有 ${n_fonts:-0} 个 ttf，字体会回落到宋体"; fi
if [ -f "$rs/app/icon.ico" ]; then pass "窗口图标 app/icon.ico 在位（ui_kit.py:25）"; else fail "缺 app/icon.ico"; fi
if [ -f "$fw/app/fonts/OFL.txt" ] 2>/dev/null; then :; fi
for pair in "ytdlp_version.txt" "bundled_deps.json"; do
    if [ -f "$rs/$pair" ] && [ -e "$fw/$pair" ]; then pass "$pair：Resources 在位 + Frameworks(_MEIPASS) 侧可见"; else fail "$pair 缺一侧（Resources 或 Frameworks）"; fi
done
for n in common windows; do
    if [ -f "$rs/notices/$n.txt" ]; then pass "notices/$n.txt 在位"; else fail "缺 notices/$n.txt"; fi
done

# ---------------------------------------------------------------- 5c. 冻结版自检（独立跑产物）
head_ "5c. 冻结版 --selftest 独立复跑"
sandbox="$ROOT/build/verify-tmp"
rm -rf "$sandbox"; mkdir -p "$sandbox/home" "$sandbox/appdata"
st_out="$sandbox/selftest.txt"
env -i PATH=/usr/bin:/bin:/usr/sbin:/sbin \
    HOME="$sandbox/home" USERPROFILE="$sandbox/home" APPDATA="$sandbox/appdata" \
    TMPDIR="$sandbox" QT_QPA_PLATFORM=offscreen LDM_KEYSTORE=file \
    XPC_FLAGS=0x0 __CF_USER_TEXT_ENCODING=0x1F5:0x0:0x0 \
    "$BUNDLE/Contents/MacOS/$APP_NAME" --selftest "$st_out" >"$sandbox/stdout.log" 2>&1 &
st_pid=$!
( sleep 150; kill -0 "$st_pid" 2>/dev/null && kill -9 "$st_pid" 2>/dev/null ) & watchdog=$!
wait "$st_pid"; st_rc=$?
kill "$watchdog" 2>/dev/null; wait "$watchdog" 2>/dev/null
if [ $st_rc -ne 0 ]; then
    fail "冻结版 --selftest 退出码 $st_rc（超时被杀就是 137）；输出：$(head -c 300 "$sandbox/stdout.log")"
elif [ ! -s "$st_out" ]; then
    fail "冻结版 --selftest 没写出文件"
else
    pass "冻结版 --selftest 跑通（零链接、不联网）"
    sed 's/^/         /' "$st_out"
    ffline="$(grep -a '^ffmpeg:' "$st_out" | head -1 | cut -d: -f2- | tr -d ' ')"
    case "$ffline" in ''|None|none) fail "冻结版里 ffmpeg_dir() = 「${ffline:-空}」—— 包内 ffmpeg 没被上游认出来";;
        *) pass "冻结版认到 ffmpeg 目录：$ffline" ;;
    esac
    store="$(grep -a '^secure store:' "$st_out" | head -1 | cut -d: -f2- | tr -d ' ')"
    if [ "$store" = "ok" ]; then
        pass "冻结版 secure store = ok（适配层的凭据后端在产物里生效）"
    else
        fail "冻结版 secure store = 「${store:-没打印}」，不是 ok —— 适配层没烤进包，凭据会回到上游的明文落盘"
    fi
    ytl="$(grep -a '^yt-dlp:' "$st_out" | head -1 | cut -d: -f2- | tr -d ' ')"
    want="$(cat "$rs/ytdlp_version.txt" 2>/dev/null)"
    if [ -n "$ytl" ] && [ "$ytl" = "$want" ]; then pass "冻结版内核版本 $ytl 与随包 ytdlp_version.txt 一致"; else fail "内核版本对不上：冻结版 $ytl vs 随包 $want"; fi
    if grep -qa "mac-overlay. INSTALL FAILED" "$sandbox/stdout.log"; then
        fail "stderr 里有 [mac-overlay] INSTALL FAILED —— 适配层装载报错"
    fi
    grep -a "mac-overlay" "$sandbox/stdout.log" 2>/dev/null | sed 's/^/         /'
fi
rm -rf "$sandbox"

# ---------------------------------------------------------------- 6. 签名
head_ "6. codesign / spctl"
if codesign --verify --deep --strict --verbose=2 "$BUNDLE" >/tmp/ld_verify_sign.txt 2>&1; then
    pass "codesign --verify --deep --strict 通过"
else
    fail "codesign --verify --deep --strict 不通过（退出码 $?）"
    sed 's/^/         /' /tmp/ld_verify_sign.txt
fi
cs="$(codesign -dv --verbose=4 "$BUNDLE" 2>&1)"
printf '%s\n' "$cs" | grep -E '^(Identifier|Format|ExecutablePath|Page size|CodeDirectory|Signature|TeamIdentifier|Timestamp|Runtime Location|Sealed Resources|Internal requirements)' \
    | sed 's/^/       /'
case "$cs" in *"Signature=adhoc"*) pass "签名身份：adhoc（与构建脚本约定一致）";; *) info "签名身份行：$(printf '%s\n' "$cs" | grep -m1 '^Signature=' )";; esac
if spctl -a -vv --type execute "$BUNDLE" >/tmp/ld_verify_spctl.txt 2>&1; then
    info "spctl 放行：$(cat /tmp/ld_verify_spctl.txt)"
else
    info "spctl 拒绝 —— ad-hoc 的预期结果：$(cat /tmp/ld_verify_spctl.txt)"
fi
info "本机 Gatekeeper 评估开关（决定上面这条能不能当结论用）：$(spctl --status 2>&1)"

# ---------------------------------------------------------------- 7. dmg
head_ "7. dmg"
dmg="$(ls -1t "$DIST"/$APP_NAME-*-macos-*.dmg 2>/dev/null | head -1 || true)"
if [ -z "$dmg" ]; then
    info "产物目录里没有 dmg（构建时可能加了 --skip-dmg），跳过挂载验收"
else
    info "dmg：${dmg#"$ROOT"/}（$(du -h "$dmg" | cut -f1 | tr -d ' ')）"
    mnt="$(/usr/bin/hdiutil attach -nobrowse -readonly -mountpoint /tmp/ldmac_mnt "$dmg" 2>&1)"
    rc=$?
    if [ $rc -eq 0 ] && [ -d /tmp/ldmac_mnt ]; then
        if [ -d "/tmp/ldmac_mnt/$APP_NAME.app" ]; then
            pass "挂载后可读到 .app：/tmp/ldmac_mnt/$APP_NAME.app"
            if plutil -lint "/tmp/ldmac_mnt/$APP_NAME.app/Contents/Info.plist" >/dev/null 2>&1; then
                pass "dmg 内 .app 的 Info.plist 可 plutil -lint"
            else
                fail "dmg 内 .app 的 Info.plist 读不了"
            fi
            if [ -x "/tmp/ldmac_mnt/$APP_NAME.app/Contents/Resources/ffmpeg/ffmpeg" ]; then
                pass "dmg 内 ffmpeg 在位"
            else
                fail "dmg 内缺 ffmpeg"
            fi
        else
            fail "挂载点里找不到 $APP_NAME.app；实际内容：$(ls /tmp/ldmac_mnt | tr '\n' ' ')"
        fi
        /usr/bin/hdiutil detach /tmp/ldmac_mnt -quiet || info "（dmg 卸载要手动：hdiutil detach /tmp/ldmac_mnt）"
    else
        fail "hdiutil attach 失败（退出码 $rc）"
        printf '%s\n' "$mnt" | sed 's/^/         /'
    fi
fi

# ---------------------------------------------------------------- 8. 校验和
head_ "8. CHECKSUMS.txt"
if [ -f "$CHECKSUMS" ]; then
    pass "CHECKSUMS.txt 在位"
    ok_all=1
    while IFS= read -r line; do
        case "$line" in ''|'#'*) continue ;; esac
        want_sum="${line%% *}"; want_name="${line#* }"; want_name="${want_name#"${want_name%%[![:space:]]*}"}"
        case "$want_name" in
            "$APP_NAME.app")
                have="$( cd "$DIST" && find "$APP_NAME.app" -type f -print0 | LC_ALL=C sort -z \
                         | while IFS= read -r -d '' f; do printf '%s\t%s\n' "${f#./}" "$(shasum -a 256 "$f" | cut -d' ' -f1)"; done \
                         | shasum -a 256 | cut -d' ' -f1 )"
                info "目录摘要（$( cd "$DIST" && find "$APP_NAME.app" -type f | wc -l | tr -d ' ') 个文件）"
                ;;
            *)
                if [ ! -f "$DIST/$want_name" ]; then fail "$want_name 文件不存在，无法核对"; ok_all=0; continue; fi
                have="$( cd "$DIST" && shasum -a 256 "$want_name" | cut -d' ' -f1 )"
                ;;
        esac
        if [ "$have" = "$want_sum" ]; then
            pass "$want_name 的 sha256 对得上（${want_sum:0:16}…）"
        else
            fail "$want_name 的 sha256 对不上"
            info "记录：$want_sum"
            info "实际：$have"
            ok_all=0
        fi
    done < "$CHECKSUMS"
    [ $ok_all -eq 1 ] || true
else
    fail "缺 CHECKSUMS.txt"
fi

# ---------------------------------------------------------------- 汇总
head_ "汇总"
if [ "$fails" -eq 0 ]; then
    printf '验收通过：0 项失败。\n'
    exit 0
fi
printf '验收未通过：%d 项失败（见上面 [FAIL] 行）。\n' "$fails"
exit 1
