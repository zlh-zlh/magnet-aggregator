"""界面层交互测试（offscreen 运行，需要 PySide6）。

运行：QT_QPA_PLATFORM=offscreen python -m unittest tests.test_ui -v
"""
from __future__ import annotations

import os
import sys
import tempfile
import threading
import unittest
from http.server import HTTPServer
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(ROOT / "tests") not in sys.path:
    sys.path.insert(0, str(ROOT / "tests"))

try:
    from PySide6.QtCore import QEventLoop, QTimer, Qt
    from PySide6.QtWidgets import QApplication

    HAVE_QT = True
except Exception:  # pragma: no cover
    HAVE_QT = False

from core.models import ParseRule, SiteConfig
from core.storage import Storage
from test_core import CSS_RULE, _Handler


@unittest.skipUnless(HAVE_QT, "PySide6 不可用")
class UiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        from ui.i18n import install_qt_translations

        install_qt_translations(cls.app)
        cls.server = HTTPServer(("127.0.0.1", 0), _Handler)
        cls.server.search_paths = []
        cls.base = f"http://127.0.0.1:{cls.server.server_port}"
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.storage = Storage(self.tmp.name)
        self.server.search_paths.clear()
        from ui.main_window import MainWindow

        self.window = MainWindow(self.storage)
        self.window.show()
        self.app.processEvents()

    def tearDown(self):
        self.window.close()
        self.window.deleteLater()
        self.app.processEvents()
        self.tmp.cleanup()

    def _wait_search(self, keyword: str) -> None:
        w = self.window
        w.start_search(keyword)
        worker = w._worker
        self.assertIsNotNone(worker)
        loop = QEventLoop()
        worker.finished.connect(loop.quit)
        QTimer.singleShot(10000, loop.quit)
        loop.exec()
        self.app.processEvents()

    def _column_titles(self) -> list[str]:
        from ui.main_window import COL_TITLE

        w = self.window
        return [
            w.table.item(r, COL_TITLE).text()
            for r in range(w.table.rowCount())
            if w._global_index(r) >= 0
        ]

    def _write_sites(self, sites: list[SiteConfig]) -> None:
        self.storage.save_sites(sites)
        self.window.sites = self.storage.load_sites()
        self.window._refresh_guide()

    def _local_site(self, name: str) -> SiteConfig:
        return SiteConfig(
            name=name, search_url=self.base + "/search?q={keyword}", parse=CSS_RULE, timeout=5
        )

    def test_guide_bar_when_no_sites(self):
        self.assertTrue(self.window.guide_bar.isVisible())
        self._write_sites([self._local_site("甲站"), self._local_site("乙站")])
        self.assertFalse(self.window.guide_bar.isVisible())
        self.assertIn("2 个站点已启用", self.window.windowTitle())

    def test_aggregate_search_updates_table(self):
        self._write_sites([self._local_site("甲站"), self._local_site("乙站")])
        w = self.window
        w.start_search("测试")
        worker = w._worker
        self.assertIsNotNone(worker)
        loop = QEventLoop()
        worker.finished.connect(loop.quit)
        QTimer.singleShot(10000, loop.quit)
        loop.exec()
        self.app.processEvents()

        # 默认保留每个原站的全部条目，不合并不同站点的相同资源
        self.assertEqual(len(w.results), 4)
        self.assertEqual(len(self._column_titles()), 4)
        self.assertIn("找到 4 条", w.summary_label.text())
        self.assertEqual({r.site for r in w.results}, {"甲站", "乙站"})
        self.assertTrue(w.batch_btn.isEnabled())
        self.assertFalse(hasattr(w, "log_btn"))  # 日志入口已归并到后台管理

        w.copy_magnet(0)
        self.assertTrue(w.results[0].magnet.startswith("magnet:?"))
        self.assertIn("已复制磁力链接", w.status_label.text())
        w.copy_all_magnets()
        self.assertIn("已复制 4 条", w.status_label.text())

        # 勾选「合并同类项」后按 hash/同名/近似合并
        w.dedupe_chk.setChecked(True)
        self._wait_search("测试")
        self.assertEqual(len(w.results), 2)
        self.assertEqual(len(self._column_titles()), 2)
        self.assertIn("已合并同类项", w.summary_label.text())
        self.assertTrue(self.storage.load_settings().dedupe)

        # 取消勾选「合并同类项」：展开显示原站全部条目
        w.dedupe_chk.setChecked(False)
        self.assertEqual(len(w.results), 4)
        self.assertEqual(len(self._column_titles()), 4)
        self.assertIn("已展开全部条目", w.status_label.text())

    def test_origin_button_and_format_column(self):
        from unittest import mock

        from PySide6.QtWidgets import QPushButton

        from core.models import MagnetResult
        from ui.main_window import COL_ACTION, COL_FORMAT

        w = self.window
        rows = [
            # JSON 接口式结果：没有单条详情页，靠原站浏览地址打开
            MagnetResult(
                "流浪地球2.mkv",
                magnet="magnet:?xt=urn:btih:" + "a" * 40,
                site="磁力海",
                web_url="https://example.com/result?keyword=test",
                source_url="https://example.com/api/search",
            ),
            # 有详情页时优先详情页
            MagnetResult(
                "三体 全集.zip",
                magnet="magnet:?xt=urn:btih:" + "b" * 40,
                site="磁力猫",
                detail_url="https://example.com/info/1",
                web_url="https://example.com/result?keyword=test",
                source_url="https://example.com/search?word=test",
            ),
            # 都没有时退回本次搜索地址
            MagnetResult(
                "无后缀资源",
                magnet="magnet:?xt=urn:btih:" + "c" * 40,
                site="普通站",
                source_url="https://example.com/search?q=test",
            ),
        ]
        w.results = rows
        w.table.setRowCount(0)
        for r in rows:
            w._append_row(r)
        self.assertEqual(w.table.item(0, COL_FORMAT).text(), "MKV")
        self.assertEqual(w.table.item(1, COL_FORMAT).text(), "ZIP")
        self.assertEqual(w.table.item(2, COL_FORMAT).text(), "—")
        for row in range(3):
            btns = w.table.cellWidget(row, COL_ACTION).findChildren(QPushButton)
            origin_btn = [b for b in btns if b.text() == "原站"][0]
            self.assertTrue(origin_btn.isEnabled(), f"第 {row} 行「原站」应可点")

        with mock.patch("ui.main_window.QDesktopServices.openUrl") as open_url:
            w.open_detail(0)
            self.assertEqual(open_url.call_args[0][0].toString(), "https://example.com/result?keyword=test")
            w.open_detail(1)
            self.assertEqual(open_url.call_args[0][0].toString(), "https://example.com/info/1")
            w.open_detail(2)
            self.assertEqual(open_url.call_args[0][0].toString(), "https://example.com/search?q=test")
        self.assertIn("已在浏览器打开原站", w.status_label.text())

        # 没有磁力链接时给出「原站」提示
        with mock.patch.object(w, "_default_downloader"):
            rows[2].magnet = ""
            w.download_magnet(2)
        self.assertIn("原站", w.status_label.text())

    def test_search_requires_enabled_sites(self):
        # 没有启用站点：应提示并打开后台，而不是崩溃
        from unittest import mock

        with mock.patch("ui.main_window.QMessageBox.information") as info, mock.patch.object(
            self.window, "open_site_manager"
        ) as opener:
            self.window.start_search("测试")
            self.app.processEvents()
            info.assert_called_once()
            opener.assert_called_once()
            self.assertEqual(self.window.table.rowCount(), 0)

    def test_site_manager_dialog(self):
        from ui.site_manager import SiteManagerDialog

        dlg = SiteManagerDialog(self.storage, self.window.fetcher, self.window)
        self.assertEqual(dlg.table.rowCount(), 0)
        dlg.sites.append(self._local_site("甲站"))
        dlg._reload_table()
        self.assertEqual(dlg.table.rowCount(), 1)
        self.assertEqual(dlg.table.item(0, 1).text(), "甲站")
        # 勾掉启用 -> 落盘
        dlg.table.item(0, 0).setCheckState(Qt.CheckState.Unchecked)
        self.assertFalse(self.storage.load_sites()[0].enabled)
        # 日志页刷新
        dlg.tabs.setCurrentIndex(1)
        dlg.log_viewer.search_edit.setText("搜索")
        self.assertIsInstance(dlg.log_viewer.text.toPlainText(), str)
        dlg.close()

    def test_site_editor_roundtrip(self):
        from ui.site_editor import SiteEditorDialog

        site = self._local_site("甲站")
        site.headers = {"Referer": "https://example.com/"}
        site.follow_detail = True
        dlg = SiteEditorDialog(site, self.window.fetcher, "编辑站点", self.window)
        cfg = dlg.build_config()
        self.assertEqual(cfg.name, site.name)
        self.assertEqual(cfg.search_url, site.search_url)
        self.assertEqual(cfg.headers, site.headers)
        self.assertTrue(cfg.follow_detail)
        self.assertEqual(cfg.parse.item, "tr.list-item")
        self.assertEqual(cfg.parse.magnet, 'a[href^="magnet:"]@href')
        dlg.close()

        # 正则模式切换
        site2 = SiteConfig(
            name="正则站",
            search_url="https://example.com/s?q={keyword}",
            parse=ParseRule(mode="regex", regex_item=r"(?P<title>[^<]+)", regex_flags="si"),
        )
        dlg2 = SiteEditorDialog(site2, self.window.fetcher, "编辑站点", self.window)
        cfg2 = dlg2.build_config()
        self.assertEqual(cfg2.parse.mode, "regex")
        self.assertEqual(cfg2.parse.regex_item, r"(?P<title>[^<]+)")
        self.assertEqual(cfg2.parse.regex_flags, "si")
        dlg2.close()

    def test_sort_by_size_date_name(self):
        from ui.main_window import COL_SIZE, COL_TITLE

        self._write_sites([self._local_site("甲站")])
        w = self.window
        self._wait_search("测试")
        # 默认按相关度：标题里命中「测试」的排前面
        self.assertEqual(self._column_titles(), ["测试电影 2024 1080p 中字", "另一部剧集 720p"])

        w._toggle_sort_rule("size", True)
        self.app.processEvents()
        self.assertEqual(self._column_titles(), ["测试电影 2024 1080p 中字", "另一部剧集 720p"])  # 1.5GB > 800MB
        w._toggle_order()  # 改升序
        self.assertEqual(self._column_titles(), ["另一部剧集 720p", "测试电影 2024 1080p 中字"])

        w._clear_sort_rules()
        w._toggle_sort_rule("date", True)
        self.app.processEvents()
        self.assertEqual(self._column_titles(), ["另一部剧集 720p", "测试电影 2024 1080p 中字"])  # 06-02 > 05-01

        w._clear_sort_rules()
        w._toggle_sort_rule("title", True)
        self.app.processEvents()
        self.assertEqual(w._sort_desc, False)  # 名称默认升序
        titles = self._column_titles()
        self.assertEqual(sorted(titles), titles)
        w._on_header_clicked(COL_SIZE)
        self.assertEqual(w._sort_key, "size")
        self.assertEqual(w.table.item(0, COL_TITLE).text(), "测试电影 2024 1080p 中字")
        self.assertIn("▼", w.table.horizontalHeaderItem(COL_SIZE).text())

        # 偏好持久化
        loaded = self.storage.load_settings()
        self.assertEqual(loaded.sort_key, "size")

    def test_search_modes_exact_hit_scatter(self):
        self._write_sites([self._local_site("甲站")])
        w = self.window

        # 精准搜索：标题要完整包含整串关键词
        w.mode_combo.setCurrentIndex(w.mode_combo.findData("exact"))
        self._wait_search("测试电影")
        self.assertEqual(len(w.results), 1)
        self.assertEqual(self._column_titles(), ["测试电影 2024 1080p 中字"])
        self.assertIn("过滤掉 1 条", w.summary_label.text())

        # 命中关键字：空格拆词，每个词都要出现
        w.mode_combo.setCurrentIndex(w.mode_combo.findData("hit"))
        self._wait_search("测试 1080p")
        self.assertEqual(len(w.results), 1)
        self.assertIn("1080p", w.results[0].title)
        self.assertIn("命中", w.table.item(0, 1).toolTip())
        self.assertGreater(float(w.table.item(0, 1).text().rstrip("%")), 0)

        # 分散搜索：两个词各搜一次再合并
        w.mode_combo.setCurrentIndex(w.mode_combo.findData("scatter"))
        self.server.search_paths.clear()
        self._wait_search("测试 720p")
        self.assertEqual(len(w.results), 4)  # 两个词各返回两条，默认原样保留
        self.assertEqual(len(self.server.search_paths), 2)
        self.assertEqual(self.storage.load_settings().search_mode, "scatter")

        # 合并重复后，两个词返回的相同两条合并成 2 条
        w.dedupe_chk.setChecked(True)
        self._wait_search("测试 720p")
        self.assertEqual(len(w.results), 2)

    def test_download_magnet_uses_default_downloader(self):
        from unittest import mock
        from core.downloaders import Downloader

        self._write_sites([self._local_site("甲站")])
        w = self.window
        w.settings.downloaders = [
            Downloader("迅雷", r"C:\Tools\Thunder.exe"),
            Downloader("qBittorrent", r"C:\Tools\qbittorrent.exe"),
        ]
        self._wait_search("测试")
        with mock.patch("ui.main_window.launch_downloader", return_value=(True, "已用「迅雷」打开")) as launcher:
            w.download_magnet(0)
            launcher.assert_called_once()
            d, magnet = launcher.call_args.args
            self.assertEqual(d.name, "迅雷")
            self.assertTrue(magnet.startswith("magnet:?"))
            self.assertIn("迅雷", w.status_label.text())
            # 指定另一个下载器
            w.download_magnet(1, w.settings.downloaders[1])
            self.assertEqual(launcher.call_args.args[0].name, "qBittorrent")

    def test_batch_copy_and_download_selected(self):
        from unittest import mock

        self._write_sites([self._local_site("甲站")])
        self._wait_search("测试")
        w = self.window
        self.assertEqual(len(w.results), 2)
        self.assertTrue(w.batch_btn.isEnabled())
        w.table.selectAll()
        self.assertEqual(w._selected_rows(), [0, 1])
        w.copy_selected_magnets()
        self.assertIn("已复制选中的 2 条", w.status_label.text())
        with mock.patch("ui.main_window.launch_downloader", return_value=(True, "ok")) as launch:
            w.download_selected([0, 1])
        self.assertEqual(launch.call_count, 2)
        self.assertIn("提交 2/2 条", w.status_label.text())

    def test_settings_downloader_management(self):
        from PySide6.QtWidgets import QDialog
        from core.downloaders import Downloader
        from ui.settings_dialog import SettingsDialog

        self.window.settings.downloaders = [
            Downloader("迅雷", r"C:\Tools\Thunder.exe"),
            Downloader("qBittorrent", r"C:\Tools\qbittorrent.exe"),
        ]
        dlg = SettingsDialog(self.window.settings, self.window)
        self.assertEqual(dlg.dl_list.count(), 2)
        self.assertTrue(dlg.dl_list.item(0).text().startswith("★ 迅雷"))
        dlg.dl_list.setCurrentRow(1)
        dlg._set_default_downloader()
        s = dlg.result_settings()
        self.assertEqual([d.name for d in s.downloaders], ["qBittorrent", "迅雷"])
        self.assertEqual(s.search_mode, self.window.settings.search_mode)
        dlg.dl_list.setCurrentRow(1)  # 选中迅雷
        dlg._remove_downloader()
        self.assertEqual([d.name for d in dlg.result_settings().downloaders], ["qBittorrent"])
        dlg._remove_downloader()  # 删空后自动补回系统默认
        left = dlg.result_settings().downloaders
        self.assertEqual(len(left), 1)
        self.assertEqual(left[0].path, "")
        dlg.close()

        # 编辑对话框
        from ui.settings_dialog import DownloaderEditDialog

        ed = DownloaderEditDialog(Downloader("Motrix", r"C:\Tools\Motrix.exe", "{magnet}"), self.window)
        ed.name_edit.setText("Motrix 改")
        ed.args_edit.setText('--url "{magnet}"')
        got = ed.result_downloader()
        self.assertEqual((got.name, got.path, got.args), ("Motrix 改", r"C:\Tools\Motrix.exe", '--url "{magnet}"'))
        ed.close()

    def test_settings_and_log_window(self):
        from ui.settings_dialog import SettingsDialog

        dlg = SettingsDialog(self.window.settings, self.window)
        s = dlg.result_settings()
        self.assertEqual(s.max_workers, self.window.settings.max_workers)
        self.assertEqual(s.max_pages, 0)  # 默认按原站全部页
        dlg.pages_spin.setValue(3)
        s = dlg.result_settings()
        self.assertEqual(s.max_pages, 3)
        self.assertEqual(dlg.batch_spin.value(), 20)  # 默认每 20 页整理一个节点
        dlg.batch_spin.setValue(30)
        self.assertEqual(dlg.result_settings().batch_pages, 30)
        dlg.close()
        self.window.open_log_window()
        self.assertIsNotNone(self.window._log_dialog)
        self.assertTrue(self.window._log_dialog.isVisible())
        self.window._log_dialog.close()


    def test_result_pagination_and_cache(self):
        from core.models import MagnetResult
        from ui.main_window import COL_TITLE

        w = self.window
        w.page_size_combo.setCurrentIndex(w.page_size_combo.findData(50))
        rows = [
            MagnetResult(
                f"资源 {i:03d}.mkv",
                magnet="magnet:?xt=urn:btih:" + f"{i:040x}",
                site="测试站",
            )
            for i in range(105)
        ]
        w.results = rows
        w._seq = len(rows)
        w._rebuild_table()
        w._sync_pager()

        # 全部结果先缓存，表格只渲染当前页
        self.assertEqual(len(w.results), 105)
        self.assertEqual(w.table.rowCount(), 50)
        self.assertEqual(w.page_count(), 3)
        self.assertIn("第 1 / 3 页 · 共 105 条", w.page_label.text())
        self.assertFalse(w.prev_btn.isEnabled())
        self.assertTrue(w.next_btn.isEnabled())

        # 翻页后所有行操作都指向缓存里的全局结果
        w.goto_page(2)
        self.assertEqual(w.table.item(0, COL_TITLE).text(), "资源 050.mkv")
        w.table.selectRow(0)
        self.assertEqual(w._selected_rows(), [50])
        from unittest import mock
        from PySide6.QtWidgets import QPushButton
        from ui.main_window import COL_ACTION

        btn_copy = [
            b for b in w.table.cellWidget(0, COL_ACTION).findChildren(QPushButton)
            if b.text() == "复制"
        ][0]
        with mock.patch("ui.main_window.QGuiApplication.clipboard") as clip:
            btn_copy.click()
            clip.return_value.setText.assert_called_once_with(w.results[50].magnet)

        w.goto_page(3)
        self.assertEqual(w.table.rowCount(), 5)
        self.assertEqual(w.table.item(0, COL_TITLE).text(), "资源 100.mkv")
        self.assertTrue(w.first_btn.isEnabled())
        self.assertFalse(w.last_btn.isEnabled())
        self.assertFalse(w.next_btn.isEnabled())

        # 缓存落盘后可清空并重新载入
        w._keyword = "翻页测试"
        w._write_cache(completed=True, force=True)
        self.assertTrue(w._result_cache.path.is_file())
        w.clear_results()
        self.assertEqual(w.table.rowCount(), 0)
        w.load_cached_results()
        self.assertEqual(len(w.results), 105)
        self.assertEqual(w.table.rowCount(), 50)
        self.assertIn("翻页测试", w.summary_label.text())

    def test_search_defers_sort_until_finished(self):
        from core.models import MagnetResult
        from ui.main_window import COL_TITLE

        class _RunningWorker:
            def isRunning(self):
                return True

        w = self.window
        w.results = [
            MagnetResult("小文件.mkv", size="100 MB", magnet="magnet:?xt=urn:btih:" + "a" * 40),
            MagnetResult("大文件.mkv", size="2 GB", magnet="magnet:?xt=urn:btih:" + "b" * 40),
        ]
        w._sort_key = "size"
        w._sort_desc = True
        w._worker = _RunningWorker()
        w._flush_view()
        # 搜索中也按我们自己的算法排序，不用网站默认返回顺序
        self.assertEqual(
            [w.table.item(r, COL_TITLE).text() for r in range(w.table.rowCount())],
            ["大文件.mkv", "小文件.mkv"],
        )
        w._worker = None
        w._apply_sort()
        w._rebuild_table()
        self.assertEqual(
            [w.table.item(r, COL_TITLE).text() for r in range(w.table.rowCount())],
            ["大文件.mkv", "小文件.mkv"],
        )

    def test_batch_nodes_sorted_while_searching(self):
        from core.engine import SiteSearchOutcome
        from core.models import MagnetResult
        from ui.main_window import COL_TITLE

        class _RunningWorker:
            def isRunning(self):
                return True

        w = self.window
        w.settings.batch_pages = 2
        w._keyword = "测试"
        w._sort_key = "size"
        w._sort_desc = True
        w._worker = _RunningWorker()
        w._total_sites = 1
        w._site_status = {"甲站": "搜索中"}

        def oc(n, rows):
            return SiteSearchOutcome("甲站", True, rows, "", 0.1, "", n, 10)

        r1 = MagnetResult("小文件.mkv", size="100 MB", magnet="magnet:?xt=urn:btih:" + "1" * 40)
        r2 = MagnetResult("大文件.mkv", size="2 GB", magnet="magnet:?xt=urn:btih:" + "2" * 40)
        w._on_page_done(oc(1, [r1, r2]))
        # 第 1 页还不够一个节点，先挂在当前批里
        self.assertEqual(len(w._nodes), 0)
        self.assertEqual(len(w.results), 2)
        self.assertEqual(w._pending_pages, 1)

        r3 = MagnetResult("中文件.mkv", size="500 MB", magnet="magnet:?xt=urn:btih:" + "3" * 40)
        r4 = MagnetResult("超大文件.mkv", size="4 GB", magnet="magnet:?xt=urn:btih:" + "4" * 40)
        w._on_page_done(oc(2, [r3, r4]))
        # 抓满 2 页：这一批立刻按大小排好，不用等全部搜完
        self.assertEqual(len(w._nodes), 1)
        self.assertEqual(
            [r.title for r in w.results],
            ["超大文件.mkv", "大文件.mkv", "中文件.mkv", "小文件.mkv"],
        )
        self.assertEqual(w._pending_pages, 0)
        w._flush_view()
        self.assertEqual(
            [w.table.item(i, COL_TITLE).text() for i in range(w.table.rowCount())],
            ["超大文件.mkv", "大文件.mkv", "中文件.mkv", "小文件.mkv"],
        )
        self.assertIn("已整理 1 个节点", w.summary_label.text())

        # 第 3 页新到的结果也立刻按大小排进整体列表，不挂在末尾保持网站顺序
        r5 = MagnetResult("待整理.mkv", size="3 GB", magnet="magnet:?xt=urn:btih:" + "5" * 40)
        w._on_page_done(oc(3, [r5]))
        w._flush_view()
        self.assertEqual(len(w._nodes), 1)
        self.assertEqual(w._pending_pages, 1)
        self.assertEqual(
            [r.title for r in w.results],
            ["超大文件.mkv", "待整理.mkv", "大文件.mkv", "中文件.mkv", "小文件.mkv"],
        )

        # 搜索中切换排序：已到的全部结果立刻按新条件重排
        w._sort_key = "title"
        w._sort_desc = False
        w._resort_and_rebuild()
        self.assertEqual(len(w._nodes), 1)
        titles = [r.title for r in w.results]
        self.assertEqual(titles, sorted(titles))
        self.assertEqual(titles[0], "中文件.mkv")
        self.assertEqual(w.results[-1].title, "超大文件.mkv")
        self.assertEqual(w._pending_pages, 0)
        self.assertIn("重排当前已到", w.status_label.text())

        # 重排后新到的页重新攒下一批，展示时同样立即参与整体排序
        w._sort_key = "size"
        w._sort_desc = True
        r6 = MagnetResult("新到.mkv", size="1 GB", magnet="magnet:?xt=urn:btih:" + "6" * 40)
        w._on_page_done(oc(4, [r6]))
        self.assertEqual(len(w._nodes), 1)
        self.assertEqual(w._pending_pages, 1)
        self.assertNotEqual(w.results[-1].title, "新到.mkv")

        # 全部搜完：节点合并成一份总结果，统一按当前排序整理
        w._sort_key = "title"
        w._sort_desc = False
        w._on_all_done([oc(4, [])])
        self.assertEqual(len(w._nodes), 0)
        titles = [r.title for r in w.results]
        self.assertEqual(titles, sorted(titles))
        self.assertEqual(len(titles), 6)
        w._worker = None

    def test_search_caches_results_while_running(self):
        self._write_sites([self._local_site("甲站")])
        self._wait_search("测试")
        w = self.window
        self.assertTrue(w._result_cache.path.is_file())
        cached = w._result_cache.load()
        self.assertEqual(cached["keyword"], "测试")
        self.assertEqual(len(cached["results"]), 2)
        self.assertTrue(cached["completed"])
        self.assertEqual(self.storage.load_settings().page_size, 100)

    def test_site_progress_not_shown_in_status_bar(self):
        """各站点抓到第几页只在内存/日志里记，不在底部状态栏逐站刷文字。"""
        self._write_sites([self._local_site("甲站"), self._local_site("乙站")])
        w = self.window
        self._wait_search("测试")
        self.assertIn("甲站", w._site_status)
        self.assertIn("乙站", w._site_status)
        self.assertNotIn("｜", w.status_label.text())
        self.assertNotIn("甲站", w.status_label.text())

    def test_nav_tab_in_site_manager(self):
        from core.fetcher import Fetcher
        from ui.nav_tab import NavTab
        from ui.site_manager import SiteManagerDialog

        tmp = tempfile.TemporaryDirectory()
        try:
            storage = Storage(tmp.name)
            dlg = SiteManagerDialog(storage, Fetcher(storage.load_settings()), self.app.activeWindow())
            self.assertEqual(dlg.tabs.count(), 3)
            self.assertEqual(dlg.tabs.tabText(2), "导航站爬引")
            nav = dlg.nav_tab
            self.assertIsInstance(nav, NavTab)
            self.assertGreaterEqual(nav.src_table.rowCount(), 1)
            self.assertTrue(nav.auto_box.isChecked())
            nav.close()
            dlg.close()
        finally:
            tmp.cleanup()

    def test_nav_source_rules_dialog_and_rule_column(self):
        from core.fetcher import Fetcher
        from core.nav_crawler import NavSource
        from ui.nav_tab import C_RULE, NavTab, _SourceDialog

        tmp = tempfile.TemporaryDirectory()
        try:
            storage = Storage(tmp.name)
            src = NavSource(name="规则源", url="https://rules.test/",
                            include="磁力", exclude="影视")
            dlg = _SourceDialog(src)
            built = dlg.build_source()
            self.assertEqual(built.include, "磁力")
            self.assertEqual(built.exclude, "影视")
            dlg.close()

            nav = NavTab(storage, Fetcher(storage.load_settings()))
            self.assertGreaterEqual(nav.src_table.columnCount(), 6)
            rules = [nav.src_table.item(r, C_RULE).text() for r in range(nav.src_table.rowCount())]
            # 默认配置里张飞灯塔索引源带「只保留 磁力搜索」规则
            self.assertTrue(any("磁力搜索" in t for t in rules), rules)
            self.assertIn("全局剔除", nav.status_label.text())
            nav.close()
        finally:
            tmp.cleanup()


    def test_context_menu_has_single_row_actions(self):
        from unittest import mock

        from ui.main_window import COL_TITLE

        self._write_sites([self._local_site("甲站")])
        self._wait_search("测试")
        w = self.window
        captured: list[str] = []

        class FakeMenu:
            def __init__(self, *args, **kwargs):
                self.actions_list = []

            def addSection(self, text):
                return None

            def addAction(self, text, *args, **kwargs):
                captured.append(text)
                act = mock.Mock()
                act.text.return_value = text
                return act

            def addSeparator(self):
                return None

            def exec(self, *args, **kwargs):
                return None

        with mock.patch("ui.main_window.QMenu", FakeMenu):
            pos = w.table.visualItemRect(w.table.item(0, COL_TITLE)).center()
            w._show_context_menu(pos)
        self.assertIn("复制磁力链接", captured)
        self.assertIn("复制标题", captured)
        self.assertIn("磁力预览（查看文件与截图）", captured)
        self.assertTrue(any("下载" in t for t in captured))

    def test_preview_button_and_dialog(self):
        from PySide6.QtCore import QBuffer, QByteArray
        from PySide6.QtGui import QColor, QPixmap
        from PySide6.QtWidgets import QPushButton

        from core.models import MagnetResult
        from core.preview import PreviewInfo
        from ui.main_window import COL_ACTION, COL_TITLE
        from ui.preview_dialog import PreviewDialog

        self._write_sites([self._local_site("甲站")])
        self._wait_search("测试")
        w = self.window
        cell = w.table.cellWidget(0, COL_ACTION)
        buttons = {b.text(): b for b in cell.findChildren(QPushButton)}
        self.assertEqual(set(buttons), {"复制", "下载", "内容", "原站"})  # 行内高频操作 + 查看内部内容

        # 对话框逻辑：直接喂给回调，不访问外网
        result = MagnetResult("演示资源.mkv", magnet="magnet:?xt=urn:btih:" + "a" * 40, site="甲站")
        dlg = PreviewDialog(result, start=False)
        dlg._on_meta(PreviewInfo(
            True, name="演示合集", file_type="folder", size_bytes=276445467, count=3,
            screenshots=["https://img.test/1.jpg"],
        ))
        self.assertIn("演示合集", dlg.info_label.text())
        self.assertIn("文件夹 / 合集", dlg.info_label.text())
        self.assertIn("MB", dlg.info_label.text())
        self.assertIn("文件数：3", dlg.info_label.text())

        pix = QPixmap(20, 20)
        pix.fill(QColor("red"))
        ba = QByteArray()
        buf = QBuffer(ba)
        buf.open(QBuffer.OpenModeFlag.WriteOnly)
        pix.save(buf, "PNG")
        buf.close()
        dlg._on_image(bytes(ba))
        self.assertEqual(dlg._images_layout.count(), 1)
        self.assertIn("已加载 1 张截图", dlg.status_label.text())

        dlg._on_meta(PreviewInfo(False, error="resource not found"))
        self.assertIn("无法获取预览", dlg.info_label.text())
        dlg.close()

        # 通过右键/预览入口打开预览窗口（这里用假窗口验证调用链）
        from unittest import mock

        class FakeSignal:
            def connect(self, *args):
                return None

        class FakeDialog:
            def __init__(self, result, proxy="", parent=None, **kwargs):
                self.result = result
                self.finished = FakeSignal()

            def setAttribute(self, *args):
                return None

            def show(self):
                return None

            def raise_(self):
                return None

        with mock.patch("ui.main_window.PreviewDialog", FakeDialog):
            w.preview_magnet(0)
        self.assertEqual(len(w._preview_dialogs), 1)
        self.assertIn("正在预览", w.status_label.text())
        w._preview_dialogs.clear()

        # 没有磁力链接的结果点了预览只给提示，不弹窗
        w.results[0].magnet = ""
        before = len(w._preview_dialogs)
        w.preview_magnet(0)
        self.assertEqual(len(w._preview_dialogs), before)
        self.assertIn("没有磁力链接", w.status_label.text())

    def test_export_results_csv_and_json(self):
        from unittest import mock

        self._write_sites([self._local_site("甲站")])
        self._wait_search("测试")
        w = self.window
        csv_path = Path(self.tmp.name) / "导出.csv"
        with mock.patch("ui.main_window.QFileDialog.getSaveFileName", return_value=(str(csv_path), "")):
            w.export_results("csv")
        self.assertTrue(csv_path.is_file())
        self.assertIn("已导出 2 条", w.status_label.text())
        text = csv_path.read_text(encoding="utf-8-sig")
        self.assertIn("名称,磁力链接,格式,大小,时间,来源,相关度,详情页,原站", text)
        self.assertIn("测试电影 2024 1080p 中字", text)

        json_path = Path(self.tmp.name) / "导出.json"
        with mock.patch("ui.main_window.QFileDialog.getSaveFileName", return_value=(str(json_path), "")):
            w.export_results("json")
        self.assertTrue(json_path.is_file())
        import json as _json

        data = _json.loads(json_path.read_text(encoding="utf-8"))
        self.assertEqual(data["keyword"], "测试")
        self.assertEqual(data["count"], 2)
        self.assertIn("format", data["results"][0])
        self.assertEqual(data["results"][0]["site"], "甲站")

    def test_site_health_check_all_enabled(self):
        from ui.site_manager import COL_STATUS, SiteManagerDialog

        self.storage.save_sites([self._local_site("甲站")])
        dlg = SiteManagerDialog(self.storage, self.window.fetcher, self.window)
        self.assertEqual(dlg.table.columnCount(), 5)
        dlg._check_health()
        worker = dlg._health_worker
        self.assertIsNotNone(worker)
        loop = QEventLoop()
        worker.finished.connect(loop.quit)
        QTimer.singleShot(10000, loop.quit)
        loop.exec()
        self.app.processEvents()
        status = dlg.table.item(0, COL_STATUS).text()
        self.assertTrue(status.startswith("✓"), status)
        self.assertIn("2 条", status)
        self.assertIn("检测完成：1 个启用站点中 1 个能返回结果", dlg.busy_label.text())
        self.assertTrue(dlg.health_btn.isEnabled())
        dlg.close()

    def test_settings_proxy_test_and_fallback(self):
        from ui.settings_dialog import SettingsDialog

        dlg = SettingsDialog(self.window.settings, self.window)
        self.assertTrue(dlg.proxy_fallback_chk.isChecked())
        dlg.proxy_fallback_chk.setChecked(False)
        self.assertFalse(dlg.result_settings().proxy_fallback)
        dlg._on_proxy_tested(True, "代理可用（TCP 2ms，经代理外网请求 HTTP 204）")
        self.assertIn("代理可用", dlg.proxy_status_label.text())
        self.assertTrue(dlg.proxy_test_btn.isEnabled())
        dlg.close()

    def test_settings_dedupe_option_toggles_merge_and_show_all(self):
        from unittest import mock
        from core.models import MagnetResult
        from ui.settings_dialog import SettingsDialog

        w = self.window
        s0 = SettingsDialog(w.settings).result_settings()
        self.assertFalse(s0.dedupe)
        w._raw_results = [
            MagnetResult("流浪地球.2019.1080p.mkv", size="2.0 GB", site="甲站",
                         magnet="magnet:?xt=urn:btih:" + "a" * 40, infohash="a" * 40),
            MagnetResult("流浪地球 2019 1080p mp4", size="2.05 GB", site="乙站",
                         magnet="magnet:?xt=urn:btih:" + "b" * 40, infohash="b" * 40),
            MagnetResult("三体 全集 1080p", size="5.0 GB", site="甲站",
                         magnet="magnet:?xt=urn:btih:" + "c" * 40, infohash="c" * 40),
        ]
        w._dedupe = False
        w._rebuild_from_raw()
        self.assertEqual(len(w.results), 3)

        # 设置里打开「是否合并同类项」并保存 → 主窗口合并，工具栏勾选同步
        merged_s = SettingsDialog(w.settings)
        merged_s.dedupe_chk.setChecked(True)
        new_s = merged_s.result_settings()
        merged_s.close()
        self.assertTrue(new_s.dedupe)
        with mock.patch("ui.main_window.SettingsDialog") as cls:
            cls.return_value.exec.return_value = 1
            cls.return_value.result_settings.return_value = new_s
            w.open_settings()
        self.assertTrue(w.dedupe_chk.isChecked())
        self.assertEqual(len(w.results), 2)
        self.assertTrue(self.storage.load_settings().dedupe)

        # 设置里关掉「是否合并同类项」→ 显示全部原始条目
        off_s = SettingsDialog(self.storage.load_settings())
        off_s.dedupe_chk.setChecked(False)
        new_off = off_s.result_settings()
        off_s.close()
        with mock.patch("ui.main_window.SettingsDialog") as cls:
            cls.return_value.exec.return_value = 1
            cls.return_value.result_settings.return_value = new_off
            w.open_settings()
        self.assertFalse(w.dedupe_chk.isChecked())
        self.assertEqual(len(w.results), 3)

        # 缓存里也带原始结果：载入缓存后再切换合并开关同样能展开全部
        w.dedupe_chk.setChecked(True)
        self.assertEqual(len(w.results), 2)
        w._write_cache(completed=True, force=True)
        w.load_cached_results()
        self.assertEqual(len(w.results), 2)
        w.dedupe_chk.setChecked(False)
        self.assertEqual(len(w.results), 3)

    def test_right_click_standard_menus_are_chinese(self):
        from PySide6.QtWidgets import QLineEdit, QPlainTextEdit

        le = QLineEdit("测试文字")
        menu = le.createStandardContextMenu()
        texts = [a.text() for a in menu.actions() if not a.isSeparator()]
        menu.close()
        joined = " ".join(texts)
        for en in ("Undo", "Redo", "Cut", "Copy", "Paste", "Select All"):
            self.assertNotIn(en, joined)
        for zh in ("复制", "粘贴", "全选", "剪切"):
            self.assertIn(zh, joined)

        pe = QPlainTextEdit("日志内容")
        pmenu = pe.createStandardContextMenu()
        ptexts = " ".join(a.text() for a in pmenu.actions() if not a.isSeparator())
        pmenu.close()
        self.assertNotIn("Copy", ptexts)
        self.assertNotIn("Paste", ptexts)
        self.assertIn("复制", ptexts)

        # 表格里的自定义右键菜单也保持中文（用假菜单避免 exec 阻塞）
        from unittest import mock

        from ui.main_window import COL_TITLE

        w = self.window
        from core.models import MagnetResult

        w.results = [MagnetResult("测试资源", magnet="magnet:?xt=urn:btih:" + "a" * 40)]
        w._rebuild_table()
        captured: list[str] = []

        class FakeMenu:
            def __init__(self, *args, **kwargs):
                pass

            def addSection(self, text):
                captured.append(text)

            def addAction(self, text, *args, **kwargs):
                captured.append(text)
                return mock.Mock()

            def addSeparator(self):
                return None

            def exec(self, *args, **kwargs):
                return None

        with mock.patch("ui.main_window.QMenu", FakeMenu):
            pos = w.table.visualItemRect(w.table.item(0, COL_TITLE)).center()
            w._show_context_menu(pos)
        self.assertIn("复制磁力链接", captured)
        self.assertIn("复制标题", captured)
        self.assertFalse(any(t in ("Copy", "Paste", "Select All") for t in captured))

    def test_multi_sort_band_priority_and_main_combos(self):
        from core.models import MagnetResult
        from core.ranking import rule_weights, sort_results_multi

        self.assertEqual(rule_weights(2), [0.62, 0.38])
        self.assertEqual(rule_weights(3), [0.52, 0.31, 0.17])

        def mk(title, size, score, n):
            r = MagnetResult(title, size=size, magnet="magnet:?xt=urn:btih:" + str(n) * 40)
            r.extra["score"] = score
            return r

        a_small = mk("流浪地球 小体积版.mkv", "2 GB", 95.0, 1)
        a_big = mk("【字幕组】流浪地球 大体积版.mkv", "8 GB", 91.0, 2)
        b_huge = mk("流浪地球前传 纪录片.mkv", "50 GB", 85.0, 3)
        c_mid = mk("流浪地球 中体积版.mkv", "4 GB", 87.0, 4)
        # 相关度很低（20%）的超大文件：不应仅靠体积压过相关度高的条目
        junk_huge = mk("无关打包素材", "500 GB", 20.0, 9)

        rows = [a_small, a_big, b_huge, c_mid, junk_huge]
        # keyword 留空以保留上面手工指定的分数，专测加权算法本身
        ordered = sort_results_multi(rows, [("relevance", True), ("size", True)], "")
        # 不再硬卡 90% 门槛：85% 但 50GB 的大文件能排到最前，2GB 小文件沉到相关组最后
        self.assertEqual(ordered[0], b_huge)
        self.assertEqual(ordered[1], a_big)
        self.assertLess(ordered.index(a_small), ordered.index(junk_huge))
        self.assertLess(ordered.index(c_mid), ordered.index(junk_huge))
        self.assertEqual(ordered[-1], junk_huge)
        # 每条结果带综合分与权重明细，供界面悬停展示
        self.assertIn("rank_score", b_huge.extra)
        self.assertIn("相关度62%", b_huge.extra["rank_weight_desc"])

        # 缺少大小的条目统一沉到最后，不挤在大文件中间
        no_size = mk("无大小信息", "", 99.0, 10)
        self.assertEqual(
            sort_results_multi([no_size, a_small], [("relevance", True), ("size", True)], "")[-1],
            no_size,
        )

        # 第 1 优先换成大小：大小权重 65% 主导；大小相同的再靠相关度拉开
        s1 = mk("甲 大.mkv", "4 GB", 20, 5)
        s2 = mk("乙 小.mkv", "4 GB", 95, 6)
        ordered2 = sort_results_multi([s1, s2], [("size", True), ("relevance", True)], "")
        self.assertEqual(ordered2, [s2, s1])

        # 不使用网站默认顺序：空规则或同大小并列时，都按自己的相关度算法排，不按传入先后
        p_low = mk("低分.mkv", "2 GB", 30, 7)
        p_high = mk("高分.mkv", "2 GB", 96, 8)
        self.assertEqual(sort_results_multi([p_low, p_high], [], ""), [p_high, p_low])
        self.assertEqual(
            sort_results_multi([p_low, p_high], [("size", True)], ""), [p_high, p_low]
        )

        # 主界面直接操作下拉框：第 1 优先、第 2 优先一目了然
        w = self.window
        w.results = [b_huge, a_small, a_big]
        self.assertEqual(w.sort_combo1.currentData(), "relevance")
        self.assertEqual(w.sort_combo2.currentData(), "size")
        self.assertEqual(w._sort_rules[0][0], "relevance")

        w.sort_combo2.setCurrentIndex(w.sort_combo2.findData("date"))
        self.assertEqual(w._sort_rules[0][0], "relevance")
        self.assertEqual(w._sort_rules[1][0], "date")
        self.assertIn("·2", w.table.horizontalHeaderItem(4).text())  # 时间列标第 2 优先

        # 把第 1 优先改成大小：原来第 2 优先若同为大小会被去重，不出现两个主键
        w.sort_combo1.setCurrentIndex(w.sort_combo1.findData("size"))
        self.assertEqual(w._sort_key, "size")
        self.assertEqual([k for k, _ in w._sort_rules].count("size"), 1)
        self.assertEqual(w.sort_combo1.currentData(), "size")

        # 持久化与设置弹窗往返保留多条件排序
        w.sort_combo1.setCurrentIndex(w.sort_combo1.findData("relevance"))
        w.sort_combo2.setCurrentIndex(w.sort_combo2.findData("size"))
        loaded = self.storage.load_settings()
        self.assertEqual([r[0] for r in loaded.sort_rules], ["relevance", "size"])
        from ui.settings_dialog import SettingsDialog

        dlg = SettingsDialog(loaded)
        self.assertEqual(dlg.result_settings().sort_rules, loaded.sort_rules)
        dlg.close()

        # 主界面「启用评权排序」大勾选框：不勾选只是不加权，下拉框/表头仍能按大小、名称、相关度、时间直接排
        w = self.window
        w._sort_rules = [("relevance", True), ("size", True)]
        w._keyword = ""
        site_order = [
            MagnetResult("乙文件", size="300 MB", date="2024-01-03", magnet="magnet:?xt=urn:btih:" + "a" * 40),
            MagnetResult("甲文件", size="30 GB", date="2024-01-01", magnet="magnet:?xt=urn:btih:" + "b" * 40),
            MagnetResult("丙文件", size="3 GB", date="2024-01-02", magnet="magnet:?xt=urn:btih:" + "c" * 40),
        ]
        for i, r in enumerate(site_order):
            r.extra["_seq"] = i
        w.results = list(site_order)

        # 取消评权：排序控件保持可用，直接按当前所选条件排（关键词为空按已有分数/大小）
        w.weight_sort_chk.setChecked(False)
        self.assertFalse(w._weight_sort_enabled)
        self.assertTrue(w.sort_combo1.isEnabled())
        self.assertTrue(w.order_btn.isEnabled())
        self.assertIn("直接排序", w._sort_summary_text())
        self.assertFalse(self.storage.load_settings().weight_sort)
        # 清掉加权产生的排序分标记，直接按相关度分数 + 大小
        for r in w.results:
            r.extra["score"] = 50
        w._resort_and_rebuild()
        self.assertEqual([r.title for r in w.results], ["甲文件", "丙文件", "乙文件"])

        # 第 1 优先改成大小：严格按实际大小排，不受相关度干扰
        idx_size = w.sort_combo1.findData("size")
        w.sort_combo1.setCurrentIndex(idx_size)
        self.assertEqual([r.title for r in w.results], ["甲文件", "丙文件", "乙文件"])
        # 升降序按钮可切换为按大小升序
        w._toggle_order()
        self.assertEqual([r.title for r in w.results], ["乙文件", "丙文件", "甲文件"])
        w._toggle_order()

        # 第 1 优先改成名称、时间：都按真实字段值排
        w.sort_combo1.setCurrentIndex(w.sort_combo1.findData("title"))
        titles_sorted = sorted(["乙文件", "甲文件", "丙文件"])
        self.assertEqual([r.title for r in w.results], titles_sorted)
        w.sort_combo1.setCurrentIndex(w.sort_combo1.findData("date"))
        self.assertEqual([r.title for r in w.results], ["乙文件", "丙文件", "甲文件"])
        # 点表头在关评权时也能把大小提为第 1 优先
        from ui.main_window import _COL_SORT_KEY
        size_col = next(c for c, k in _COL_SORT_KEY.items() if k == "size")
        w._sort_desc = True
        w._on_header_clicked(size_col)
        self.assertEqual(w._sort_key, "size")
        self.assertEqual([r.title for r in w.results], ["甲文件", "丙文件", "乙文件"])

        # 勾上评权：恢复综合加权排序
        w._sort_rules = [("relevance", True), ("size", True)]
        for r, s in zip(w.results, (10, 95, 30)):
            r.extra["score"] = s
        w.weight_sort_chk.setChecked(True)
        self.assertTrue(w._weight_sort_enabled)
        self.assertIn("rank_score", w.results[0].extra)
        self.assertTrue(self.storage.load_settings().weight_sort)
        dlg2 = SettingsDialog(self.storage.load_settings())
        self.assertTrue(dlg2.result_settings().weight_sort)
        dlg2.close()


    def test_band_gap_dividers_and_jump_controls(self):
        from PySide6.QtCore import QItemSelectionModel
        from core.models import MagnetResult
        from core.ranking import sort_results_multi
        from ui.main_window import COL_TITLE

        w = self.window
        w._sort_rules = [("relevance", True)]  # 单独按相关度降序时保留分段带
        w._keyword = ""
        w._page_size = 2
        specs = [("甲", "1 GB", 95), ("乙", "3 GB", 92), ("丙", "5 GB", 85), ("丁", "2 GB", 75), ("戊", "4 GB", 30)]
        rows = []
        for i, (t, s, sc) in enumerate(specs):
            r = MagnetResult(f"{t}.mkv", size=s, magnet="magnet:?xt=urn:btih:" + str(i + 1) * 40)
            r.extra["score"] = sc
            rows.append(r)
        w.results = sort_results_multi(rows, w._sort_rules, "")
        w._page = 1
        w._rebuild_table()

        # 第 1 页两条都在 90~100 档，无分隔带；档位下拉框能列出所有档并跳到起始页
        self.assertEqual(w.table.rowCount(), 2)
        self.assertTrue(w.band_jump_combo.isVisible() or not w.band_jump_combo.isHidden())
        idx_p2 = next(
            i for i in range(w.band_jump_combo.count())
            if w.band_jump_combo.itemData(i) == 2 and "80%~90%" in w.band_jump_combo.itemText(i)
        )
        w._on_band_jump_activated(idx_p2)
        self.assertEqual(w._page, 2)

        # 第 2 页跨了 80~90 和 70~80 两档：中间插一条不可选中的空隙带，且不占用结果下标
        self.assertEqual(w.table.rowCount(), 3)
        self.assertEqual(w._global_index(0), 2)
        self.assertEqual(w._global_index(1), -1)
        self.assertEqual(w._global_index(2), 3)
        self.assertIn("70%~80%", w.table.item(1, COL_TITLE).text())

        sm = w.table.selectionModel()
        w.table.selectRow(0)
        sm.select(
            w.table.model().index(2, 0),
            QItemSelectionModel.SelectionFlag.Select | QItemSelectionModel.SelectionFlag.Rows,
        )
        self.assertEqual(w._selected_rows(), [2, 3])

        # 双击空隙行不会误复制相邻资源
        before = w.status_label.text()
        w._on_double_click(1, COL_TITLE)
        self.assertEqual(w.status_label.text(), before)

        # 页码直接跳转输入框
        w.page_jump_spin.setValue(3)
        w._jump_to_spin_page()
        self.assertEqual(w._page, 3)
        self.assertEqual(w.table.item(0, COL_TITLE).text(), "戊.mkv")

        # 第 1 优先改为大小时，不出现相关度档位空隙，也隐藏档位跳转
        w._sort_key = "size"
        w._after_sort_rules_changed()
        self.assertTrue(w.band_jump_combo.isHidden())

        # 综合加权模式（相关度 + 大小）：不硬分档、不插分隔行，表格行全是真实结果，仍可跳页
        w._sort_rules = [("relevance", True), ("size", True)]
        w._page_size = 2
        w._page = 1
        w._apply_sort()
        w._rebuild_table()
        self.assertEqual(w.table.rowCount(), 2)
        self.assertTrue(w.band_jump_combo.isHidden())
        self.assertFalse(hasattr(w, "_row_to_result"))
        self.assertTrue(all(w._global_index(r) >= 0 for r in range(w.table.rowCount())))


    def test_detail_content_dialog_and_row_button(self):
        from PySide6.QtWidgets import QPushButton

        from core.detail_info import DetailContent, DetailFile
        from core.models import MagnetResult
        from ui.detail_dialog import DetailContentDialog

        r = MagnetResult(
            "测试合集", size="10 GB", detail_url="https://example.com/d/1",
            magnet="magnet:?xt=urn:btih:" + "f" * 40, site="测试站",
        )
        dlg = DetailContentDialog(r)
        info = DetailContent(
            ok=True, from_site=True, title="测试合集", file_count=3, infohash="f" * 40,
            files=[
                DetailFile("目录/中.mkv", "2 GB", 2 * 1024**3),
                DetailFile("目录/大.mkv", "20 GB", 20 * 1024**3),
                DetailFile("目录/字幕.srt", "80 KB", 80 * 1024),
            ],
            meta={"发布日期": "2026-01-01"},
        )
        dlg.apply_content(info)
        self.assertEqual(dlg.file_tree.topLevelItemCount(), 3)
        # 大小降序：20 GB 在最上面（按字节排而不是字符串）
        self.assertEqual(dlg.file_tree.topLevelItem(0).text(0), "目录/大.mkv")
        self.assertEqual(dlg.tabs.tabText(0), "内部文件列表 (3)")

        # 筛选：只留 srt
        from PySide6.QtGui import QGuiApplication

        dlg.filter_edit.setText("srt")
        self.assertEqual(dlg.file_tree.topLevelItemCount(), 1)
        self.assertIn("筛选出 1", dlg.count_label.text())
        dlg._copy_file_list()
        self.assertIn("字幕.srt", QGuiApplication.clipboard().text())
        dlg.filter_edit.clear()
        self.assertEqual(dlg.file_tree.topLevelItemCount(), 3)
        dlg.accept()

        # 无详情页的结果：自动切到说明页并显示解释
        r2 = MagnetResult("接口站条目", size="3 GB")
        dlg2 = DetailContentDialog(r2)
        dlg2.apply_content(fetch_detail_content_local(r2))
        self.assertEqual(dlg2.tabs.currentIndex(), 1)
        dlg2.accept()

        # 主窗口每行操作列有「内容」按钮，点开后无详情页的直接本地展示且不崩
        w = self.window
        w.results = [r2]
        cell = w._make_action_cell(0)
        labels = [b.text() for b in cell.findChildren(QPushButton)]
        self.assertEqual(labels, ["复制", "下载", "内容", "原站"])
        w.show_result_content(0)
        self.assertEqual(len(w._detail_dialogs), 1)
        d = w._detail_dialogs[0]
        self.assertTrue(d.refresh_btn.isEnabled())  # 本地加载立即完成
        d.accept()
        self.assertEqual(w._detail_dialogs, [])


def fetch_detail_content_local(r):
    from core.detail_info import fetch_detail_content

    class _NeverFetch:
        def fetch(self, *a, **k):
            raise AssertionError("无 detail_url 时不应发起网络请求")

    return fetch_detail_content(r, None, _NeverFetch())


if __name__ == "__main__":
    unittest.main(verbosity=2)
