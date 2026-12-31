"""「链接内部内容」窗口：展示从原站详情页抓到的内部文件列表、大小与详情参数。"""
from __future__ import annotations

from typing import Callable

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import (
    QAbstractItemView,
    QDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QTabWidget,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from core.detail_info import DetailContent
from core.models import MagnetResult


class _FileItem(QTreeWidgetItem):
    """大小列按实际字节数排序，而不是按字符串排（避免 10GB 排在 2GB 前面）。"""

    def __lt__(self, other: QTreeWidgetItem) -> bool:
        tree = self.treeWidget()
        if tree is not None and tree.sortColumn() == 1:
            return (self.data(1, Qt.ItemDataRole.UserRole) or 0) < (
                other.data(1, Qt.ItemDataRole.UserRole) or 0
            )
        return super().__lt__(other)


class DetailContentDialog(QDialog):
    """非模态窗口：可一边看内部文件列表，一边回到主窗口操作其它结果。"""

    refresh_requested = Signal()

    def __init__(
        self,
        result: MagnetResult,
        parent=None,
        *,
        on_download: Callable[[], None] | None = None,
        on_preview: Callable[[], None] | None = None,
        on_open_origin: Callable[[], None] | None = None,
    ) -> None:
        super().__init__(parent)
        self.result = result
        self._on_download = on_download
        self._on_preview = on_preview
        self._on_open_origin = on_open_origin
        self._info: DetailContent | None = None
        self._files = []

        short_title = result.title if len(result.title) <= 48 else result.title[:48] + "…"
        self.setWindowTitle(f"链接内部内容 - {short_title}")
        self.resize(920, 680)
        self.setMinimumSize(640, 460)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)

        root = QVBoxLayout(self)
        root.setSpacing(8)

        self.title_label = QLabel(result.title)
        self.title_label.setWordWrap(True)
        self.title_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        f = self.title_label.font()
        f.setBold(True)
        f.setPointSize(f.pointSize() + 1)
        self.title_label.setFont(f)
        root.addWidget(self.title_label)

        self.summary_label = QLabel("来源：" + (result.site or "未知"))
        self.summary_label.setWordWrap(True)
        self.summary_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        root.addWidget(self.summary_label)

        mag_row = QHBoxLayout()
        mag_row.addWidget(QLabel("磁力："))
        self.magnet_edit = QLineEdit(result.magnet or "")
        self.magnet_edit.setReadOnly(True)
        self.magnet_edit.setPlaceholderText("（这条结果暂无磁力链接）")
        mag_row.addWidget(self.magnet_edit, 1)
        self.copy_mag_btn = QPushButton("复制磁链")
        self.copy_mag_btn.setEnabled(bool(result.magnet))
        self.copy_mag_btn.clicked.connect(self._copy_magnet)
        mag_row.addWidget(self.copy_mag_btn)
        root.addLayout(mag_row)

        self.status_label = QLabel("正在准备加载…")
        self.status_label.setWordWrap(True)
        self.status_label.setObjectName("hintLabel")
        self.status_label.setStyleSheet("color: #2a5db0;")
        root.addWidget(self.status_label)

        self.tabs = QTabWidget()
        root.addWidget(self.tabs, 1)

        # Tab 1：内部文件列表
        tab_files = QWidget()
        fl = QVBoxLayout(tab_files)
        fl.setContentsMargins(6, 6, 6, 6)
        fl.setSpacing(6)

        filt_row = QHBoxLayout()
        filt_row.addWidget(QLabel("筛选文件："))
        self.filter_edit = QLineEdit()
        self.filter_edit.setPlaceholderText("输入文件名、目录或后缀（如 .mkv、4K、字幕）筛选内部文件…")
        self.filter_edit.setClearButtonEnabled(True)
        self.filter_edit.textChanged.connect(self._populate_files)
        filt_row.addWidget(self.filter_edit, 1)
        self.count_label = QLabel("0 个文件")
        self.count_label.setObjectName("hintLabel")
        filt_row.addWidget(self.count_label)
        fl.addLayout(filt_row)

        self.file_tree = QTreeWidget()
        self.file_tree.setColumnCount(2)
        self.file_tree.setHeaderLabels(["内部文件路径 / 名称", "大小"])
        self.file_tree.header().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.file_tree.header().setSectionResizeMode(1, QHeaderView.ResizeMode.Fixed)
        self.file_tree.setColumnWidth(1, 120)
        self.file_tree.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.file_tree.setAlternatingRowColors(True)
        self.file_tree.setRootIsDecorated(False)
        self.file_tree.setSortingEnabled(True)
        self.file_tree.sortByColumn(1, Qt.SortOrder.DescendingOrder)
        self.file_tree.setToolTip("双击任意一行复制该文件的完整路径/名称")
        self.file_tree.itemDoubleClicked.connect(self._copy_item_path)
        fl.addWidget(self.file_tree, 1)

        file_tip = QLabel("提示：列表来自原站详情页的「文件/文件meta」信息，反映这个磁力包内部真正包含的文件（可用来识别是否夹带广告文件或货不对板）。")
        file_tip.setWordWrap(True)
        file_tip.setObjectName("hintLabel")
        fl.addWidget(file_tip)
        self.tabs.addTab(tab_files, "内部文件列表 (0)")

        # Tab 2：详情参数与说明文字
        tab_text = QWidget()
        tl = QVBoxLayout(tab_text)
        tl.setContentsMargins(6, 6, 6, 6)
        self.meta_label = QLabel("详情参数")
        self.meta_label.setWordWrap(True)
        self.meta_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        tl.addWidget(self.meta_label)
        self.text_edit = QPlainTextEdit()
        self.text_edit.setReadOnly(True)
        self.text_edit.setPlaceholderText("这里显示原站详情页里的其它参数与说明文字。")
        tl.addWidget(self.text_edit, 1)
        self.tabs.addTab(tab_text, "详情参数与说明")

        # 底部按钮栏
        btns = QHBoxLayout()
        self.refresh_btn = QPushButton("刷新内容")
        self.refresh_btn.setToolTip("重新从原站详情页抓取一次（忽略本次缓存）")
        self.refresh_btn.clicked.connect(self.refresh_requested.emit)
        btns.addWidget(self.refresh_btn)

        self.copy_list_btn = QPushButton("复制文件列表")
        self.copy_list_btn.setToolTip("把当前列表（含筛选结果）按「路径\\t大小」复制到剪贴板")
        self.copy_list_btn.clicked.connect(self._copy_file_list)
        btns.addWidget(self.copy_list_btn)

        self.download_btn = QPushButton("下载这条")
        self.download_btn.setEnabled(bool(result.magnet and self._on_download))
        self.download_btn.clicked.connect(self._trigger_download)
        btns.addWidget(self.download_btn)

        self.preview_btn = QPushButton("截图/元数据预览")
        self.preview_btn.setToolTip("用 whatslink 查询预览截图（适合原站没有截图、想看画面时）")
        self.preview_btn.setEnabled(bool(result.magnet and self._on_preview))
        self.preview_btn.clicked.connect(self._trigger_preview)
        btns.addWidget(self.preview_btn)

        btns.addStretch(1)

        origin_text = "打开原站详情页" if result.detail_url else "打开原站页面"
        self.origin_btn = QPushButton(origin_text)
        self.origin_btn.setEnabled(self._on_open_origin is not None)
        self.origin_btn.clicked.connect(self._trigger_origin)
        btns.addWidget(self.origin_btn)

        close_btn = QPushButton("关闭")
        close_btn.clicked.connect(self.accept)
        btns.addWidget(close_btn)
        root.addLayout(btns)

    def set_loading(self, text: str = "正在抓取原站详情页的内部内容（文件列表、参数），请稍候…") -> None:
        self.status_label.setText(text)
        self.refresh_btn.setEnabled(False)

    def apply_content(self, info: DetailContent) -> None:
        self._info = info
        self._files = list(info.files)
        self.refresh_btn.setEnabled(True)
        # 同步结果对象上后来补齐的 magnet 等字段
        if info.magnet:
            self.result.magnet = self.result.magnet or info.magnet
            self.magnet_edit.setText(self.result.magnet)
            self.copy_mag_btn.setEnabled(True)
            self.download_btn.setEnabled(self._on_download is not None)
            self.preview_btn.setEnabled(self._on_preview is not None)

        parts: list[str] = []
        if self.result.site:
            parts.append(f"来源：{self.result.site}")
        if info.size_text or self.result.size:
            parts.append(f"总大小：{info.size_text or self.result.size}")
        if info.date_text or self.result.date:
            parts.append(f"时间：{info.date_text or self.result.date}")
        if info.file_count >= 0:
            parts.append(f"原站标称文件数：{info.file_count}")
        if self._files:
            parts.append(f"已解析到清单：{len(self._files)} 个")
        if info.infohash:
            parts.append(f"Hash：{info.infohash}")
        self.summary_label.setText("   ·   ".join(parts))

        # 文件树
        self.file_tree.setSortingEnabled(False)
        self.file_tree.clear()
        self._populate_files()
        self.file_tree.setSortingEnabled(True)
        self.file_tree.sortByColumn(1, Qt.SortOrder.DescendingOrder)

        tab_label = f"内部文件列表 ({len(self._files)})" if self._files else "内部文件列表 (0)"
        self.tabs.setTabText(0, tab_label)

        meta_lines = []
        if info.meta:
            for k, v in info.meta.items():
                meta_lines.append(f"{k}：{v}")
        if info.url:
            meta_lines.append(f"详情页地址：{info.url}")
        self.meta_label.setText("    |    ".join(meta_lines) if meta_lines else "（原站未提供额外参数标签）")
        self.text_edit.setPlainText("\n".join(info.text_lines))

        if not info.ok:
            self.status_label.setStyleSheet("color: #b04030;")
            self.status_label.setText(f"未取到详情页内容：{info.error}。{info.note}")
        elif info.from_site:
            self.status_label.setStyleSheet("color: #237a3b;")
            note = f"　{info.note}" if info.note and not self._files else ""
            self.status_label.setText(
                f"已从原站详情页读取到内容（{len(self._files)} 个文件条目）。{note}"
            )
        else:
            self.status_label.setStyleSheet("color: #2a5db0;")
            self.status_label.setText(info.note or "已显示本地信息。")

        # 没有文件清单时自动切到「详情参数与说明」页，避免面对空表
        if not self._files and (info.text_lines or info.meta or info.note or not info.ok):
            self.tabs.setCurrentIndex(1)
        else:
            self.tabs.setCurrentIndex(0)

    def _populate_files(self) -> None:
        kw = self.filter_edit.text().strip().lower()
        self.file_tree.clear()
        shown = 0
        for f in self._files:
            if kw and kw not in f.path.lower():
                continue
            it = _FileItem([f.path, f.size_text or "—"])
            it.setData(1, Qt.ItemDataRole.UserRole, int(f.size_bytes or 0))
            it.setToolTip(0, f"{f.path}\n{f.size_text}")
            it.setTextAlignment(1, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            self.file_tree.addTopLevelItem(it)
            shown += 1
        if kw:
            self.count_label.setText(f"筛选出 {shown} / 共 {len(self._files)} 个")
        else:
            self.count_label.setText(f"共 {len(self._files)} 个")

    def _copy_item_path(self, item: QTreeWidgetItem, _col: int) -> None:
        if not item:
            return
        QGuiApplication.clipboard().setText(item.text(0))
        self.status_label.setStyleSheet("color: #237a3b;")
        self.status_label.setText(f"已复制文件路径：{item.text(0)}")

    def _copy_file_list(self) -> None:
        lines = []
        for i in range(self.file_tree.topLevelItemCount()):
            it = self.file_tree.topLevelItem(i)
            lines.append(f"{it.text(0)}\t{it.text(1)}")
        if not lines:
            self.status_label.setStyleSheet("color: #2a5db0;")
            self.status_label.setText("当前列表为空，没有可复制的文件条目。")
            return
        QGuiApplication.clipboard().setText("\n".join(lines))
        self.status_label.setStyleSheet("color: #237a3b;")
        self.status_label.setText(f"已复制 {len(lines)} 条文件记录到剪贴板。")

    def _copy_magnet(self) -> None:
        m = self.magnet_edit.text().strip()
        if m:
            QGuiApplication.clipboard().setText(m)
            self.status_label.setStyleSheet("color: #237a3b;")
            self.status_label.setText("已复制磁力链接到剪贴板。")

    def _trigger_download(self) -> None:
        if self._on_download:
            self._on_download()

    def _trigger_preview(self) -> None:
        if self._on_preview:
            self._on_preview()

    def _trigger_origin(self) -> None:
        if self._on_open_origin:
            self._on_open_origin()
