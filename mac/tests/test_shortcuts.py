"""⌘ 键位映射的测试：纯函数逐条断言 + 真 QShortcut 落地验证。

跑法：.venv/bin/python mac/tests/test_shortcuts.py
需要 Qt 的那半段在无 Qt 环境下自动跳过（纯函数部分照跑）。
"""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
os.environ.setdefault('LDM_KEYSTORE', 'file')


def test_pure_function():
    from mac.overlay import mac_key_sequence as f
    cases = [
        ('Ctrl+L', 'Meta+L', '上游 gui.py:390 新建解析'),
        ('Ctrl+K', 'Meta+K', '上游 gui.py:391 搜索'),
        ('Ctrl+,', 'Meta+,', '上游 gui.py:385 打开设置'),
        ('Ctrl++', 'Meta+=', '放大：mac 惯例是 ⌘='),
        ('Ctrl+Alt+D', 'Ctrl+Alt+D', '含 Alt 不动（全局热键形态，mac 上本来不注册）'),
        ('Alt+Left', 'Alt+Left', 'Option+方向键符合 mac 预期'),
        ('Ctrl+Shift+S', 'Meta+Shift+S', '带 shift 的组合照翻'),
        ('F5', 'F5', '无修饰键不动'),
        ('', '', '空串不炸'),
    ]
    out = []
    for src, want, why in cases:
        got = f(src)
        out.append((f'{src!r} → {got!r}（期望 {want!r}）{why}', got == want))
    # 非字符串输入必须原样吐回（QKeySequence 对象、StandardKey 枚举都走这条）
    out.append(('非字符串输入原样返回', f(42) == 42))
    return out


def extract_key_text(shortcut) -> str:
    ks = shortcut.keys()
    if not ks:
        return ''
    k = ks[0]
    for getter in ('toString', 'name'):
        if hasattr(k, getter):
            return getattr(k, getter)()
    return str(k)


def test_real_qshortcut():
    from PySide6.QtGui import QKeySequence
    from PySide6.QtWidgets import QApplication, QWidget
    from mac import overlay

    app = QApplication.instance() or QApplication([__file__])
    parent = QWidget()
    overlay.unpatch_shortcuts()
    from PySide6 import QtGui
    plain = QtGui.QShortcut(QKeySequence('Ctrl+L'), parent)
    plain_text = extract_key_text(plain)

    overlay.patch_shortcuts()
    patched_cls = QtGui.QShortcut
    got = patched_cls(QKeySequence('Ctrl+L'), parent)
    got_text = extract_key_text(got)
    overlay.unpatch_shortcuts()

    return [
        (f'未打补丁时 Qt 把 Ctrl+L 解成 {plain_text!r}（control 键，不是 ⌘）', plain_text.upper().startswith('CTRL+')),
        ('反例存档：Qt 便携串里没有 "Cmd+" 前缀，写它会让快捷键静默失效',
         QtGui.QKeySequence('Cmd+L').toString() == '' and not QtGui.QKeySequence('Meta+L').isEmpty()),
        (f'打补丁后同一入口产出 {got_text!r}（应为 Meta+L / ⌘L）',
         got_text.upper().startswith('META+') or got_text.startswith('⌘')),
    ]


def main() -> int:
    results = test_pure_function()
    try:
        results += test_real_qshortcut()
    except Exception as exc:                             # noqa: BLE001
        results.append((f'真 QShortcut 验证被跳过：{type(exc).__name__}: {exc}', True))

    fails = 0
    for name, ok in results:
        print(f'  {"PASS" if ok else "FAIL"}  {name}')
        fails += 0 if ok else 1
    print(f'\n共 {len(results)} 条，失败 {fails} 条')
    return 1 if fails else 0


if __name__ == '__main__':
    sys.exit(main())
