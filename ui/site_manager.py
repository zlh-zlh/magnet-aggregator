"""后台管理对话框：站点管理（增删改、文件/粘贴/网址探测导入） + 运行日志搜索。"""
from __future__ import annotations

from dataclasses import replace

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QAbstractItemView,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from core.engine import SearchEngine, SiteSearchOutcome
from core.fetcher import Fetcher
from core.logger import get_logger
from core.models import SiteConfig
from core.probe import ProbeResult
from core.storage import Storage
from ui.log_viewer import LogViewer
from ui.nav_tab import NavTab
from ui.site_editor import SiteEditorDialog
from ui.workers import ProbeWorker, SiteHealthWorker

log = get_logger("ui")

COL_ENABLED, COL_NAME, COL_URL, COL_MODE, COL_STATUS = range(5)


def _format_preview(rows: list[dict]) -> str:
    lines: list[str] = []
    for r in rows:
        lines.append(f"{r.get('title', '')}  |  {r.get('size') or '-'}  |  {r.get('date') or '-'}")
        mag = r.get("magnet") or ""
        lines.append("    " + (mag[:90] + ("…" if len(mag) > 90 else "") if mag else "（无磁力链接）"))
    return "\n".join(lines)


class _PasteDialog(QDialog):
    """粘贴导入：接受 JSON 或逐行文本。"""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("粘贴导入站点")
        self.resize(620, 400)
        lay = QVBoxLayout(self)
        tip = QLabel(
            "支持两种格式：\n"
            "1. JSON：站点配置数组，每项含 name、search_url、parse 等字段（导出的 sites.json 可直接贴进来）；\n"
            "2. 逐行文本：每行「名称 | 搜索地址」，例如：某站点 | https://xxx.com/search?q={keyword}"
        )
        tip.setWordWrap(True)
        tip.setObjectName("hintLabel")
        lay.addWidget(tip)
        self.edit = QPlainTextEdit()
        self.edit.setPlaceholderText("在这里粘贴…")
        lay.addWidget(self.edit, 1)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.button(QDialogButtonBox.Ok).setText("导入")
        buttons.button(QDialogButtonBox.Cancel).setText("取消")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        lay.addWidget(buttons)

    def text(self) -> str:
        return self.edit.toPlainText()


class SiteManagerDialog(QDialog):
    def __init__(self, storage: Storage, fetcher: Fetcher, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("后台管理")
        self.resize(1000, 660)
        self.storage = storage
        self.fetcher = fetcher
        self.sites: list[SiteConfig] = storage.load_sites()
        self._probe_worker: ProbeWorker | None = None
        self._health_worker: SiteHealthWorker | None = None
        self._health_status: dict[str, tuple[str, str, str]] = {}
        self._loading = False
        self._build()
        self._reload_table()

    # ---------- 界面 ----------
    def _build(self) -> None:
        root = QVBoxLayout(self)
        self.tabs = QTabWidget()
        root.addWidget(self.tabs, 1)

        # ===== 站点管理页 =====
        page = QWidget()
        lay = QVBoxLayout(page)
        tip = QLabel(
            "这里管理聚合的磁力搜索站点：导入或添加后，勾选「启用」的站点会一起参与搜索。"
            "修改会即时保存到 data/sites.json。"
        )
        tip.setObjectName("hintLabel")
        tip.setWordWrap(True)
        lay.addWidget(tip)

        self.table = QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels(["启用", "站点名称", "搜索地址", "解析", "状态"])
        self.table.verticalHeader().setVisible(False)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
        hh = self.table.horizontalHeader()
        hh.setSectionResizeMode(COL_ENABLED, QHeaderView.ResizeToContents)
        hh.setSectionResizeMode(COL_NAME, QHeaderView.Interactive)
        hh.setSectionResizeMode(COL_URL, QHeaderView.Stretch)
        hh.setSectionResizeMode(COL_MODE, QHeaderView.ResizeToContents)
        hh.setSectionResizeMode(COL_STATUS, QHeaderView.Interactive)
        self.table.setColumnWidth(COL_NAME, 160)
        self.table.setColumnWidth(COL_STATUS, 190)
        self.table.itemChanged.connect(self._on_item_changed)
        self.table.itemDoubleClicked.connect(lambda _item: self._edit_selected())
        lay.addWidget(self.table, 1)

        btns = QHBoxLayout()
        self.add_btn = QPushButton("添加站点")
        self.add_btn.clicked.connect(self._add)
        self.edit_btn = QPushButton("编辑")
        self.edit_btn.clicked.connect(self._edit_selected)
        self.del_btn = QPushButton("删除")
        self.del_btn.clicked.connect(self._delete_selected)
        self.up_btn = QPushButton("上移")
        self.up_btn.clicked.connect(lambda: self._move_selected(-1))
        self.down_btn = QPushButton("下移")
        self.down_btn.clicked.connect(lambda: self._move_selected(1))
        for b in (self.add_btn, self.edit_btn, self.del_btn, self.up_btn, self.down_btn):
            btns.addWidget(b)
        self.health_btn = QPushButton("检测可用性")
        self.health_btn.setToolTip("对所有启用的站点各请求一次第 1 页，看哪些还能返回结果")
        self.health_btn.clicked.connect(self._check_health)
        btns.addWidget(self.health_btn)
        btns.addStretch(1)
        self.import_btn = QPushButton("导入文件")
        self.import_btn.clicked.connect(self._import_file)
        self.paste_btn = QPushButton("粘贴导入")
        self.paste_btn.clicked.connect(self._paste_import)
        self.probe_btn = QPushButton("探测导入")
        self.probe_btn.setToolTip("输入一个网站地址，自动找搜索表单并猜解析规则，生成站点配置初稿")
        self.probe_btn.clicked.connect(self._probe_import)
        self.export_btn = QPushButton("导出")
        self.export_btn.clicked.connect(self._export)
        for b in (self.import_btn, self.paste_btn, self.probe_btn, self.export_btn):
            btns.addWidget(b)
        lay.addLayout(btns)

        self.busy_label = QLabel("")
        self.busy_label.setObjectName("hintLabel")
        self.busy_label.setWordWrap(True)
        lay.addWidget(self.busy_label)
        self.tabs.addTab(page, "站点管理")

        # ===== 运行日志页 =====
        log_page = QWidget()
        ll = QVBoxLayout(log_page)
        ll.setContentsMargins(0, 8, 0, 0)
        log_tip = QLabel(
            "每次搜索对每个站点的请求地址、解析条数、耗时、失败原因都记在这里。"
            "出了问题先在这里搜关键词（比如站点名、失败、超时）排查。"
        )
        log_tip.setObjectName("hintLabel")
        log_tip.setWordWrap(True)
        ll.addWidget(log_tip)
        self.log_viewer = LogViewer()
        ll.addWidget(self.log_viewer, 1)
        self.tabs.addTab(log_page, "运行日志")

        # ===== 导航站爬引页 =====
        self.nav_tab = NavTab(
            self.storage, self.fetcher,
            on_sites_changed=self._reload_sites_from_disk,
            parent=self,
        )
        self.tabs.addTab(self.nav_tab, "导航站爬引")
        self.tabs.currentChanged.connect(self._on_tab_changed)

        footer = QHBoxLayout()
        footer.addStretch(1)
        close_btn = QPushButton("关闭")
        close_btn.clicked.connect(self.accept)
        footer.addWidget(close_btn)
        root.addLayout(footer)

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        self.log_viewer.reload()

    def _on_tab_changed(self, index: int) -> None:
        if index == 1:
            self.log_viewer.reload()
        elif index == 2:
            self.nav_tab.reload()

    def _reload_sites_from_disk(self) -> None:
        self.sites = self.storage.load_sites()
        self._reload_table()
        log.info("导航站爬引后已刷新站点列表，当前 %d 个站点", len(self.sites))

    # ---------- 表格 ----------
    def _reload_table(self) -> None:
        self._loading = True
        self.table.setRowCount(len(self.sites))
        for i, s in enumerate(self.sites):
            chk = QTableWidgetItem()
            chk.setFlags(Qt.ItemIsUserCheckable | Qt.ItemIsEnabled | Qt.ItemIsSelectable)
            chk.setCheckState(Qt.Checked if s.enabled else Qt.Unchecked)
            self.table.setItem(i, COL_ENABLED, chk)
            name_item = QTableWidgetItem(s.name)
            if s.note:
                name_item.setToolTip(s.note)
            self.table.setItem(i, COL_NAME, name_item)
            url_item = QTableWidgetItem(s.search_url)
            url_item.setToolTip(s.search_url)
            self.table.setItem(i, COL_URL, url_item)
            mode = "正则" if (s.parse.mode or "css").lower() == "regex" else "CSS"
            self.table.setItem(i, COL_MODE, QTableWidgetItem(mode))
            status_text, status_color, status_tip = self._health_status.get(s.name, ("", "", ""))
            status_item = QTableWidgetItem(status_text)
            if status_color:
                status_item.setForeground(QColor(status_color))
            if status_tip:
                status_item.setToolTip(status_tip)
            self.table.setItem(i, COL_STATUS, status_item)
        self._loading = False

    def _selected_row(self) -> int:
        rows = self.table.selectionModel().selectedRows()
        return rows[0].row() if rows else -1

    def _select_row(self, row: int) -> None:
        if 0 <= row < self.table.rowCount():
            self.table.selectRow(row)

    def _persist(self) -> None:
        self.storage.save_sites(self.sites)

    def _on_item_changed(self, item: QTableWidgetItem) -> None:
        if self._loading or item.column() != COL_ENABLED:
            return
        row = item.row()
        if 0 <= row < len(self.sites):
            self.sites[row].enabled = item.checkState() == Qt.Checked
            self._persist()
            log.info("站点「%s」已%s", self.sites[row].name, "启用" if self.sites[row].enabled else "停用")

    # ---------- 增删改 ----------
    def _add(self) -> None:
        dlg = SiteEditorDialog(None, self.fetcher, "添加站点", self)
        if dlg.exec() == QDialog.Accepted:
            cfg = dlg.build_config()
            self.sites.append(cfg)
            self._persist()
            self._reload_table()
            self._select_row(len(self.sites) - 1)
            log.info("添加站点「%s」：%s", cfg.name, cfg.search_url)
            self.busy_label.setText(f"已添加站点「{cfg.name}」，建议点「编辑 → 测试」确认能解析出结果")

    def _edit_selected(self) -> None:
        row = self._selected_row()
        if row < 0:
            QMessageBox.information(self, "提示", "先选中一个站点。")
            return
        dlg = SiteEditorDialog(self.sites[row], self.fetcher, "编辑站点", self)
        if dlg.exec() == QDialog.Accepted:
            cfg = dlg.build_config()
            self.sites[row] = cfg
            self._persist()
            self._reload_table()
            self._select_row(row)
            log.info("修改站点「%s」：%s", cfg.name, cfg.search_url)
            self.busy_label.setText(f"已保存站点「{cfg.name}」")

    def _delete_selected(self) -> None:
        row = self._selected_row()
        if row < 0:
            QMessageBox.information(self, "提示", "先选中一个站点。")
            return
        name = self.sites[row].name
        ret = QMessageBox.question(self, "删除站点", f"确定删除站点「{name}」吗？")
        if ret != QMessageBox.Yes:
            return
        del self.sites[row]
        self._persist()
        self._reload_table()
        log.info("删除站点「%s」", name)
        self.busy_label.setText(f"已删除站点「{name}」")

    def _move_selected(self, delta: int) -> None:
        row = self._selected_row()
        new_row = row + delta
        if row < 0 or not (0 <= new_row < len(self.sites)):
            return
        self.sites[row], self.sites[new_row] = self.sites[new_row], self.sites[row]
        self._persist()
        self._reload_table()
        self._select_row(new_row)

    # ---------- 导入导出 ----------
    def _apply_import(self, incoming: list[SiteConfig], warnings: list[str]) -> None:
        if not incoming:
            msg = "没有导入任何站点。"
            if warnings:
                msg += "\n\n" + "\n".join(warnings[:10])
            QMessageBox.warning(self, "导入结果", msg)
            return
        merged, added = self.storage.merge_sites(self.sites, incoming)
        self.sites = merged
        self._persist()
        self._reload_table()
        log.info("导入站点：识别 %d 个，新增 %d 个", len(incoming), added)
        text = f"导入完成：识别到 {len(incoming)} 个站点，新增 {added} 个"
        if added < len(incoming):
            text += f"，{len(incoming) - added} 个因搜索地址重复已跳过"
        if warnings:
            text += "\n\n" + "\n".join(warnings[:8])
            if len(warnings) > 8:
                text += f"\n…还有 {len(warnings) - 8} 条提示"
        QMessageBox.information(self, "导入结果", text)
        self.busy_label.setText(text.splitlines()[0])

    def _import_file(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self,
            "选择站点配置文件",
            str(self.storage.data_dir),
            "站点配置 (*.json *.txt);;所有文件 (*)",
        )
        if not path:
            return
        try:
            incoming, warnings = self.storage.import_sites_file(path)
        except Exception as e:
            QMessageBox.warning(self, "导入失败", f"文件解析失败：{e}")
            return
        self._apply_import(incoming, warnings)

    def _paste_import(self) -> None:
        dlg = _PasteDialog(self)
        if dlg.exec() != QDialog.Accepted:
            return
        try:
            incoming, warnings = self.storage.import_sites_text(dlg.text())
        except Exception as e:
            QMessageBox.warning(self, "导入失败", f"内容解析失败：{e}")
            return
        self._apply_import(incoming, warnings)

    def _export(self) -> None:
        if not self.sites:
            QMessageBox.information(self, "提示", "还没有站点可以导出。")
            return
        path, _ = QFileDialog.getSaveFileName(
            self,
            "导出站点配置",
            str(self.storage.data_dir / "sites_export.json"),
            "JSON 文件 (*.json)",
        )
        if not path:
            return
        try:
            self.storage.export_sites_file(self.sites, path)
        except OSError as e:
            QMessageBox.warning(self, "导出失败", str(e))
            return
        log.info("导出站点配置 %d 个到 %s", len(self.sites), path)
        self.busy_label.setText(f"已导出到 {path}")

    # ---------- 可用性检测 ----------
    _HEALTH_KEYWORD = "1080p"

    def _check_health(self) -> None:
        if self._health_worker is not None and self._health_worker.isRunning():
            return
        targets = [s for s in self.sites if s.enabled]
        if not targets:
            self.busy_label.setText("没有启用的站点可检测，先勾选要参与搜索的站点。")
            return
        self._health_status = {}
        for i, s in enumerate(self.sites):
            item = self.table.item(i, COL_STATUS)
            if item is not None:
                item.setText("检测中…" if s.enabled else "")
                item.setForeground(QColor("#64748b"))
                item.setToolTip("")
        self.health_btn.setEnabled(False)
        self.health_btn.setText("检测中…")
        self.busy_label.setText(
            f"正在检测 {len(targets)} 个启用站点（每站只请求第 1 页，关键词 {self._HEALTH_KEYWORD}），"
            "结果逐个出现在「状态」列…"
        )
        log.info("开始检测站点可用性：%d 个启用站点", len(targets))
        engine = SearchEngine(self.fetcher.settings, self.fetcher)
        # 检测只是探活，给每站设个较短超时，别让一个坏站拖住整轮
        probe_sites = [
            replace(s, timeout=min(s.timeout or 8, 8)) for s in self.sites
        ]
        worker = SiteHealthWorker(engine, probe_sites, self._HEALTH_KEYWORD, self)
        worker.site_result.connect(self._on_health_result)
        worker.done.connect(self._on_health_done)
        worker.finished.connect(self._on_health_finished)
        self._health_worker = worker
        worker.start()

    def _on_health_result(self, oc: SiteSearchOutcome) -> None:
        if oc.ok and oc.results:
            text = f"✓ {len(oc.results)} 条 · {oc.elapsed:.1f}s"
            color = "#15803d"
            tip = f"关键词「{self._HEALTH_KEYWORD}」第 1 页返回 {len(oc.results)} 条，耗时 {oc.elapsed:.2f}s"
        elif oc.ok:
            text = "△ 0 条"
            color = "#a16207"
            tip = oc.error or "页面能打开，但没解析出结果"
        else:
            err = oc.error or "请求失败"
            text = f"✗ {err[:24]}"
            color = "#b91c1c"
            tip = err
        self._health_status[oc.site] = (text, color, tip)
        for i, s in enumerate(self.sites):
            if s.name == oc.site:
                item = self.table.item(i, COL_STATUS)
                if item is not None:
                    item.setText(text)
                    item.setForeground(QColor(color))
                    item.setToolTip(tip)
                break

    def _on_health_done(self, tested: int, ok_count: int) -> None:
        self.health_btn.setEnabled(True)
        self.health_btn.setText("检测可用性")
        self.busy_label.setText(
            f"检测完成：{tested} 个启用站点中 {ok_count} 个能返回结果，详情看「状态」列"
        )
        log.info("站点可用性检测完成：%d 个有结果 / 共检测 %d 个", ok_count, tested)

    def _on_health_finished(self) -> None:
        if self._health_worker is not None:
            self._health_worker.deleteLater()
            self._health_worker = None

    def closeEvent(self, event) -> None:  # noqa: N802
        if self._health_worker is not None and self._health_worker.isRunning():
            self._health_worker.cancel()
            self._health_worker.wait(9000)
        if self._probe_worker is not None and self._probe_worker.isRunning():
            self._probe_worker.wait(1000)
        super().closeEvent(event)

    # ---------- 探测导入 ----------
    def _probe_import(self) -> None:
        if self._probe_worker is not None:
            return
        url, ok = QInputDialog.getText(
            self,
            "探测导入",
            "输入网站地址（首页或它的搜索结果页地址都行），\n会自动找搜索表单、猜解析规则：",
            text="https://",
        )
        if not ok or not url.strip() or url.strip() == "https://":
            return
        url = url.strip()
        self.probe_btn.setEnabled(False)
        self.busy_label.setText(f"正在探测 {url} …")
        log.info("开始探测网址：%s", url)
        self._probe_worker = ProbeWorker(self.fetcher, url, "1080p", self)
        self._probe_worker.done.connect(self._on_probe_done)
        self._probe_worker.finished.connect(self._on_probe_finished)
        self._probe_worker.start()

    def _on_probe_finished(self) -> None:
        if self._probe_worker is not None:
            self._probe_worker.deleteLater()
            self._probe_worker = None

    def _on_probe_done(self, result: ProbeResult) -> None:
        self.probe_btn.setEnabled(True)
        self.busy_label.setText("")
        if not result.ok or result.site is None:
            log.warning("探测失败：%s", result.message)
            QMessageBox.warning(self, "探测结果", result.message)
            return
        log.info(
            "探测完成：%s，搜索地址 %s，预览 %d 条",
            result.message, result.site.search_url, len(result.preview),
        )
        dlg = SiteEditorDialog(result.site, self.fetcher, "探测导入 — 核对后保存", self)
        dlg.test_status.setText(result.message)
        if result.preview:
            dlg.test_output.setPlainText(_format_preview(result.preview))
        if dlg.exec() == QDialog.Accepted:
            cfg = dlg.build_config()
            self.sites.append(cfg)
            self._persist()
            self._reload_table()
            self._select_row(len(self.sites) - 1)
            log.info("探测导入站点「%s」：%s", cfg.name, cfg.search_url)
            self.busy_label.setText(f"已添加站点「{cfg.name}」。勾选启用后回到主界面搜索即可。")
