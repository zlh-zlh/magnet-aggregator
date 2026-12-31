"""磁力聚合搜索 — 程序入口。

用法：
    python main.py                          正常启动
    python main.py --smoke                  快速自检：打开窗口后自动退出（用于测试环境）
    python main.py --selftest [关键词]       联网自检：不开界面，把所有启用站点搜一遍，结果写进 data/selftest.txt
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def run_selftest(keyword: str = "流浪地球") -> int:
    """不打开界面，直接用已启用的站点搜一次，把每站结果写到 data/selftest.txt 方便排查。"""
    from core.engine import SearchEngine, dedupe_results
    from core.logger import setup_logging
    from core.storage import Storage

    setup_logging()
    storage = Storage(seed_default=True)
    sites = [s for s in storage.load_sites() if s.enabled]
    engine = SearchEngine(storage.load_settings())
    outcomes = engine.search(keyword, sites) if sites else []

    lines = [f"关键词：{keyword}", f"启用站点：{len(sites)} 个", ""]
    for oc in outcomes:
        status = "成功" if oc.ok else "失败"
        tail = f"（{oc.error}）" if oc.error else ""
        pages = f"{oc.pages}/{oc.total_pages}" if oc.total_pages else str(oc.pages)
        lines.append(f"[{status}] {oc.site}：{len(oc.results)} 条 · {pages} 页，耗时 {oc.elapsed}s{tail}")
        for r in oc.results[:3]:
            lines.append(f"    {r.title[:60]} | {r.size or '-'} | {r.date or '-'} | {(r.magnet or '无磁力')[:80]}")
    total = sum(len(o.results) for o in outcomes)
    lines.extend(["", f"原站合计 {total} 条，按 hash 去重后 {len(dedupe_results(outcomes))} 条"])
    report = storage.data_dir / "selftest.txt"
    report.write_text("\n".join(lines), encoding="utf-8")
    return 0


def main() -> int:
    if "--selftest" in sys.argv:
        idx = sys.argv.index("--selftest")
        keyword = sys.argv[idx + 1] if len(sys.argv) > idx + 1 else "流浪地球"
        return run_selftest(keyword)

    from PySide6.QtCore import QTimer
    from PySide6.QtGui import QFont, QIcon
    from PySide6.QtWidgets import QApplication

    from core.logger import get_logger, setup_logging
    from core.storage import DEFAULT_DATA_DIR, Storage
    from ui.i18n import install_qt_translations
    from ui.main_window import MainWindow
    from ui.theme import APP_STYLE

    app = QApplication(sys.argv)
    install_qt_translations(app)
    app.setApplicationName("磁力聚合搜索")
    app.setStyle("Fusion")
    app.setFont(QFont("Microsoft YaHei UI", 9))
    app.setStyleSheet(APP_STYLE)
    icon_path = Path(getattr(sys, "_MEIPASS", ROOT)) / "assets" / "app_icon.png"
    if icon_path.is_file():
        app.setWindowIcon(QIcon(str(icon_path)))

    log_path = setup_logging()
    log = get_logger("app")
    log.info("程序启动，Python %s，数据目录 %s，日志 %s", sys.version.split()[0], DEFAULT_DATA_DIR, log_path)

    storage = Storage(seed_default=True)
    window = MainWindow(storage)
    window.show()

    if "--smoke" in sys.argv:
        log.info("自检模式启动，窗口已创建，即将自动退出")
        QTimer.singleShot(600, app.quit)

    code = app.exec()
    log.info("程序已退出，返回码 %d", code)
    return code


if __name__ == "__main__":
    sys.exit(main())
