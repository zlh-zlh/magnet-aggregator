"""导航站持续爬引标签页：管理种子导航站、手动/自动爬引、查看发现结果。"""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from core.fetcher import Fetcher
from core.logger import get_logger
from core.nav_crawler import DiscoveredSite, NavCrawler, NavSource
from core.storage import Storage
from ui.workers import CrawlWorker

log = get_logger("ui")

C_EN, C_NAME, C_URL, C_RULE, C_MAX, C_INT = range(6)
D_NAME, D_SOURCE, D_STATUS, D_REASON, D_URL = range(5)

_STATUS_LABEL = {
    "added": "已加入",
    "ready": "可用(未加入)",
    "duplicate": "已存在",
    "failed": "不可用",
}


class _SourceDialog(QDialog):
    def __init__(self, source: NavSource | None = None, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("添加导航源" if source is None else "编辑导航源")
        self.resize(560, 280)
        lay = QVBoxLayout(self)
        from PySide6.QtWidgets import QLineEdit
        form = QHBoxLayout()
        form.addWidget(QLabel("名称"))
        self.name_edit = QLineEdit(source.name if source else "")
        form.addWidget(self.name_edit, 1)
        lay.addLayout(form)

        form2 = QHBoxLayout()
        form2.addWidget(QLabel("地址"))
        self.url_edit = QLineEdit(source.url if source else "https://")
        form2.addWidget(self.url_edit, 2)
        lay.addLayout(form2)

        form3 = QHBoxLayout()
        form3.addWidget(QLabel("每次最多探测"))
        self.max_spin = QSpinBox()
        self.max_spin.setRange(1, 200)
        self.max_spin.setValue(source.max_sites if source else 30)
        form3.addWidget(self.max_spin)
        form3.addWidget(QLabel("个站点，更新间隔"))
        self.int_spin = QSpinBox()
        self.int_spin.setRange(1, 168)
        self.int_spin.setSuffix(" 小时")
        self.int_spin.setValue(source.interval_hours if source else 12)
        form3.addWidget(self.int_spin)
        form3.addStretch(1)
        lay.addLayout(form3)

        # 针对这个导航源的取链接规则：对 url + 链接文字 + 分类做正则匹配
        form4 = QHBoxLayout()
        form4.addWidget(QLabel("只保留匹配"))
        self.include_edit = QLineEdit(source.include if source else "")
        self.include_edit.setPlaceholderText("正则，如 磁力搜索；留空按内置规则筛选")
        form4.addWidget(self.include_edit, 1)
        lay.addLayout(form4)

        form5 = QHBoxLayout()
        form5.addWidget(QLabel("剔除匹配"))
        self.exclude_edit = QLineEdit(source.exclude if source else "")
        self.exclude_edit.setPlaceholderText("正则，如 影视|小说；留空不剔除")
        form5.addWidget(self.exclude_edit, 1)
        lay.addLayout(form5)

        rule_hint = QLabel(
            "规则对「链接地址 + 链接文字 + 所在分类」做正则匹配：填了「只保留」就是严格模式，"
            "只探测命中的链接；「剔除」命中的链接直接丢掉。另外设置里的全局剔除名单会统一跳过。"
        )
        rule_hint.setObjectName("hintLabel")
        rule_hint.setWordWrap(True)
        lay.addWidget(rule_hint)

        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.button(QDialogButtonBox.Ok).setText("保存")
        buttons.button(QDialogButtonBox.Cancel).setText("取消")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        lay.addWidget(buttons)

    def build_source(self) -> NavSource:
        return NavSource.from_dict({
            "name": self.name_edit.text().strip(),
            "url": self.url_edit.text().strip(),
            "max_sites": self.max_spin.value(),
            "interval_hours": self.int_spin.value(),
            "include": self.include_edit.text().strip(),
            "exclude": self.exclude_edit.text().strip(),
        })


class NavTab(QWidget):
    """导航站爬引页，可以单独嵌入后台管理对话框。"""

    def __init__(self, storage: Storage, fetcher: Fetcher, on_sites_changed=None, parent=None) -> None:
        super().__init__(parent)
        self.storage = storage
        self.fetcher = fetcher
        self.crawler = NavCrawler(storage, fetcher)
        self.cfg = self.crawler.load_config()
        self.on_sites_changed = on_sites_changed
        self._worker: CrawlWorker | None = None
        self._loading = False
        self._build()
        self.reload()

    def _build(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 8, 0, 0)
        root.setSpacing(8)

        tip = QLabel(
            "导航站不直接参与搜索，而是定期检查里面的磁力站链接：按每个导航源自己的取链接规则"
            "（只保留/剔除）筛出候选，自动试搜、验证能返回磁力结果后才加入站点库；"
            "实测失效、被抢注、纯 JS 空壳或反爬拦截的站点在全局剔除名单里，直接跳过不再浪费次数。"
            "失败原因记在下面和运行日志里，超时类失败 24 小时后再试。"
        )
        tip.setObjectName("hintLabel")
        tip.setWordWrap(True)
        root.addWidget(tip)

        opts = QHBoxLayout()
        self.auto_box = QCheckBox("定时自动爬引")
        self.auto_box.setToolTip("距离上次爬引超过设定分钟数后，启动程序时自动在后台更新")
        self.auto_box.toggled.connect(self._save_options)
        opts.addWidget(self.auto_box)
        self.auto_add_box = QCheckBox("自动加入可用站点")
        self.auto_add_box.setToolTip("试搜通过的站点直接写入 sites.json；取消勾选时只记录不加入")
        self.auto_add_box.toggled.connect(self._save_options)
        opts.addWidget(self.auto_add_box)
        opts.addWidget(QLabel("检查间隔"))
        self.interval_spin = QSpinBox()
        self.interval_spin.setRange(15, 1440)
        self.interval_spin.setSuffix(" 分钟")
        self.interval_spin.valueChanged.connect(self._save_options)
        opts.addWidget(self.interval_spin)
        opts.addStretch(1)
        self.status_label = QLabel("")
        self.status_label.setObjectName("hintLabel")
        opts.addWidget(self.status_label)
        root.addLayout(opts)

        self.src_table = QTableWidget(0, 6)
        self.src_table.setHorizontalHeaderLabels(
            ["启用", "导航源名称", "导航地址", "取链接规则", "最多探测", "间隔(小时)"]
        )
        self.src_table.verticalHeader().setVisible(False)
        self.src_table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.src_table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.src_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.src_table.setAlternatingRowColors(True)
        hh = self.src_table.horizontalHeader()
        hh.setSectionResizeMode(C_EN, QHeaderView.ResizeToContents)
        hh.setSectionResizeMode(C_NAME, QHeaderView.Interactive)
        hh.setSectionResizeMode(C_URL, QHeaderView.Stretch)
        hh.setSectionResizeMode(C_RULE, QHeaderView.Interactive)
        hh.setSectionResizeMode(C_MAX, QHeaderView.ResizeToContents)
        hh.setSectionResizeMode(C_INT, QHeaderView.ResizeToContents)
        self.src_table.setColumnWidth(C_NAME, 180)
        self.src_table.setColumnWidth(C_RULE, 200)
        self.src_table.itemChanged.connect(self._on_source_changed)
        self.src_table.itemDoubleClicked.connect(lambda _i: self._edit_source())
        root.addWidget(self.src_table, 2)

        btns = QHBoxLayout()
        self.add_src_btn = QPushButton("添加导航源")
        self.add_src_btn.clicked.connect(self._add_source)
        self.edit_src_btn = QPushButton("编辑")
        self.edit_src_btn.clicked.connect(self._edit_source)
        self.del_src_btn = QPushButton("删除")
        self.del_src_btn.clicked.connect(self._delete_source)
        for b in (self.add_src_btn, self.edit_src_btn, self.del_src_btn):
            btns.addWidget(b)
        btns.addStretch(1)
        self.crawl_btn = QPushButton("立即爬引更新")
        self.crawl_btn.setObjectName("primary")
        self.crawl_btn.clicked.connect(self.start_crawl)
        btns.addWidget(self.crawl_btn)
        root.addLayout(btns)

        root.addWidget(QLabel("最近一次发现结果："))
        self.res_table = QTableWidget(0, 5)
        self.res_table.setHorizontalHeaderLabels(["站点", "来自导航源", "状态", "说明", "地址"])
        self.res_table.verticalHeader().setVisible(False)
        self.res_table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.res_table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.res_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.res_table.setAlternatingRowColors(True)
        rh = self.res_table.horizontalHeader()
        rh.setSectionResizeMode(D_NAME, QHeaderView.Interactive)
        rh.setSectionResizeMode(D_SOURCE, QHeaderView.Interactive)
        rh.setSectionResizeMode(D_STATUS, QHeaderView.ResizeToContents)
        rh.setSectionResizeMode(D_REASON, QHeaderView.Interactive)
        rh.setSectionResizeMode(D_URL, QHeaderView.Stretch)
        self.res_table.setColumnWidth(D_NAME, 150)
        self.res_table.setColumnWidth(D_SOURCE, 140)
        self.res_table.setColumnWidth(D_REASON, 260)
        root.addWidget(self.res_table, 3)

    # ---------- 数据 ----------
    def reload(self) -> None:
        self.cfg = self.crawler.load_config()
        self._loading = True
        self.auto_box.setChecked(self.cfg.auto_update)
        self.auto_add_box.setChecked(self.cfg.auto_add)
        self.interval_spin.setValue(self.cfg.check_interval_minutes)
        self.status_label.setText(
            f"上次爬引：{self.cfg.last_crawl or '尚未执行'}"
            + (f"（{self.cfg.last_summary}）" if self.cfg.last_summary else "")
            + f" · 全局剔除 {len(self.cfg.block_hosts)} 个已知无用站点"
        )

        self.src_table.setRowCount(len(self.cfg.sources))
        for i, s in enumerate(self.cfg.sources):
            chk = QTableWidgetItem()
            chk.setFlags(Qt.ItemIsUserCheckable | Qt.ItemIsEnabled | Qt.ItemIsSelectable)
            chk.setCheckState(Qt.Checked if s.enabled else Qt.Unchecked)
            self.src_table.setItem(i, C_EN, chk)
            name = QTableWidgetItem(s.name)
            if s.note:
                name.setToolTip(s.note)
            self.src_table.setItem(i, C_NAME, name)
            url = QTableWidgetItem(s.url)
            url.setToolTip(s.url)
            self.src_table.setItem(i, C_URL, url)
            rule = QTableWidgetItem(self._rule_text(s))
            rule.setToolTip(self._rule_tooltip(s))
            self.src_table.setItem(i, C_RULE, rule)
            self.src_table.setItem(i, C_MAX, QTableWidgetItem(str(s.max_sites)))
            self.src_table.setItem(i, C_INT, QTableWidgetItem(str(s.interval_hours)))
        self._loading = False

        discovered = self.crawler.load_discovered()
        self.res_table.setRowCount(len(discovered))
        for i, d in enumerate(discovered):
            self.res_table.setItem(i, D_NAME, QTableWidgetItem(d.name or d.url))
            self.res_table.setItem(i, D_SOURCE, QTableWidgetItem(d.source))
            st = QTableWidgetItem(_STATUS_LABEL.get(d.status, d.status))
            if d.status == "added":
                st.setToolTip("已自动写入站点库并启用")
            self.res_table.setItem(i, D_STATUS, st)
            self.res_table.setItem(i, D_REASON, QTableWidgetItem(d.reason))
            u = QTableWidgetItem(d.url)
            u.setToolTip(d.url)
            self.res_table.setItem(i, D_URL, u)

    @staticmethod
    def _rule_text(src: NavSource) -> str:
        parts = []
        if src.include:
            parts.append("留：" + src.include)
        if src.exclude:
            parts.append("剔：" + src.exclude)
        text = "　".join(parts) or "内置规则"
        return text if len(text) <= 26 else text[:25] + "…"

    @staticmethod
    def _rule_tooltip(src: NavSource) -> str:
        lines = []
        if src.include:
            lines.append(f"只保留匹配：{src.include}")
        if src.exclude:
            lines.append(f"剔除匹配：{src.exclude}")
        if not lines:
            lines.append("未设规则：按内置规则筛（跳过发布页/工具/影视/音乐等，再按磁力/BT 特征排序）")
        if src.note:
            lines.append(f"说明：{src.note}")
        return "\n".join(lines)

    def _save_options(self) -> None:
        if self._loading:
            return
        self.cfg.auto_update = self.auto_box.isChecked()
        self.cfg.auto_add = self.auto_add_box.isChecked()
        self.cfg.check_interval_minutes = self.interval_spin.value()
        self.crawler.save_config(self.cfg)
        log.info("导航站爬引设置已更新：自动=%s，自动加入=%s，间隔=%d分钟",
                 self.cfg.auto_update, self.cfg.auto_add, self.cfg.check_interval_minutes)

    def _on_source_changed(self, item: QTableWidgetItem) -> None:
        if self._loading or item.column() != C_EN:
            return
        row = item.row()
        if 0 <= row < len(self.cfg.sources):
            self.cfg.sources[row].enabled = item.checkState() == Qt.Checked
            self.crawler.save_config(self.cfg)
            log.info("导航源「%s」已%s", self.cfg.sources[row].name,
                     "启用" if self.cfg.sources[row].enabled else "停用")

    def _selected_source(self) -> int:
        rows = self.src_table.selectionModel().selectedRows()
        return rows[0].row() if rows else -1

    def _add_source(self) -> None:
        dlg = _SourceDialog(parent=self)
        if dlg.exec() != QDialog.Accepted:
            return
        try:
            src = dlg.build_source()
        except ValueError as e:
            QMessageBox.warning(self, "导航源有误", str(e))
            return
        self.cfg.sources.append(src)
        self.crawler.save_config(self.cfg)
        self.reload()
        log.info("添加导航源「%s」：%s", src.name, src.url)

    def _edit_source(self) -> None:
        row = self._selected_source()
        if row < 0:
            QMessageBox.information(self, "提示", "先选中一个导航源。")
            return
        dlg = _SourceDialog(self.cfg.sources[row], self)
        if dlg.exec() != QDialog.Accepted:
            return
        try:
            src = dlg.build_source()
        except ValueError as e:
            QMessageBox.warning(self, "导航源有误", str(e))
            return
        self.cfg.sources[row] = src
        self.crawler.save_config(self.cfg)
        self.reload()
        log.info("修改导航源「%s」：%s", src.name, src.url)

    def _delete_source(self) -> None:
        row = self._selected_source()
        if row < 0:
            QMessageBox.information(self, "提示", "先选中一个导航源。")
            return
        name = self.cfg.sources[row].name
        if QMessageBox.question(self, "删除导航源", f"确定删除「{name}」吗？") != QMessageBox.Yes:
            return
        del self.cfg.sources[row]
        self.crawler.save_config(self.cfg)
        self.reload()
        log.info("删除导航源「%s」", name)

    # ---------- 爬引 ----------
    def start_crawl(self) -> None:
        if self._worker is not None:
            return
        self.crawl_btn.setEnabled(False)
        self.crawl_btn.setText("正在爬引…")
        self.status_label.setText("正在抓取导航源并逐个试搜，可能需要几十秒…")
        self._worker = CrawlWorker(self.crawler, force=True, parent=self)
        self._worker.done.connect(self._on_crawl_done)
        self._worker.failed.connect(self._on_crawl_failed)
        self._worker.finished.connect(self._on_crawl_finished)
        self._worker.start()

    def _on_crawl_finished(self) -> None:
        if self._worker is not None:
            self._worker.deleteLater()
            self._worker = None

    def _on_crawl_failed(self, err: str) -> None:
        self.crawl_btn.setEnabled(True)
        self.crawl_btn.setText("立即爬引更新")
        QMessageBox.warning(self, "爬引失败", err)

    def _on_crawl_done(self, report: dict) -> None:
        self.crawl_btn.setEnabled(True)
        self.crawl_btn.setText("立即爬引更新")
        self.reload()
        if report.get("added") and self.on_sites_changed:
            self.on_sites_changed()
        summary = (
            f"爬引完成：导航源 {report.get('sources', 0)} 个，提取候选 {report.get('candidates', 0)} 个，"
            f"试搜 {report.get('probed', 0)} 个，新增可用站点 {report.get('added', 0)} 个，"
            f"失效 {report.get('failed', 0)} 个。"
        )
        self.status_label.setText(summary)
        QMessageBox.information(self, "导航站爬引", summary)
