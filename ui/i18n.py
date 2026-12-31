"""加载 Qt 自带的简体中文语言包，让右键标准菜单（复制/粘贴/全选等）显示中文。

Qt 的 QLineEdit / QTextEdit / QPlainTextEdit / QTextBrowser 等控件默认右键菜单
文案来自 Qt 自己的 qtbase_zh_CN.qm；不加载翻译时全是英文（Undo / Cut / Copy ...）。
"""
from __future__ import annotations

import sys
from pathlib import Path

from PySide6.QtCore import QLibraryInfo, QTranslator
from PySide6.QtWidgets import QApplication

# 兜底词条：万一 qtbase_zh_CN.qm 没被找到，常见右键菜单项也能显示中文
_FALLBACK_MENU_TEXT = {
    "Undo": "撤消",
    "Redo": "重做",
    "Cut": "剪切",
    "Copy": "复制",
    "Paste": "粘贴",
    "Delete": "删除",
    "Select All": "全选",
    "Clear": "清空",
    "Copy Link Location": "复制链接地址",
    "Open Link": "打开链接",
    "Open Link in New Window": "在新窗口打开链接",
    "Save Link As...": "链接另存为…",
}


class _FallbackMenuTranslator(QTranslator):
    def translate(self, context: str, source_text: str, disambiguation=None, n: int = -1):  # noqa: N802
        key = (source_text or "").replace("&", "")
        if key in _FALLBACK_MENU_TEXT:
            return _FALLBACK_MENU_TEXT[key]
        return ""


def _translation_dirs() -> list[Path]:
    dirs: list[Path] = []
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        base = Path(meipass)
        dirs.extend([base / "PySide6" / "translations", base / "translations", base / "PySide6" / "Qt6" / "translations"])
    try:
        q_dir = QLibraryInfo.path(QLibraryInfo.LibraryPath.TranslationsPath)
        if q_dir:
            dirs.append(Path(q_dir))
    except Exception:
        pass
    try:
        import PySide6

        dirs.append(Path(PySide6.__file__).resolve().parent / "translations")
    except Exception:
        pass
    seen: set[str] = set()
    out: list[Path] = []
    for d in dirs:
        key = str(d).lower()
        if key not in seen and d.is_dir():
            seen.add(key)
            out.append(d)
    return out


def install_qt_translations(app: QApplication) -> list[QTranslator]:
    """给 app 装上简体中文语言包；已装过就直接返回，重复调用不会叠罗汉。"""
    existing = getattr(app, "_qt_zh_translators", None)
    if existing is not None:
        return existing

    translators: list[QTranslator] = []
    # 先装兜底翻译器（优先级最低），官方语言包能翻的由官方优先
    fallback = _FallbackMenuTranslator(app)
    app.installTranslator(fallback)
    translators.append(fallback)

    for folder in _translation_dirs():
        qm = folder / "qtbase_zh_CN.qm"
        if not qm.is_file():
            continue
        tr = QTranslator(app)
        if tr.load(str(qm)):
            app.installTranslator(tr)
            translators.append(tr)
            break

    # 挂到 app 上防止被垃圾回收（Qt 不持有 QTranslator 的所有权）
    app._qt_zh_translators = translators  # type: ignore[attr-defined]
    return translators
