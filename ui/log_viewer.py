"""运行日志查看器：读 data/logs/app.log，支持关键词过滤，嵌入后台或单独开窗。"""
from __future__ import annotations

import html as html_lib

from PySide6.QtCore import QUrl
from PySide6.QtGui import QDesktopServices, QFontDatabase, QGuiApplication
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from core.logger import log_dir, log_file, search_log_lines

MAX_LINES = 800


class LogViewer(QWidget):
    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)

        bar = QHBoxLayout()
        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText("按关键词过滤日志，多个词用空格分隔（例如：站点名 失败）")
        self.search_edit.setClearButtonEnabled(True)
        self.search_edit.textChanged.connect(self.reload)
        bar.addWidget(self.search_edit, 1)

        self.refresh_btn = QPushButton("刷新")
        self.refresh_btn.clicked.connect(self.reload)
        bar.addWidget(self.refresh_btn)

        self.open_dir_btn = QPushButton("打开日志文件夹")
        self.open_dir_btn.clicked.connect(self._open_dir)
        bar.addWidget(self.open_dir_btn)

        self.copy_btn = QPushButton("复制当前显示")
        self.copy_btn.clicked.connect(self._copy_all)
        bar.addWidget(self.copy_btn)
        layout.addLayout(bar)

        self.text = QTextEdit()
        self.text.setReadOnly(True)
        self.text.setLineWrapMode(QTextEdit.NoWrap)
        mono = QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont)
        mono.setPointSize(9)
        self.text.setFont(mono)
        layout.addWidget(self.text, 1)

        self.status = QLabel()
        self.status.setObjectName("hintLabel")
        layout.addWidget(self.status)

        self.reload()

    def reload(self) -> None:
        keyword = self.search_edit.text().strip()
        lines = search_log_lines(keyword, limit=MAX_LINES)
        parts: list[str] = []
        for ln in lines:
            esc = html_lib.escape(ln)
            if "[ERROR]" in ln:
                parts.append(f'<span style="color:#c0392b">{esc}</span>')
            elif "[WARNING]" in ln:
                parts.append(f'<span style="color:#b9770e">{esc}</span>')
            else:
                parts.append(esc)
        self.text.setHtml("<br>".join(parts))
        bar = self.text.verticalScrollBar()
        bar.setValue(bar.maximum())
        if keyword:
            self.status.setText(
                f"日志文件：{log_file()}　·　最近 {MAX_LINES} 行中命中 {len(lines)} 行"
            )
        else:
            self.status.setText(f"日志文件：{log_file()}　·　显示最近 {len(lines)} 行")

    def _open_dir(self) -> None:
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(log_dir())))

    def _copy_all(self) -> None:
        QGuiApplication.clipboard().setText(self.text.toPlainText())
        self.status.setText("已复制当前显示的日志到剪贴板")
