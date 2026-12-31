"""主窗口：聚合搜索框 + 搜索模式 + 排序 + 汇总结果表 + 状态栏。"""
from __future__ import annotations

import re
import time
from pathlib import Path

from PySide6.QtCore import Qt, QTimer, QUrl
from PySide6.QtGui import QColor, QDesktopServices, QGuiApplication
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMainWindow,
    QMenu,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QSpinBox,
    QStatusBar,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from core.dedupe import ResultMerger
from core.downloaders import Downloader, ensure_downloaders, launch_downloader, system_default
from core.engine import SearchEngine, SiteSearchOutcome
from core.export import export_csv, export_json
from core.fetcher import Fetcher
from core.logger import get_logger
from core.models import MagnetResult, SiteConfig
from core.nav_crawler import NavCrawler
from core.result_cache import ResultCache
from core.ranking import (
    DEFAULT_SORT_RULES,
    MODE_CHOICES,
    MODE_EXACT,
    MODE_HIT,
    MODE_KEYS,
    MODE_LABELS,
    MODE_NORMAL,
    MODE_SCATTER,
    NUMERIC_SORT_KEYS,
    SORT_CHOICES,
    SORT_KEYS,
    SORT_LABELS,
    default_desc,
    ensure_scores,
    file_format,
    filter_by_mode,
    hits_of,
    mode_terms,
    relevance_band,
    relevance_band_label,
    rule_weights,
    score_of,
    sort_results,
    sort_results_multi,
)
from core.storage import Storage
from ui.log_viewer import LogViewer
from ui.detail_dialog import DetailContentDialog
from ui.preview_dialog import PreviewDialog
from ui.settings_dialog import SettingsDialog
from ui.site_manager import SiteManagerDialog
from ui.workers import CrawlWorker, DetailLoadWorker, SearchWorker

log = get_logger("ui")

COL_TITLE, COL_SCORE, COL_FORMAT, COL_SIZE, COL_DATE, COL_SITE, COL_ACTION = range(7)
_BASE_HEADERS = ["名称", "相关度", "格式", "大小", "时间", "来源", "操作"]
_COL_SORT_KEY = {
    COL_TITLE: "title",
    COL_SCORE: "relevance",
    COL_SIZE: "size",
    COL_DATE: "date",
    COL_SITE: "site",
}
_SHORT_SORT_NAMES = {
    "relevance": "相关度",
    "size": "大小",
    "date": "时间",
    "title": "名称",
    "site": "来源",
}
_MODE_TIPS = {
    MODE_NORMAL: "普通搜索：关键词原样发给站点，返回的结果全部显示。",
    MODE_EXACT: "精准搜索：只显示标题里完整包含整串关键词的结果（词序不能变、不能拆开）。",
    MODE_HIT: "命中关键字：空格分隔多个词，只显示标题里每个词都出现了的结果（顺序不限）。",
    MODE_SCATTER: "分散搜索：空格分隔多个词，每个词分别向站点各搜一次再合并去重，按相关度排名。",
}


class MainWindow(QMainWindow):
    def __init__(self, storage: Storage) -> None:
        super().__init__()
        self.storage = storage
        self.settings = storage.load_settings()
        if not storage.settings_path.exists():
            # 首次启动把自动检测到的下载软件和默认排序落盘，后续启动沿用
            try:
                storage.save_settings(self.settings)
            except Exception:
                log.exception("首次保存设置失败")
        self.fetcher = Fetcher(self.settings)
        self.engine = SearchEngine(self.settings, self.fetcher)
        self.sites: list[SiteConfig] = storage.load_sites()

        self.results: list[MagnetResult] = []
        self._raw_results: list[MagnetResult] = []  # 未合并的全部条目，关掉「合并同类项」时用来展开
        self._merger = ResultMerger()
        self._merged_rows = 0
        self._worker: SearchWorker | None = None
        self._log_dialog: QDialog | None = None
        self._preview_dialogs: list[PreviewDialog] = []
        self._detail_dialogs: list[DetailContentDialog] = []
        self._detail_workers: list[DetailLoadWorker] = []
        self._total_sites = 0
        self._done_sites = 0
        self._done_pages = 0
        self._done_total_sites = 0
        self._done_ok_sites = 0
        self._site_status: dict[str, str] = {}
        self._keyword = ""
        self._filtered_out = 0
        self._seq = 0
        self._dedupe = bool(self.settings.dedupe)
        self._pages_seen = 0
        # 结果先缓存到 self.results，表格只渲染当前页，后台继续抓完所有站点
        self._page = 1
        self._page_size = max(20, min(1000, int(self.settings.page_size or 100)))
        self._view_dirty = False
        self._last_cache_write = 0.0
        self._cached_count = 0
        self._search_completed = False
        # 分批节点：抓满 batch_pages 页就把这一批整理好放进 _nodes；_pending 是还没攒够页数的下一批
        self._nodes: list[list[MagnetResult]] = []
        self._pending: list[MagnetResult] = []
        self._pending_pages = 0
        self._result_cache = ResultCache(storage.data_dir, enabled=self.settings.cache_results)
        self._refresh_timer = QTimer(self)
        self._refresh_timer.setSingleShot(True)
        self._refresh_timer.setInterval(120)
        self._refresh_timer.timeout.connect(self._flush_view)

        self._mode = self.settings.search_mode if self.settings.search_mode in MODE_KEYS else MODE_NORMAL
        saved_rules = self.settings.sort_rules if isinstance(self.settings.sort_rules, list) else []
        self._sort_rules: list[tuple[str, bool]] = []
        for item in saved_rules:
            if isinstance(item, (list, tuple)) and len(item) >= 2 and item[0] in _SHORT_SORT_NAMES:
                if item[0] not in {k for k, _ in self._sort_rules}:
                    self._sort_rules.append((str(item[0]), bool(item[1])))
        if not self._sort_rules and self.settings.sort_key in SORT_KEYS and self.settings.sort_key != "default":
            self._sort_rules = [(self.settings.sort_key, bool(self.settings.sort_desc))]
        if not self._sort_rules:
            # 不使用网站默认顺序：没有有效排序条件时默认「相关度 + 大小」综合加权
            self._sort_rules = [(str(k), bool(d)) for k, d in DEFAULT_SORT_RULES]
        self._weight_sort_enabled = bool(getattr(self.settings, "weight_sort", True))

        self.resize(1240, 760)
        self._build_ui()
        self._fill_history(storage.load_history())
        self._sync_sort_widgets()
        self._refresh_guide()
        self._crawl_worker: CrawlWorker | None = None
        # 启动后稍等片刻再检查导航站是否到更新周期，之后每 30 分钟复查一次
        QTimer.singleShot(10000, self._check_auto_crawl)
        self._crawl_timer = QTimer(self)
        self._crawl_timer.setInterval(30 * 60 * 1000)
        self._crawl_timer.timeout.connect(self._check_auto_crawl)
        self._crawl_timer.start()

    # ---------- 界面 ----------
    def _build_ui(self) -> None:
        central = QWidget()
        self.setCentralWidget(central)
        root = QVBoxLayout(central)
        root.setContentsMargins(16, 14, 16, 8)
        root.setSpacing(10)

        # 搜索行：关键词 + 搜索模式 + 按钮
        top = QHBoxLayout()
        top.setSpacing(8)
        self.keyword_edit = QComboBox()
        self.keyword_edit.setEditable(True)
        self.keyword_edit.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self.keyword_edit.setMinimumHeight(36)
        self.keyword_edit.lineEdit().setPlaceholderText("输入关键词，回车一次搜遍所有启用的站点")
        self.keyword_edit.lineEdit().setClearButtonEnabled(True)
        self.keyword_edit.lineEdit().returnPressed.connect(self.start_search)
        top.addWidget(self.keyword_edit, 1)

        self.mode_combo = QComboBox()
        self.mode_combo.setMinimumHeight(36)
        self.mode_combo.setMinimumWidth(118)
        for key, label in MODE_CHOICES:
            self.mode_combo.addItem(label, key)
        self.mode_combo.setCurrentIndex(max(0, self.mode_combo.findData(self._mode)))
        self.mode_combo.setToolTip(_MODE_TIPS[self._mode])
        self.mode_combo.currentIndexChanged.connect(self._on_mode_changed)
        top.addWidget(self.mode_combo)

        self.search_btn = QPushButton("搜索")
        self.search_btn.setObjectName("primary")
        self.search_btn.setMinimumHeight(36)
        self.search_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.search_btn.clicked.connect(self._on_search_clicked)
        top.addWidget(self.search_btn)

        self.manage_btn = QPushButton("后台管理")
        self.manage_btn.setMinimumHeight(36)
        self.manage_btn.setToolTip("管理搜索站点、导入网站、查看运行日志")
        self.manage_btn.clicked.connect(self.open_site_manager)
        top.addWidget(self.manage_btn)

        self.settings_btn = QPushButton("设置")
        self.settings_btn.setMinimumHeight(36)
        self.settings_btn.setToolTip("下载软件关联、代理、并发、超时等")
        self.settings_btn.clicked.connect(self.open_settings)
        top.addWidget(self.settings_btn)
        root.addLayout(top)

        # 引导条（没有可用站点时出现）
        self.guide_bar = QFrame()
        self.guide_bar.setObjectName("guideBar")
        gb = QHBoxLayout(self.guide_bar)
        gb.setContentsMargins(12, 8, 8, 8)
        self.guide_label = QLabel()
        self.guide_label.setWordWrap(True)
        gb.addWidget(self.guide_label, 1)
        guide_btn = QPushButton("打开后台管理")
        guide_btn.clicked.connect(self.open_site_manager)
        gb.addWidget(guide_btn)
        root.addWidget(self.guide_bar)

        # 结果汇总行：统计 + 排序控件 + 复制全部
        bar = QHBoxLayout()
        bar.setSpacing(6)
        self.summary_label = QLabel("在上方输入关键词，一次搜索所有已启用的站点")
        self.summary_label.setObjectName("summaryLabel")
        self.summary_label.setWordWrap(True)
        bar.addWidget(self.summary_label, 1)

        self.dedupe_chk = QCheckBox("合并同类项")
        self.dedupe_chk.setToolTip(
            "是否合并同类项：\n"
            "勾选：同名、以及名字相近且文件大小差不多的条目合并成一条，来源列显示「等 N 站」；\n"
            "不勾选：原站搜到多少条就显示多少条（显示全部）。\n"
            "切换后会立即对已经搜索到的结果重新合并或展开。"
        )
        self.dedupe_chk.setChecked(self._dedupe)
        self.dedupe_chk.toggled.connect(self._on_dedupe_changed)
        bar.addWidget(self.dedupe_chk)

        # 大号勾选框：要不要启用综合「评权排序」；不勾选则按所选字段的实际值直接排序
        self.weight_sort_chk = QCheckBox("启用评权排序")
        self.weight_sort_chk.setObjectName("weightSortChk")
        self.weight_sort_chk.setMinimumHeight(30)
        self.weight_sort_chk.setStyleSheet(
            "QCheckBox#weightSortChk { font-size: 14px; font-weight: bold; padding: 2px 8px; }"
            "QCheckBox#weightSortChk::indicator { width: 20px; height: 20px; }"
        )
        self.weight_sort_chk.setToolTip(
            "要不要启用综合评权算法（默认勾选）：\n"
            "勾选：启用评权排序——多个数值条件按权重综合打分（配大小为 62% + 38%），\n"
            "几十 MB~一两百 MB 的小文件权重压低沉底，大文件和大合集集中排在前面。\n"
            "不勾选：关闭权重算法，但仍可按下面选好的大小 / 名称 / 相关度 / 时间直接排序。"
        )
        self.weight_sort_chk.setChecked(self._weight_sort_enabled)
        self.weight_sort_chk.toggled.connect(self._on_weight_sort_toggled)
        bar.addWidget(self.weight_sort_chk)

        sort_label = QLabel("排序")
        sort_label.setObjectName("hintLabel")
        bar.addWidget(sort_label)

        # 直接把优先级下拉框放在主界面：第 1 优先最优先，同档/同值时再按第 2、第 3 优先
        self.sort_combos: list[QComboBox] = []
        sort_combo_tip = (
            "第 1 优先 > 第 2 优先 > 第 3 优先（勾选「启用评权排序」与取消勾选都能用）：\n"
            "勾选评权：多个数值条件按权重综合打分，大文件/大合集集中提前、小文件沉底。\n"
            "不勾评权：不加权，直接按所选字段值排——选大小就严格按文件大小，\n"
            "选名称按名称、选相关度按相关分、选时间按发布日期；前面的值相同再比后面的。"
        )
        for slot in range(3):
            lbl = QLabel(f"第{slot + 1}优先")
            lbl.setObjectName("hintLabel")
            bar.addWidget(lbl)
            combo = QComboBox()
            combo.setMinimumWidth(92)
            combo.setToolTip(sort_combo_tip)
            for k, label in SORT_CHOICES:
                if k in _SHORT_SORT_NAMES:
                    combo.addItem(_SHORT_SORT_NAMES[k], k)
            if slot > 0:
                combo.addItem("不启用", "")
            combo.currentIndexChanged.connect(
                lambda _idx, s=slot: self._on_sort_combo_changed(s)
            )
            bar.addWidget(combo)
            self.sort_combos.append(combo)
        self.sort_combo1, self.sort_combo2, self.sort_combo3 = self.sort_combos

        self.order_btn = QPushButton("降序 ↓")
        self.order_btn.setToolTip("切换第 1 优先的降序 / 升序（其他条件按其默认方向排）")
        self.order_btn.setMinimumWidth(70)
        self.order_btn.clicked.connect(self._toggle_order)
        bar.addWidget(self.order_btn)

        self.batch_btn = QPushButton("批量 ▾")
        self.batch_btn.setToolTip("批量操作：复制全部磁力、复制选中项、批量下载、导出结果")
        self.batch_btn.setEnabled(False)
        self.batch_btn.clicked.connect(self._show_batch_menu)
        bar.addWidget(self.batch_btn)
        root.addLayout(bar)

        # 结果表
        self.table = QTableWidget(0, len(_BASE_HEADERS))
        self.table.setHorizontalHeaderLabels(_BASE_HEADERS)
        self.table.verticalHeader().setVisible(False)
        self.table.verticalHeader().setDefaultSectionSize(36)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
        self.table.setShowGrid(False)
        self.table.setWordWrap(False)
        self.table.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        hh = self.table.horizontalHeader()
        hh.setSectionResizeMode(COL_TITLE, QHeaderView.ResizeMode.Stretch)
        for col, width in (
            (COL_SCORE, 76),
            (COL_FORMAT, 64),
            (COL_SIZE, 92),
            (COL_DATE, 116),
            (COL_SITE, 108),
            (COL_ACTION, 238),
        ):
            hh.setSectionResizeMode(col, QHeaderView.ResizeMode.Fixed)
            self.table.setColumnWidth(col, width)
        hh.setSectionsClickable(True)
        hh.setSortIndicatorShown(False)
        hh.sectionClicked.connect(self._on_header_clicked)
        self.table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._show_context_menu)
        self.table.cellDoubleClicked.connect(self._on_double_click)
        root.addWidget(self.table, 1)

        # 结果分页栏：表格只显示当前页，全部结果先缓存在内存里
        pager = QHBoxLayout()
        pager.setSpacing(6)
        self.first_btn = QPushButton("首页")
        self.prev_btn = QPushButton("上一页")
        self.next_btn = QPushButton("下一页")
        self.last_btn = QPushButton("末页")
        for b in (self.first_btn, self.prev_btn, self.next_btn, self.last_btn):
            b.setFixedHeight(26)
            b.setMinimumWidth(54)
        self.first_btn.clicked.connect(lambda: self.goto_page(1))
        self.prev_btn.clicked.connect(lambda: self.goto_page(self._page - 1))
        self.next_btn.clicked.connect(lambda: self.goto_page(self._page + 1))
        self.last_btn.clicked.connect(lambda: self.goto_page(self.page_count()))
        self.page_label = QLabel("第 1 / 1 页 · 共 0 条")
        self.page_label.setObjectName("hintLabel")
        pager.addWidget(self.first_btn)
        pager.addWidget(self.prev_btn)
        pager.addWidget(self.page_label)
        pager.addWidget(self.next_btn)
        pager.addWidget(self.last_btn)

        # 档位直达：按相关度排时，可直接跳到 90~100%、80~90% 等任一档所在的页
        self.band_jump_combo = QComboBox()
        self.band_jump_combo.setMinimumWidth(185)
        self.band_jump_combo.setMaximumWidth(230)
        self.band_jump_combo.setFixedHeight(26)
        self.band_jump_combo.setToolTip("直接跳到某个相关度分数段所在的第一页（不用一页页往后翻）")
        self.band_jump_combo.activated.connect(self._on_band_jump_activated)
        pager.addWidget(self.band_jump_combo)

        # 页码直达：输入页码回车或移开焦点即可跳页
        pager.addWidget(QLabel("跳至"))
        self.page_jump_spin = QSpinBox()
        self.page_jump_spin.setRange(1, 1)
        self.page_jump_spin.setFixedSize(66, 26)
        self.page_jump_spin.setToolTip("输入要看的页码，按回车直接跳转")
        self.page_jump_spin.editingFinished.connect(self._jump_to_spin_page)
        pager.addWidget(self.page_jump_spin)
        pager.addWidget(QLabel("页"))
        pager.addStretch(1)

        self.cache_hint = QLabel("")
        self.cache_hint.setObjectName("hintLabel")
        self.cache_hint.setWordWrap(True)
        pager.addWidget(self.cache_hint, 1)

        pager.addWidget(QLabel("每页显示"))
        self.page_size_combo = QComboBox()
        for n in (50, 100, 200, 500):
            self.page_size_combo.addItem(f"{n} 条", n)
        if self.page_size_combo.findData(self._page_size) < 0:
            self.page_size_combo.addItem(f"{self._page_size} 条", self._page_size)
        self.page_size_combo.setCurrentIndex(self.page_size_combo.findData(self._page_size))
        self.page_size_combo.setToolTip("一页最多显示多少条结果；全部结果已缓存，翻页不会重新请求网站")
        self.page_size_combo.currentIndexChanged.connect(self._on_page_size_changed)
        pager.addWidget(self.page_size_combo)

        self.cache_btn = QPushButton("缓存 ▾")
        self.cache_btn.setFixedHeight(26)
        self.cache_btn.setToolTip("搜索结果边抓边缓存，可先翻页查看，再等后台整理完成")
        self.cache_btn.clicked.connect(self._show_cache_menu)
        pager.addWidget(self.cache_btn)
        root.addLayout(pager)

        # 状态栏
        sb = QStatusBar()
        self.setStatusBar(sb)
        self.status_label = QLabel("就绪")
        sb.addWidget(self.status_label, 1)
        self.progress = QProgressBar()
        self.progress.setFixedWidth(180)
        self.progress.setFixedHeight(10)
        self.progress.setTextVisible(False)
        self.progress.hide()
        sb.addPermanentWidget(self.progress)

    # ---------- 站点状态 ----------
    def _refresh_guide(self) -> None:
        total = len(self.sites)
        enabled = [s for s in self.sites if s.enabled]
        if total == 0:
            self.guide_label.setText(
                "还没有添加搜索站点。点「后台管理 → 探测导入」，输入一个磁力站网址，"
                "会自动识别搜索表单和解析规则并加入聚合列表。"
            )
            self.guide_bar.show()
        elif not enabled:
            self.guide_label.setText(
                f"已保存 {total} 个站点，但都未启用。到「后台管理」里勾选要参与搜索的站点。"
            )
            self.guide_bar.show()
        else:
            self.guide_bar.hide()
        if enabled:
            self.setWindowTitle(f"磁力聚合搜索 · {len(enabled)} 个站点已启用")
        else:
            self.setWindowTitle("磁力聚合搜索")

    def _fill_history(self, items: list[str], keep: str = "") -> None:
        self.keyword_edit.blockSignals(True)
        self.keyword_edit.clear()
        self.keyword_edit.addItems(items)
        self.keyword_edit.setCurrentText(keep)
        self.keyword_edit.lineEdit().setPlaceholderText("输入关键词，回车一次搜遍所有启用的站点")
        self.keyword_edit.blockSignals(False)

    # ---------- 模式 / 排序控件 ----------
    def _on_dedupe_changed(self, checked: bool) -> None:
        self._dedupe = bool(checked)
        self.settings.dedupe = self._dedupe
        if self._raw_results:
            self._rebuild_from_raw()
            self._apply_sort()
            self._rebuild_table()
            self._sync_pager()
            self.batch_btn.setEnabled(bool(self.results))
            self._write_cache(completed=self._search_completed, force=True)
            state = "已合并同类项" if self._dedupe else "已展开全部条目"
            self.status_label.setText(
                f"{state}：{len(self.results)} 条（原站共 {len(self._raw_results)} 条）"
            )
            if self._search_completed:
                self._update_done_summary()
        self._persist_view_prefs()

    def _rebuild_from_raw(self) -> None:
        """按「合并同类项」开关，把全部原始结果重新算一遍：勾选则同名/近似合并，取消则展开全部。"""
        searching = self._worker is not None and self._worker.isRunning()
        self._clear_batches()
        for r in self._raw_results:
            r.extra.pop("merged_count", None)
            r.extra.pop("merged_sites", None)
            r.extra.pop("merged_titles", None)
        merger = ResultMerger()
        if not self._dedupe:
            self._merger = merger
            self._merged_rows = 0
            self.results = list(self._raw_results)
        else:
            kept: list[MagnetResult] = []
            for r in self._raw_results:
                if merger.add(r) is None:
                    kept.append(r)
            self._merger = merger
            self._merged_rows = len(self._raw_results) - len(kept)
            self.results = kept
        if searching and self.results:
            # 搜索还在跑：把当前结果作为一个节点固定，后面新页继续接在后面并参与合并
            self._nodes = [self._sorted_copy(self.results)]

    def _update_done_summary(self) -> None:
        raw = len(self._raw_results)
        if self.results:
            text = (
                f"找到 {len(self.results)} 条结果 · {self._done_pages} 页 · "
                f"{self._done_total_sites} 个站点参与 · {self._done_ok_sites} 个有结果"
            )
            if self._dedupe:
                if self._merged_rows:
                    text += f" · 已合并同类项 {self._merged_rows} 条（原站共 {raw} 条）"
                else:
                    text += f" · 已合并同类项（原站共 {raw} 条）"
            if self._filtered_out:
                text += f" · 按「{MODE_LABELS.get(self._mode, '')}」过滤掉 {self._filtered_out} 条"
            self.summary_label.setText(text)
        elif self._filtered_out:
            self.summary_label.setText(
                f"按「{MODE_LABELS.get(self._mode, '')}」过滤后没有剩余结果（原有 {self._filtered_out} 条）。"
                "可以换「普通搜索」或换关键词再试。"
            )

    def _persist_view_prefs(self) -> None:
        self.settings.search_mode = self._mode
        self.settings.sort_key = self._sort_key
        self.settings.sort_desc = self._sort_desc
        self.settings.sort_rules = [[k, bool(d)] for k, d in self._sort_rules]
        self.settings.weight_sort = bool(getattr(self, "_weight_sort_enabled", True))
        self.settings.dedupe = self._dedupe
        try:
            self.storage.save_settings(self.settings)
        except Exception:
            log.exception("保存搜索偏好失败")

    def _on_mode_changed(self) -> None:
        mode = self.mode_combo.currentData() or MODE_NORMAL
        if mode not in MODE_KEYS:
            mode = MODE_NORMAL
        changed = mode != self._mode
        self._mode = mode
        self.mode_combo.setToolTip(_MODE_TIPS.get(mode, ""))
        self.settings.search_mode = mode
        if changed:
            self._persist_view_prefs()
            tip = MODE_LABELS.get(mode, mode)
            if self.results:
                self.status_label.setText(f"搜索模式已切换为「{tip}」，重新搜索后生效")
            else:
                self.status_label.setText(f"搜索模式：{tip}")

    # ---------- 排序规则（多勾选框组合排序） ----------
    @property
    def _sort_key(self) -> str:
        return self._sort_rules[0][0] if self._sort_rules else "default"

    @_sort_key.setter
    def _sort_key(self, value: str) -> None:
        if value and value != "default" and value in SORT_KEYS:
            desc = (
                self._sort_rules[0][1]
                if self._sort_rules and self._sort_rules[0][0] == value
                else default_desc(value)
            )
            rest = [r for r in self._sort_rules if r[0] != value]
            self._sort_rules = [(value, desc)] + rest
        else:
            self._sort_rules = [(str(k), bool(d)) for k, d in DEFAULT_SORT_RULES]

    @property
    def _sort_desc(self) -> bool:
        return self._sort_rules[0][1] if self._sort_rules else True

    @_sort_desc.setter
    def _sort_desc(self, value: bool) -> None:
        if self._sort_rules:
            self._sort_rules = [(self._sort_rules[0][0], bool(value))] + self._sort_rules[1:]

    def _is_weighted_sort(self) -> bool:
        """当前是否为多数值条件综合加权排序。"""
        keys = [k for k, _ in self._sort_rules]
        return len(keys) >= 2 and all(k in NUMERIC_SORT_KEYS for k in keys)

    def _sort_summary_text(self) -> str:
        if not self._weight_sort_enabled:
            names = [_SHORT_SORT_NAMES.get(k, k) for k, _ in self._sort_rules]
            return "直接排序（未评权）：" + " → ".join(names) + "（按字段实际值排，前面的相同再按后面的）"
        if self._is_weighted_sort():
            ws = rule_weights(len(self._sort_rules))
            parts = [
                f"{_SHORT_SORT_NAMES.get(k, k)}{w * 100:.0f}%"
                for (k, _), w in zip(self._sort_rules, ws)
            ]
            return "综合加权 " + " + ".join(parts) + "（按本批分布评权：大文件集中靠前、小文件靠后）"
        names = [_SHORT_SORT_NAMES.get(k, k) for k, _ in self._sort_rules]
        return "优先级：" + " → ".join(names) + "（前面的相同再按后面的排）"

    def _sync_sort_widgets(self) -> None:
        enabled = bool(self._weight_sort_enabled)
        if hasattr(self, "weight_sort_chk"):
            self.weight_sort_chk.blockSignals(True)
            self.weight_sort_chk.setChecked(enabled)
            self.weight_sort_chk.blockSignals(False)
        for slot, combo in enumerate(getattr(self, "sort_combos", [])):
            # 不管评权开不开，排序条件始终可选可用
            combo.setEnabled(True)
            key = self._sort_rules[slot][0] if slot < len(self._sort_rules) else ""
            combo.blockSignals(True)
            idx = combo.findData(key)
            combo.setCurrentIndex(idx if idx >= 0 else (0 if slot == 0 else combo.findData("")))
            combo.blockSignals(False)
        self.order_btn.setEnabled(True)
        self.order_btn.setText("降序 ↓" if self._sort_desc else "升序 ↑")
        self.order_btn.setToolTip(self._sort_summary_text() + "\n点击切换第 1 优先的升降序。")
        labels = list(_BASE_HEADERS)
        for idx, (k, desc) in enumerate(self._sort_rules):
            if k in _COL_SORT_KEY.values():
                col = next(c for c, key in _COL_SORT_KEY.items() if key == k)
                if idx == 0:
                    labels[col] = labels[col] + (" ▼" if desc else " ▲")
                else:
                    labels[col] = labels[col] + f" ·{idx + 1}"
        self.table.setHorizontalHeaderLabels(labels)
        for col in _COL_SORT_KEY:
            item = self.table.horizontalHeaderItem(col)
            if item is not None:
                item.setToolTip(self._sort_summary_text() + "\n点表头可把这一列提为第 1 优先。")

    def _on_weight_sort_toggled(self, checked: bool) -> None:
        """勾选走综合加权算法；不勾选关闭权重，改按所选字段的实际值直接排序。"""
        self._weight_sort_enabled = bool(checked)
        self._after_sort_rules_changed()

    def _on_sort_combo_changed(self, slot: int) -> None:
        """主界面第 1/2/3 优先下拉框变化：槽位越靠前优先级越高，重复项由靠前的槽位保留。"""
        keys: list[str] = []
        for i, combo in enumerate(self.sort_combos):
            k = str(combo.currentData() or "")
            if i == 0 and not k:
                k = "relevance"
            if k in _SHORT_SORT_NAMES and k not in keys:
                keys.append(k)
        old_map = dict(self._sort_rules)
        rules: list[tuple[str, bool]] = []
        for i, k in enumerate(keys):
            desc = old_map.get(k, default_desc(k))
            if i == 0 and self._sort_rules and k == self._sort_key:
                desc = self._sort_desc
            rules.append((k, bool(desc)))
        self._sort_rules = rules
        self._after_sort_rules_changed()

    def _toggle_sort_rule(self, key: str, checked: bool) -> None:
        if key not in _SHORT_SORT_NAMES:
            return
        rest = [r for r in self._sort_rules if r[0] != key]
        if checked:
            # 新勾选的条件作为第 1 前提；原先已勾选的条件保留在后面继续参与排序
            self._sort_rules = [(key, default_desc(key))] + rest
        else:
            self._sort_rules = rest or [("relevance", True)]
        self._after_sort_rules_changed()

    def _move_sort_rule_up(self, key: str) -> None:
        rules = list(self._sort_rules)
        for i, (k, _) in enumerate(rules):
            if k == key and i > 0:
                rules[i - 1], rules[i] = rules[i], rules[i - 1]
                self._sort_rules = rules
                break
        self._after_sort_rules_changed()

    def _clear_sort_rules(self) -> None:
        # 清空自定义时恢复默认「相关度 + 大小」综合加权，不退回网站抓取顺序
        self._sort_rules = [(str(k), bool(d)) for k, d in DEFAULT_SORT_RULES]
        self._after_sort_rules_changed()

    def _after_sort_rules_changed(self) -> None:
        self._sync_sort_widgets()
        self._persist_view_prefs()
        self._resort_and_rebuild()

    def _toggle_order(self) -> None:
        if not self._sort_rules:
            return
        self._sort_desc = not self._sort_desc
        self._sync_sort_widgets()
        self._persist_view_prefs()
        self._resort_and_rebuild()

    def _on_header_clicked(self, col: int) -> None:
        key = _COL_SORT_KEY.get(col)
        if not key:
            return
        if self._sort_rules and key == self._sort_key:
            self._sort_desc = not self._sort_desc
        else:
            # 点表头：把这一列提到第 1 前提，其他已勾选的条件仍保留在后面参与排序
            self._sort_rules = [(key, default_desc(key))] + [r for r in self._sort_rules if r[0] != key]
        self._sync_sort_widgets()
        self._persist_view_prefs()
        self._resort_and_rebuild()

    def _resort_and_rebuild(self) -> None:
        if not self.results:
            return
        searching = self._worker is not None and self._worker.isRunning()
        # 无论何时调整排序，立即按我们自己的算法对已获取结果整体重排，不用网站默认顺序
        self._resort_nodes()
        self._apply_sort()
        self._rebuild_table()
        self._sync_pager()
        if not self._weight_sort_enabled:
            names = "+".join(_SHORT_SORT_NAMES.get(k, k) for k, _ in self._sort_rules)
            self.status_label.setText(f"未启用评权：已按「{names}」字段直接排序（{len(self.results)} 条）")
        elif searching:
            self.status_label.setText(
                f"已按「{self._sort_summary_text().split('（')[0]}」重排当前已到的 {len(self.results)} 条"
            )

    def _batch_pages(self) -> int:
        """分批整理的节点页数；0 表示关闭，等全部搜完再统一整理。"""
        try:
            return max(0, int(getattr(self.settings, "batch_pages", 20) or 0))
        except (TypeError, ValueError):
            return 20

    def _ordered_items(self, items: list[MagnetResult]) -> list[MagnetResult]:
        """开启评权走综合加权；关闭评权按所选字段实际值直接排序（同样生效）。"""
        return sort_results_multi(
            list(items), self._sort_rules, self._keyword, weighted=self._weight_sort_enabled
        )

    def _sorted_copy(self, items: list[MagnetResult]) -> list[MagnetResult]:
        return self._ordered_items(list(items))

    def _commit_node(self) -> None:
        """当前这一批攒够页数：按当前排序整理后作为一个节点固定下来，后面的页另起下一批。"""
        if not self._pending:
            self._pending_pages = 0
            return
        node = self._sorted_copy(self._pending)
        self._nodes.append(node)
        self._pending = []
        self._pending_pages = 0
        self._results_from_nodes()
        log.info(
            "分批整理：第 %d 个节点完成（%d 条，按 %s 排序）",
            len(self._nodes), len(node), "+".join(k for k, _ in self._sort_rules),
        )

    def _results_from_nodes(self) -> None:
        flat: list[MagnetResult] = []
        for node in self._nodes:
            flat.extend(node)
        flat.extend(self._pending)
        # 汇总后始终按自己的算法整体排一次，避免节点间夹着网站原始顺序
        self.results = self._sorted_copy(flat)

    def _resort_nodes(self) -> None:
        """搜索中点击排序：已到的全部结果（各节点 + 当前批）整体按新排序重排，作为最新节点固定下来。"""
        arrived = [r for node in self._nodes for r in node] + list(self._pending)
        if not arrived:
            return
        self._nodes = [self._sorted_copy(arrived)]
        self._pending = []
        self._pending_pages = 0
        self._results_from_nodes()

    def _clear_batches(self) -> None:
        self._nodes = []
        self._pending = []
        self._pending_pages = 0

    def _apply_sort(self) -> None:
        self.results = self._ordered_items(self.results)

    # ---------- 结果分页与缓存 ----------
    def page_count(self) -> int:
        return max(1, (len(self.results) + self._page_size - 1) // self._page_size)

    def _page_offset(self) -> int:
        return (self._page - 1) * self._page_size

    def _global_index(self, row: int) -> int:
        """表格行号 -> 缓存结果里的全局序号；档位分隔行返回 -1。"""
        item = self.table.item(row, COL_TITLE)
        if item is not None:
            val = item.data(Qt.ItemDataRole.UserRole)
            if isinstance(val, int):
                return val
        return self._page_offset() + row

    def _sync_pager(self) -> None:
        pages = self.page_count()
        if self._page > pages:
            self._page = pages
        self.page_label.setText(f"第 {self._page} / {pages} 页 · 共 {len(self.results)} 条")
        self.first_btn.setEnabled(self._page > 1)
        self.prev_btn.setEnabled(self._page > 1)
        self.next_btn.setEnabled(self._page < pages)
        self.last_btn.setEnabled(self._page < pages)
        if hasattr(self, "page_jump_spin"):
            self._syncing_jump = True
            try:
                self.page_jump_spin.setRange(1, pages)
                self.page_jump_spin.setValue(self._page)
            finally:
                self._syncing_jump = False
            self._sync_band_jump()

    def _jump_to_spin_page(self) -> None:
        if getattr(self, "_syncing_jump", False):
            return
        self.goto_page(int(self.page_jump_spin.value()))

    def _on_band_jump_activated(self, combo_index: int) -> None:
        page = self.band_jump_combo.itemData(combo_index)
        if isinstance(page, int) and page > 0:
            self.goto_page(page)

    def _sync_band_jump(self) -> None:
        if not hasattr(self, "band_jump_combo"):
            return
        active = self._band_gaps_active() and bool(self.results)
        self.band_jump_combo.setVisible(active)
        if not active:
            return
        counts: dict[int, int] = {}
        first_page: dict[int, int] = {}
        for i, r in enumerate(self.results):
            b = relevance_band(score_of(r))
            counts[b] = counts.get(b, 0) + 1
            if b not in first_page:
                first_page[b] = i // self._page_size + 1
        current = self.band_jump_combo.currentData()
        self.band_jump_combo.blockSignals(True)
        self.band_jump_combo.clear()
        self.band_jump_combo.addItem("跳到某一档 ▾", -1)
        for b, page in first_page.items():
            lo = b * 10
            hi = min(100, lo + 10)
            self.band_jump_combo.addItem(f"{lo}%~{hi}% 档 · {counts[b]}条（第{page}页）", page)
        idx = self.band_jump_combo.findData(current) if isinstance(current, int) and current > 0 else 0
        self.band_jump_combo.setCurrentIndex(max(0, idx))
        self.band_jump_combo.blockSignals(False)

    def _band_gaps_active(self) -> bool:
        """仅「单独按相关度降序」时按分数段插分隔带；综合加权排序不硬分档、不插分隔带。"""
        return (
            self._weight_sort_enabled
            and len(self._sort_rules) == 1
            and self._sort_rules[0][0] == "relevance"
            and bool(self._sort_rules[0][1])
        )

    def goto_page(self, page: int) -> None:
        pages = self.page_count()
        self._page = max(1, min(pages, int(page)))
        self._rebuild_table()
        self._sync_pager()

    def _on_page_size_changed(self) -> None:
        size = int(self.page_size_combo.currentData() or 100)
        # 尽量保持当前页第一条结果仍在视野里
        first_idx = self._page_offset()
        self._page_size = size
        self.settings.page_size = size
        self._persist_view_prefs()
        self._page = first_idx // size + 1
        self._rebuild_table()
        self._sync_pager()

    def _flush_view(self) -> None:
        """把已缓存的新结果合并到当前页，不阻塞用户翻页。

        搜索进行中每次刷新都用我们自己的综合加权算法对已获取的结果排序，
        不沿用任何网站的默认返回顺序。
        """
        self._view_dirty = False
        searching = self._worker is not None and self._worker.isRunning()
        if not searching:
            # 搜索已停下：各批节点合并成一份总结果
            self._clear_batches()
        # 边抓边按自己的算法排，任何时候都不按网站默认顺序展示
        self._apply_sort()
        self._rebuild_table()
        self._sync_pager()
        self.batch_btn.setEnabled(bool(self.results))
        if not self._search_completed and (self.results or self._filtered_out):
            text = (
                f"已缓存 {len(self.results)} 条 · 已抓 {self._pages_seen} 页 · "
                f"{self._done_sites}/{self._total_sites} 个站点完成"
            )
            batch = self._batch_pages()
            if searching and batch > 0:
                text += (
                    f" · 已整理 {len(self._nodes)} 个节点（每 {batch} 页整理一批）"
                    f" · 当前批 {self._pending_pages}/{batch} 页"
                )
            if self._filtered_out:
                text += f" · 模式过滤掉 {self._filtered_out} 条"
            self.summary_label.setText(text)

    def _schedule_view_refresh(self) -> None:
        self._view_dirty = True
        if not self._refresh_timer.isActive():
            self._refresh_timer.start()

    def _write_cache(self, completed: bool = False, force: bool = False) -> None:
        if not self.settings.cache_results:
            return
        now = time.monotonic()
        if not force and now - self._last_cache_write < 1.5:
            return
        self._last_cache_write = now
        raw = self._raw_results if len(self._raw_results) != len(self.results) else None
        if self._result_cache.save(
            self._keyword, self.results, completed=completed, pages=self._pages_seen,
            merged_rows=self._merged_rows, raw_results=raw, dedupe=self._dedupe,
        ):
            self._cached_count = len(self.results)

    def _show_cache_menu(self) -> None:
        menu = QMenu(self)
        cached = self._result_cache.load()
        act_load = menu.addAction(
            f"载入上次缓存（{cached['keyword'] or '未命名'}，{len(cached['results'])} 条）"
            if cached and cached["results"] else "暂无缓存可载入"
        )
        act_load.setEnabled(bool(cached and cached["results"]))
        act_load.triggered.connect(lambda _=False: self.load_cached_results())
        act_clear_current = menu.addAction("清空当前结果")
        act_clear_current.setEnabled(bool(self.results))
        act_clear_current.triggered.connect(lambda _=False: self.clear_results())
        act_clear_disk = menu.addAction("删除磁盘缓存")
        act_clear_disk.triggered.connect(lambda _=False: self._result_cache.clear())
        menu.exec(self.cache_btn.mapToGlobal(self.cache_btn.rect().bottomLeft()))

    def load_cached_results(self) -> None:
        cached = self._result_cache.load()
        if not cached or not cached["results"]:
            self.status_label.setText("还没有可载入的搜索缓存")
            return
        self._keyword = cached["keyword"]
        self._raw_results = list(cached.get("raw_results") or cached["results"])
        self._merger = ResultMerger()
        for r in self._raw_results:
            self._merger.register(r)
        self._clear_batches()
        self._rebuild_from_raw()
        self._seq = len(self._raw_results)
        for i, r in enumerate(self._raw_results):
            r.extra["_seq"] = i  # _raw_results 本就是按抓取到达顺序追加的，恢复原始到达序号
        self._page = 1
        self._apply_sort()
        self._rebuild_table()
        self._sync_pager()
        self.batch_btn.setEnabled(bool(self.results))
        state = "已整理完成" if cached["completed"] else "未整理完（部分缓存）"
        merge_txt = f" · 已合并 {cached['merged_rows']} 条同类项" if self._dedupe and cached.get("merged_rows") else ""
        self.summary_label.setText(
            f"已载入缓存「{self._keyword}」共 {len(self.results)} 条（原站 {len(self._raw_results)} 条）"
            f"{merge_txt} · {cached['saved_at']} · {state}"
        )
        self.cache_hint.setText("上次缓存 · 重新搜索会抓取最新结果")
        self.status_label.setText(f"已载入缓存 {len(self.results)} 条")

    def clear_results(self) -> None:
        self.results = []
        self._raw_results = []
        self._merger = ResultMerger()
        self._merged_rows = 0
        self._clear_batches()
        self._seq = 0
        self._filtered_out = 0
        self._page = 1
        self.table.setRowCount(0)
        self._sync_pager()
        self.batch_btn.setEnabled(False)
        self.cache_hint.setText("")
        self.summary_label.setText("在上方输入关键词，一次搜索所有已启用的站点")

    # ---------- 搜索 ----------
    def _on_search_clicked(self) -> None:
        if self._worker is not None and self._worker.isRunning():
            self._worker.cancel()
            self.search_btn.setEnabled(False)
            self.search_btn.setText("正在停止…")
            self.status_label.setText("正在停止：已抓到的结果会保留")
            return
        self.start_search()

    def start_search(self, keyword: str | None = None) -> None:
        if self._worker is not None and self._worker.isRunning():
            return
        keyword = (self.keyword_edit.currentText() if keyword is None else keyword).strip()
        if not keyword:
            return
        self.sites = self.storage.load_sites()
        enabled = [s for s in self.sites if s.enabled]
        if not enabled:
            self._refresh_guide()
            QMessageBox.information(
                self, "还没有可用的站点", "先在「后台管理」里导入或添加搜索站点并勾选启用，然后再搜索。"
            )
            self.open_site_manager()
            return

        mode = self._mode
        terms = mode_terms(mode, keyword)
        log.info("界面发起搜索：「%s」，模式 %s，排序 %s", keyword, MODE_LABELS.get(mode, mode), self._sort_key)
        self._fill_history(self.storage.add_history(keyword), keep=keyword)

        # 重置结果
        self._keyword = keyword
        self.results = []
        self._raw_results = []
        self._merger = ResultMerger()
        self._merged_rows = 0
        self._seq = 0
        self._filtered_out = 0
        self._pages_seen = 0
        self._page = 1
        self._cached_count = 0
        self._search_completed = False
        self._clear_batches()
        self._last_cache_write = 0.0
        self._view_dirty = False
        self._refresh_timer.stop()
        self._result_cache.enabled = bool(self.settings.cache_results)
        self.table.setRowCount(0)
        self._sync_pager()
        batch = self._batch_pages()
        self.cache_hint.setText(
            f"后台抓取中 · 每 {batch} 页整理一批，可先翻页查看" if batch > 0
            else "后台抓取中 · 可先翻页查看"
        )
        self._total_sites = len(enabled)
        self._done_sites = 0
        self._site_status = {s.name: f"{s.name} 搜索中…" for s in enabled}

        extra = f"，拆成 {len(terms)} 个词分头搜" if mode == MODE_SCATTER and len(terms) > 1 else ""
        page_hint = (
            f"每站最多 {self.settings.max_pages} 页" if self.settings.max_pages
            else "按每个原站的尾页逐页抓取"
        )
        self.summary_label.setText(
            f"正在{('「' + MODE_LABELS.get(mode, '') + '」') if mode != MODE_NORMAL else ''}搜索「{keyword}」…"
            f"（{self._total_sites} 个站点{extra}，{page_hint}）"
        )
        self.status_label.setText("正在后台搜索…")
        self.progress.setRange(0, self._total_sites)
        self.progress.setValue(0)
        self.progress.show()
        self.search_btn.setEnabled(True)
        self.search_btn.setText("停止搜索")
        self.batch_btn.setEnabled(False)

        self._worker = SearchWorker(
            self.engine, keyword, enabled, self, terms=terms, max_pages=self.settings.max_pages,
        )
        self._worker.page_done.connect(self._on_page_done)
        self._worker.site_done.connect(self._on_site_done)
        self._worker.all_done.connect(self._on_all_done)
        self._worker.failed.connect(self._on_search_failed)
        self._worker.finished.connect(self._on_worker_finished)
        self._worker.start()

    def _on_page_done(self, oc: SiteSearchOutcome) -> None:
        """每抓完一页就追加显示，不等整站抓完。"""
        self._pages_seen += 1
        total = f"/{oc.total_pages}" if oc.total_pages else ""
        # 各站点进度只记在内存和日志里，不在底部逐站刷文字（站点多了会互相挤占）
        self._site_status[oc.site] = (
            f"{oc.site} 第 {oc.pages}{total} 页 · 本页 {len(oc.results)} 条"
        )

        ensure_scores(oc.results, self._keyword)
        kept, dropped = filter_by_mode(oc.results, self._keyword, self._mode)
        self._filtered_out += dropped

        added = 0
        merged_here = 0
        for r in kept:
            r.extra["_seq"] = self._seq
            self._seq += 1
            self._raw_results.append(r)
            if self._dedupe:
                # 合并同类项：info hash 相同、同名、或名字相近且大小相当，都并进已有条目
                if self._merger.add(r) is not None:
                    merged_here += 1
                    continue
            self._pending.append(r)
            added += 1
        self._merged_rows += merged_here

        if added:
            self._pending_pages += 1
            self.batch_btn.setEnabled(True)
            batch = self._batch_pages()
            if batch > 0 and self._pending_pages >= batch:
                # 攒够一个节点的页数：这一批马上按当前排序整理好，不用等全部站抓完
                self._commit_node()
            else:
                self._results_from_nodes()
        if added or merged_here:
            # 只合并了重复项时也要刷新，让来源列显示合并后的站数
            # 只缓存到内存并按需落盘，当前页节流刷新，不等整站抓完
            self._schedule_view_refresh()
            self._write_cache(completed=False)

    def _on_site_done(self, oc: SiteSearchOutcome) -> None:
        self._done_sites += 1
        self.progress.setValue(min(self._done_sites, self._total_sites))
        total = f"/{oc.total_pages}" if oc.total_pages else ""
        if oc.ok and oc.results:
            self._site_status[oc.site] = (
                f"{oc.site}：{len(oc.results)} 条 · {oc.pages}{total} 页 · {oc.elapsed:.1f}s"
            )
        elif oc.ok:
            self._site_status[oc.site] = f"{oc.site}：0 条（{oc.error or '无结果'}）"
        else:
            self._site_status[oc.site] = f"{oc.site}：失败（{oc.error}）"
        log.info("站点「%s」搜索结束：%s", oc.site, self._site_status.get(oc.site, ""))
        self._schedule_view_refresh()

    def _make_title_tip(self, r: MagnetResult) -> str:
        parts = [r.title]
        merged_count = int(r.extra.get("merged_count") or 1)
        if merged_count > 1:
            sites = r.extra.get("merged_sites") or []
            line = f"已合并 {merged_count - 1} 条同类项"
            if sites:
                line += "（来源：" + "、".join(str(s) for s in sites) + "）"
            parts.append(line)
            titles = r.extra.get("merged_titles") or []
            if titles:
                parts.append("合并的同名/近似标题：" + "；".join(str(t) for t in titles[:3]))
        hits = hits_of(r)
        if hits:
            parts.append("命中词：" + "、".join(hits))
        score = score_of(r)
        if score > 0:
            parts.append(f"相关度：{score:g}%")
        fmt = file_format(r.title)
        if fmt:
            parts.append(f"格式：{fmt}")
        origin = self._origin_url(r)
        if origin:
            parts.append(f"原站：{origin}")
        if r.magnet:
            parts.append(r.magnet)
        return "\n".join(parts)

    def _append_row(
        self,
        row: int | MagnetResult,
        r: MagnetResult | None = None,
        *,
        global_idx: int | None = None,
    ) -> None:
        """渲染一条数据行。兼容 `_append_row(r)` 与 `_append_row(row_idx, r, global_idx=...)`。"""
        if isinstance(row, MagnetResult):
            r = row
            row = self.table.rowCount()
        if r is None:
            return
        if global_idx is None:
            global_idx = self._page_offset() + row
        self.table.insertRow(row)
        self.table.setRowHeight(row, 36)
        title_item = QTableWidgetItem(r.title)
        title_item.setData(Qt.ItemDataRole.UserRole, int(global_idx))
        title_item.setToolTip(self._make_title_tip(r))
        self.table.setItem(row, COL_TITLE, title_item)

        score = score_of(r)
        score_item = QTableWidgetItem(f"{score:g}%" if score > 0 else "—")
        score_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
        hits = hits_of(r)
        score_tip = (("命中：" + "、".join(hits)) if hits else "标题里没有出现关键词")
        rank_score = r.extra.get("rank_score")
        if rank_score is not None:
            score_tip += (
                f"\n综合排序分：{rank_score}（{r.extra.get('rank_weight_desc', '')}）"
                f"\n加权得分明细：{r.extra.get('rank_detail', '')}"
                "\n大小按当前这批结果的整体分布折算：大文件集中靠前、小文件沉底，不硬分档。"
            )
        elif score > 0 or hits:
            score_tip += f"\n分数段参考：{relevance_band_label(score)}（仅作参考，排序不卡死分数段）"
        score_item.setToolTip(score_tip)
        self.table.setItem(row, COL_SCORE, score_item)

        fmt = file_format(r.title)
        fmt_item = QTableWidgetItem(fmt or "—")
        fmt_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
        fmt_item.setToolTip(f"文件格式：{fmt}" if fmt else "标题里没有可识别的文件扩展名")
        self.table.setItem(row, COL_FORMAT, fmt_item)

        for col, text in ((COL_SIZE, r.size or "—"), (COL_DATE, r.date or "—")):
            item = QTableWidgetItem(text)
            item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            if col == COL_DATE and r.date:
                item.setToolTip(r.date)
            self.table.setItem(row, col, item)
        merged_sites = r.extra.get("merged_sites") or []
        merged_count = int(r.extra.get("merged_count") or 1)
        site_text = r.site
        if merged_count > 1 and len(merged_sites) > 1:
            site_text = f"{r.site} 等{len(merged_sites)}站"
        site_item = QTableWidgetItem(site_text)
        site_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
        origin = self._origin_url(r)
        tip_parts = []
        if origin:
            tip_parts.append(origin)
        if merged_count > 1:
            tip_parts.append(f"合并了 {merged_count - 1} 条同类项")
            if merged_sites:
                tip_parts.append("来源：" + "、".join(str(s) for s in merged_sites))
        if tip_parts:
            site_item.setToolTip("\n".join(tip_parts))
        self.table.setItem(row, COL_SITE, site_item)
        self.table.setCellWidget(row, COL_ACTION, self._make_action_cell(global_idx))

    def _rebuild_table(self) -> None:
        """只渲染当前页的切片，全部结果留在 self.results 缓存里；跨档时插入分隔空隙行。"""
        self.table.clearSpans()
        self.table.setRowCount(0)
        start = self._page_offset()
        chunk = self.results[start:start + self._page_size]
        gaps = self._band_gaps_active()
        band_counts: dict[int, int] = {}
        if gaps:
            for r in self.results:
                b = relevance_band(score_of(r))
                band_counts[b] = band_counts.get(b, 0) + 1
        prev_band: int | None = None
        for offset, r in enumerate(chunk):
            global_idx = start + offset
            if gaps:
                b = relevance_band(score_of(r))
                if prev_band is not None and b != prev_band:
                    self._append_band_divider(b, band_counts.get(b, 0))
                prev_band = b
            self._append_row(self.table.rowCount(), r, global_idx=global_idx)
        self._sync_pager()

    def _append_band_divider(self, band_idx: int, count: int) -> None:
        """在换档处插入一条窄空隙带（不可选中、不参与复制/下载，不占结果序号）。"""
        row = self.table.rowCount()
        self.table.insertRow(row)
        self.table.setRowHeight(row, 24)
        lo, hi = band_idx * 10, min(100, band_idx * 10 + 10)
        text = f"　▸ 下面进入 {lo}%~{hi}% 分档（共 {count} 条）"
        bg = QColor("#e7edf6")
        fg = QColor("#3b5b8c")
        for col in range(self.table.columnCount()):
            it = QTableWidgetItem(text if col == 0 else "")
            it.setFlags(Qt.ItemFlag.NoItemFlags)
            it.setData(Qt.ItemDataRole.UserRole, -1)
            it.setBackground(bg)
            it.setForeground(fg)
            if col == 0:
                fnt = it.font()
                fnt.setBold(True)
                it.setFont(fnt)
                it.setTextAlignment(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft)
            self.table.setItem(row, col, it)
        self.table.setSpan(row, 0, 1, self.table.columnCount())

    def _make_action_cell(self, row: int) -> QWidget:
        w = QWidget()
        lay = QHBoxLayout(w)
        lay.setContentsMargins(4, 2, 4, 2)
        lay.setSpacing(4)
        r = self.results[row] if 0 <= row < len(self.results) else None
        default_dl = self._default_downloader()

        btn_copy = QPushButton("复制")
        btn_copy.setObjectName("cellBtn")
        btn_copy.setFixedHeight(24)
        btn_copy.setToolTip("复制磁力链接")
        btn_copy.setEnabled(bool(r and r.magnet))
        btn_copy.clicked.connect(lambda _=False, row=row: self.copy_magnet(row))

        btn_dl = QPushButton("下载")
        btn_dl.setObjectName("cellBtn")
        btn_dl.setFixedHeight(24)
        btn_dl.setToolTip(f"用「{default_dl.name}」下载这条资源")
        btn_dl.setEnabled(bool(r and r.magnet))
        btn_dl.clicked.connect(lambda _=False, row=row: self.download_magnet(row))

        btn_content = QPushButton("内容")
        btn_content.setObjectName("cellBtn")
        btn_content.setFixedHeight(24)
        btn_content.setToolTip("在软件里直接查看这条链接内部包含的文件列表、大小和详情参数（读原站详情页）")
        btn_content.clicked.connect(lambda _=False, row=row: self.show_result_content(row))

        btn_detail = QPushButton("原站")
        btn_detail.setObjectName("cellBtn")
        btn_detail.setFixedHeight(24)
        origin = self._origin_url(r) if r else ""
        if r and r.detail_url:
            btn_detail.setToolTip("在浏览器里打开这条结果在原站的页面")
        elif origin:
            btn_detail.setToolTip("这条结果没有单条详情页，在浏览器里打开原站搜索结果页查看")
        else:
            btn_detail.setToolTip("这条结果没有可打开的原站地址")
        btn_detail.setEnabled(bool(origin))
        btn_detail.clicked.connect(lambda _=False, row=row: self.open_detail(row))

        lay.addWidget(btn_copy)
        lay.addWidget(btn_dl)
        lay.addWidget(btn_content)
        lay.addWidget(btn_detail)
        return w

    def _on_all_done(self, outcomes: list) -> None:
        ok_sites = sum(1 for o in outcomes if o.ok and o.results)
        self._done_pages = sum(o.pages for o in outcomes)
        self._done_total_sites = len(outcomes)
        self._done_ok_sites = ok_sites
        if self.results or self._filtered_out:
            self._update_done_summary()
        else:
            self.summary_label.setText(
                f"没找到结果。{len(outcomes)} 个站点已完成，"
                "可到「后台管理 → 运行日志」看每个站点的返回情况"
            )
        self._refresh_timer.stop()
        self._search_completed = True
        # 全部抓完：临时节点合并成一份总结果，按当前排序统一整理
        self._clear_batches()
        self._apply_sort()
        self._flush_view()
        self._write_cache(completed=True, force=True)
        self.cache_hint.setText("全部整理完成" if self.results else "本次搜索没有结果")

    def _on_search_failed(self, message: str) -> None:
        self.status_label.setText("搜索出错")
        QMessageBox.warning(self, "搜索出错", f"聚合搜索过程中出错：{message}")

    def _on_worker_finished(self) -> None:
        self.progress.hide()
        self.search_btn.setEnabled(True)
        self.search_btn.setText("搜索")
        if self._view_dirty:
            self._refresh_timer.stop()
            self._flush_view()
        if not self._search_completed:
            self._write_cache(completed=False, force=True)
        if self.results and self._done_sites < self._total_sites:
            self.cache_hint.setText("已停止搜索 · 已抓到的结果可翻页查看")
        if self._worker is not None:
            self._worker.deleteLater()
            self._worker = None

    # ---------- 原站 ----------
    @staticmethod
    def _origin_url(r: MagnetResult | None) -> str:
        """结果在原站上能打开的地址：优先单条详情页，其次原站浏览页，最后本次请求地址。"""
        if r is None:
            return ""
        return (r.detail_url or r.web_url or r.source_url or "").strip()

    # ---------- 下载器 ----------
    def _downloader_list(self) -> list[Downloader]:
        dls = list(self.settings.downloaders or [])
        if not dls:
            dls = ensure_downloaders(dls)
            self.settings.downloaders = dls
        return dls

    def _default_downloader(self) -> Downloader:
        dls = self._downloader_list()
        return dls[0] if dls else system_default()

    def download_magnet(self, row: int, downloader: Downloader | None = None) -> None:
        if not (0 <= row < len(self.results)):
            return
        r = self.results[row]
        if not r.magnet:
            self.status_label.setText("这条结果没有磁力链接，可以点「原站」去原站查看")
            return
        dl = downloader or self._default_downloader()
        ok, msg = launch_downloader(dl, r.magnet)
        short = r.title if len(r.title) <= 30 else r.title[:30] + "…"
        fmt = file_format(r.title)
        log.info("用下载器「%s」打开资源「%s」（格式 %s）：%s", dl.name, short, fmt or "未知", msg)
        if ok:
            self.status_label.setText(f"{msg}：{short}" + (f"（{fmt}）" if fmt else ""))
        else:
            self.status_label.setText(msg)
            QMessageBox.warning(self, "下载失败", msg)

    # ---------- 结果操作 ----------
    def copy_magnet(self, row: int) -> None:
        if not (0 <= row < len(self.results)):
            return
        r = self.results[row]
        if not r.magnet:
            self.status_label.setText("这条结果没有磁力链接，可以点「原站」去原站查看")
            return
        QGuiApplication.clipboard().setText(r.magnet)
        short = r.title if len(r.title) <= 30 else r.title[:30] + "…"
        self.status_label.setText(f"已复制磁力链接：{short}")

    def open_detail(self, row: int) -> None:
        if not (0 <= row < len(self.results)):
            return
        r = self.results[row]
        url = self._origin_url(r)
        if not url:
            self.status_label.setText("这条结果没有可打开的原站地址")
            return
        short = r.title if len(r.title) <= 30 else r.title[:30] + "…"
        log.info("在浏览器打开原站：%s（%s）", url, short)
        QDesktopServices.openUrl(QUrl(url))
        self.status_label.setText(f"已在浏览器打开原站：{short}")

    def preview_magnet(self, row: int) -> None:
        """打开磁力预览窗口（异步查询 whatslink.info 的元数据与截图）。"""
        if not (0 <= row < len(self.results)):
            return
        r = self.results[row]
        if not r.magnet:
            self.status_label.setText("这条结果没有磁力链接，无法预览；可以点「原站」去原站查看")
            return
        dlg = PreviewDialog(r, proxy=self.settings.proxy, parent=self)
        dlg.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self._preview_dialogs.append(dlg)
        dlg.finished.connect(lambda _=0, d=dlg: self._forget_preview(d))
        dlg.show()
        dlg.raise_()
        short = r.title if len(r.title) <= 30 else r.title[:30] + "…"
        log.info("打开磁力预览：%s（%s）", short, r.site)
        self.status_label.setText(f"正在预览：{short}")

    def _forget_preview(self, dlg) -> None:
        try:
            self._preview_dialogs.remove(dlg)
        except ValueError:
            pass

    # ---------- 原站内部内容（文件列表） ----------
    def _index_of_result(self, res: MagnetResult) -> int:
        for i, x in enumerate(self.results):
            if x is res:
                return i
        return -1

    def show_result_content(self, row: int, _dlg=None) -> None:
        """弹出「链接内部内容」窗口，后台去原站详情页抓内部文件列表。"""
        if not (0 <= row < len(self.results)):
            return
        r = self.results[row]
        site = next((s for s in self.sites if s.name == r.site), None)

        def find_idx() -> int:
            idx = self._index_of_result(r)
            if idx >= 0:
                return idx
            return next((i for i, x in enumerate(self.results) if x.magnet and x.magnet == r.magnet), -1)

        def do_download() -> None:
            idx = find_idx()
            if idx >= 0:
                self.download_magnet(idx)
            elif r.magnet:
                from core.downloaders import launch_downloader

                launch_downloader(self._default_downloader(), r.magnet)

        def do_preview() -> None:
            idx = find_idx()
            if idx >= 0:
                self.preview_magnet(idx)

        def do_origin() -> None:
            url = (r.detail_url or self._origin_url(r) or "").strip()
            if url:
                QDesktopServices.openUrl(QUrl(url))

        dlg = DetailContentDialog(
            r,
            parent=self,
            on_download=do_download if r.magnet else None,
            on_preview=do_preview if r.magnet else None,
            on_open_origin=do_origin if (r.detail_url or self._origin_url(r)) else None,
        )
        dlg.refresh_requested.connect(lambda d=dlg, res=r, st=site: self._start_detail_load(d, res, st, True))
        self._detail_dialogs.append(dlg)
        dlg.finished.connect(lambda _=0, d=dlg: self._forget_detail_dialog(d))
        dlg.show()
        dlg.raise_()
        self._start_detail_load(dlg, r, site, False)

    def _forget_detail_dialog(self, dlg) -> None:
        try:
            self._detail_dialogs.remove(dlg)
        except ValueError:
            pass

    def _start_detail_load(self, dlg: DetailContentDialog, r: MagnetResult, site, force: bool) -> None:
        from core.detail_info import DetailContent

        cached = r.extra.get("_detail_cache")
        if cached and not force:
            dlg.apply_content(DetailContent.from_cache(cached))
            return
        if not r.detail_url and not force:
            # 没有详情页的接口型结果不需要起线程，直接本地生成说明
            from core.detail_info import fetch_detail_content

            dlg.apply_content(fetch_detail_content(r, site, self.fetcher))
            return
        dlg.set_loading()
        worker = DetailLoadWorker(self.fetcher, r, site, force_refresh=force, parent=None)
        self._detail_workers.append(worker)
        worker.done.connect(lambda info, d=dlg: self._on_detail_loaded(d, info))
        worker.finished.connect(lambda w=worker: self._forget_detail_worker(w))
        worker.finished.connect(worker.deleteLater)
        worker.start()

    def _on_detail_loaded(self, dlg: DetailContentDialog, info) -> None:
        # 窗口已关闭就不再往已销毁的 C++ 控件上填数据
        if dlg not in self._detail_dialogs:
            return
        dlg.apply_content(info)

    def _forget_detail_worker(self, worker) -> None:
        try:
            self._detail_workers.remove(worker)
        except ValueError:
            pass

    def copy_all_magnets(self) -> None:
        magnets = [r.magnet for r in self.results if r.magnet]
        if not magnets:
            self.status_label.setText("当前没有可复制的磁力链接")
            return
        QGuiApplication.clipboard().setText("\n".join(magnets))
        self.status_label.setText(f"已复制 {len(magnets)} 条磁力链接到剪贴板")

    def _selected_rows(self) -> list[int]:
        """返回选中行在缓存结果里的全局序号（跨页、含分隔行时也正确）。"""
        total = len(self.results)
        return sorted({
            g for idx in self.table.selectedIndexes()
            if 0 <= idx.row() < self.table.rowCount()
            for g in (self._global_index(idx.row()),)
            if 0 <= g < total
        })

    def copy_selected_magnets(self, rows: list[int] | None = None) -> None:
        rows = self._selected_rows() if rows is None else rows
        magnets = [self.results[i].magnet for i in rows
                   if 0 <= i < len(self.results) and self.results[i].magnet]
        if not magnets:
            self.status_label.setText("选中的结果里没有可复制的磁力链接")
            return
        QGuiApplication.clipboard().setText("\n".join(magnets))
        self.status_label.setText(f"已复制选中的 {len(magnets)} 条磁力链接")

    def download_selected(self, rows: list[int], dl: Downloader | None = None) -> None:
        """借鉴聚磁帮的批量下载：把选中的磁力逐条交给选定的下载软件。"""
        targets = [
            self.results[i] for i in rows
            if 0 <= i < len(self.results) and self.results[i].magnet
        ]
        if not targets:
            self.status_label.setText("选中的结果里没有可下载的磁力链接")
            return
        if len(targets) >= 10:
            answer = QMessageBox.question(
                self, "批量下载",
                f"要把选中的 {len(targets)} 条结果逐条交给下载软件吗？\n"
                "条数较多时可能一次弹出多个下载窗口。",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if answer != QMessageBox.StandardButton.Yes:
                return
        dl = dl or self._default_downloader()
        ok_count = 0
        for r in targets:
            ok, _ = launch_downloader(dl, r.magnet)
            if ok:
                ok_count += 1
        self.status_label.setText(
            f"已用「{dl.name}」提交 {ok_count}/{len(targets)} 条下载任务"
        )
        log.info("批量下载：用「%s」提交 %d/%d 条", dl.name, ok_count, len(targets))

    def _show_batch_menu(self) -> None:
        rows = self._selected_rows()
        menu = QMenu(self)
        act_all = menu.addAction(f"复制全部磁力链接（{len(self.results)} 条）")
        act_all.setEnabled(bool(self.results))
        act_all.triggered.connect(lambda _=False: self.copy_all_magnets())
        menu.addSeparator()
        menu.addAction("全选本页", self.table.selectAll)
        menu.addAction("取消选择", self.table.clearSelection)
        menu.addSeparator()
        act_copy = menu.addAction(
            f"复制选中磁力（{len(rows)} 条）" if rows else "先选中结果再复制"
        )
        act_copy.setEnabled(bool(rows))
        act_copy.triggered.connect(lambda _=False: self.copy_selected_magnets(rows))
        for idx, dl in enumerate(self._downloader_list()):
            label = f"用「{dl.name}」批量下载" + ("（默认）" if idx == 0 else "")
            act = menu.addAction(label if rows else label + "（需先选中）")
            act.setEnabled(bool(rows))
            act.triggered.connect(lambda _=False, r=rows, d=dl: self.download_selected(r, d))
        menu.addSeparator()
        act_csv = menu.addAction(f"导出全部结果为 CSV（{len(self.results)} 条）…")
        act_csv.setEnabled(bool(self.results))
        act_csv.triggered.connect(lambda _=False: self.export_results("csv"))
        act_json = menu.addAction(f"导出全部结果为 JSON（{len(self.results)} 条）…")
        act_json.setEnabled(bool(self.results))
        act_json.triggered.connect(lambda _=False: self.export_results("json"))
        menu.exec(self.batch_btn.mapToGlobal(self.batch_btn.rect().bottomLeft()))

    def export_results(self, fmt: str) -> None:
        """把当前缓存的全部结果导出为 CSV / JSON。"""
        if not self.results:
            self.status_label.setText("当前没有可导出的结果")
            return
        ext = ".csv" if fmt == "csv" else ".json"
        safe_kw = re.sub(r'[\\/:*?"<>|]+', "_", (self._keyword or "搜索结果").strip()) or "搜索结果"
        default_path = str(Path.home() / f"磁力搜索_{safe_kw}{ext}")
        label = "CSV 文件 (*.csv)" if fmt == "csv" else "JSON 文件 (*.json)"
        path, _ = QFileDialog.getSaveFileName(self, "导出搜索结果", default_path, label)
        if not path:
            return
        if not path.lower().endswith(ext):
            path += ext
        try:
            if fmt == "csv":
                count = export_csv(path, self.results)
            else:
                count = export_json(path, self.results, keyword=self._keyword)
        except OSError as e:
            QMessageBox.warning(self, "导出失败", f"写入文件失败：{e}")
            return
        log.info("导出搜索结果 %d 条到 %s", count, path)
        self.status_label.setText(f"已导出 {count} 条结果到 {path}")

    def _on_double_click(self, row: int, _col: int) -> None:
        self.copy_magnet(self._global_index(row))

    def _copy_title(self, text: str) -> None:
        QGuiApplication.clipboard().setText(text)
        self.status_label.setText("已复制标题")

    def _open_url(self, url: str) -> None:
        if url:
            QDesktopServices.openUrl(QUrl(url))

    def _show_context_menu(self, pos) -> None:
        row = self.table.rowAt(pos.y())
        if row < 0 or row >= self.table.rowCount():
            return
        global_idx = self._global_index(row)
        if not (0 <= global_idx < len(self.results)):
            return
        selected = self._selected_rows()
        if global_idx not in selected:
            self.table.selectRow(row)
            selected = [global_idx]
        r = self.results[global_idx]
        menu = QMenu(self)

        # 多选时先给批量操作
        if len(selected) > 1:
            menu.addSection(f"已选 {len(selected)} 条")
            act_batch_copy = menu.addAction("复制选中磁力链接")
            act_batch_copy.triggered.connect(lambda _=False: self.copy_selected_magnets(selected))
            for idx, dl in enumerate(self._downloader_list()):
                label = f"用「{dl.name}」批量下载" + ("（默认）" if idx == 0 else "")
                act = menu.addAction(label)
                act.triggered.connect(lambda _=False, rr=selected, d=dl: self.download_selected(rr, d))
            menu.addSeparator()

        menu.addSection("当前这条" + (f"（{r.site}）" if r.site else ""))
        for idx, dl in enumerate(self._downloader_list()):
            label = f"用「{dl.name}」下载" + ("（默认）" if idx == 0 else "")
            act = menu.addAction(label)
            act.setEnabled(bool(r.magnet))
            act.triggered.connect(lambda _=False, g=global_idx, d=dl: self.download_magnet(g, d))
        act_copy = menu.addAction("复制磁力链接")
        act_copy.setEnabled(bool(r.magnet))
        act_copy.triggered.connect(lambda _=False, g=global_idx: self.copy_magnet(g))
        act_title = menu.addAction("复制标题")
        act_title.triggered.connect(lambda _=False, text=r.title: self._copy_title(text))
        act_content = menu.addAction("查看链接内部内容（文件列表与详情）")
        act_content.triggered.connect(lambda _=False, g=global_idx: self.show_result_content(g))
        act_preview = menu.addAction("磁力预览（查看文件与截图）")
        act_preview.setEnabled(bool(r.magnet))
        act_preview.triggered.connect(lambda _=False, g=global_idx: self.preview_magnet(g))
        act_detail = menu.addAction("打开原站详情页" if r.detail_url else "在原站查看")
        act_detail.setEnabled(bool(self._origin_url(r)))
        act_detail.triggered.connect(lambda _=False, g=global_idx: self.open_detail(g))
        act_source = menu.addAction("打开本次搜索页")
        act_source.setEnabled(bool(r.source_url))
        act_source.triggered.connect(lambda _=False, url=r.source_url: self._open_url(url))
        menu.addSeparator()
        menu.addAction("全选本页", self.table.selectAll)
        menu.addAction("取消选择", self.table.clearSelection)
        menu.exec(self.table.viewport().mapToGlobal(pos))

    # ---------- 后台 / 设置 / 日志 ----------
    def open_site_manager(self) -> None:
        if self._worker is not None and self._worker.isRunning():
            QMessageBox.information(self, "请稍候", "正在搜索中，等搜索结束后再修改站点。")
            return
        dlg = SiteManagerDialog(self.storage, self.fetcher, self)
        dlg.exec()
        self.sites = self.storage.load_sites()
        self._refresh_guide()

    def open_settings(self) -> None:
        dlg = SettingsDialog(self.settings, self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            new = dlg.result_settings()
            self.storage.save_settings(new)
            self.settings = new
            self.fetcher.update_settings(new)
            self.engine = SearchEngine(new, self.fetcher)
            self._result_cache.enabled = bool(new.cache_results)
            if new.dedupe != self._dedupe:
                self.dedupe_chk.blockSignals(True)
                self.dedupe_chk.setChecked(new.dedupe)
                self.dedupe_chk.blockSignals(False)
                self._on_dedupe_changed(new.dedupe)
            if new.page_size != self._page_size:
                self._page_size = max(20, min(1000, int(new.page_size or 100)))
                idx = self.page_size_combo.findData(self._page_size)
                if idx < 0:
                    self.page_size_combo.addItem(f"{self._page_size} 条", self._page_size)
                    idx = self.page_size_combo.findData(self._page_size)
                self.page_size_combo.blockSignals(True)
                self.page_size_combo.setCurrentIndex(idx)
                self.page_size_combo.blockSignals(False)
                self._page = 1
                self._rebuild_table()
            dls = self._downloader_list()
            log.info(
                "设置已更新：并发 %d，超时 %d 秒，代理 %s，下载器 %s",
                new.max_workers,
                new.timeout,
                new.proxy or "直连",
                "、".join(d.name for d in dls) or "无",
            )
            if self.results:
                self._rebuild_table()
            merge_state = "已合并同类项" if new.dedupe else "显示全部条目"
            self.status_label.setText(
                f"设置已保存，默认下载器：{self._default_downloader().name} · {merge_state}"
            )

    def open_log_window(self) -> None:
        if self._log_dialog is None:
            dlg = QDialog(self)
            dlg.setWindowTitle("运行日志")
            dlg.resize(980, 580)
            lay = QVBoxLayout(dlg)
            viewer = LogViewer(dlg)
            lay.addWidget(viewer)
            self._log_dialog = dlg
        self._log_dialog.show()
        self._log_dialog.raise_()

    # ---------- 导航站自动爬引 ----------
    def _check_auto_crawl(self) -> None:
        if self._crawl_worker is not None and self._crawl_worker.isRunning():
            return
        try:
            crawler = NavCrawler(self.storage, self.fetcher)
            if not crawler.is_due():
                return
            log.info("导航站到更新周期，开始后台自动爬引")
            self._crawl_worker = CrawlWorker(crawler, parent=self)
            self._crawl_worker.done.connect(self._on_auto_crawl_done)
            self._crawl_worker.finished.connect(self._on_auto_crawl_finished)
            self._crawl_worker.start()
        except Exception:
            log.exception("自动检查导航站更新失败")

    def _on_auto_crawl_finished(self) -> None:
        if self._crawl_worker is not None:
            self._crawl_worker.deleteLater()
            self._crawl_worker = None

    def _on_auto_crawl_done(self, report: dict) -> None:
        added = report.get("added", 0)
        if added:
            self.sites = self.storage.load_sites()
            self._refresh_guide()
            self.status_label.setText(f"导航站自动爬引：新增 {added} 个可用站点")
        log.info("自动爬引结束：候选 %d，试搜 %d，新增 %d",
                 report.get("candidates", 0), report.get("probed", 0), added)

    # ---------- 关闭 ----------
    def closeEvent(self, event) -> None:  # noqa: N802
        if self._worker is not None and self._worker.isRunning():
            self._worker.wait(2000)
        if self._crawl_worker is not None and self._crawl_worker.isRunning():
            self._crawl_worker.wait(2000)
        for w in list(self._detail_workers):
            if w.isRunning():
                w.wait(1500)
        log.info("程序退出")
        super().closeEvent(event)
