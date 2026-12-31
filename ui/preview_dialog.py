"""磁力预览对话框：展示 whatslink.info 返回的元数据与截图。"""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from core.models import MagnetResult
from core.preview import PreviewInfo
from ui.workers import PreviewWorker


class PreviewDialog(QDialog):
    """异步加载：先显示文字信息，截图拿到一张显示一张。"""

    def __init__(
        self,
        result: MagnetResult,
        proxy: str = "",
        parent=None,
        start: bool = True,
    ) -> None:
        super().__init__(parent)
        self.result = result
        self.proxy = proxy
        self._worker: PreviewWorker | None = None
        self._images = 0
        self.setWindowTitle("磁力预览")
        self.resize(760, 640)
        self.setMinimumSize(520, 420)

        root = QVBoxLayout(self)
        root.setSpacing(8)

        self.title_label = QLabel(result.title)
        self.title_label.setWordWrap(True)
        f = self.title_label.font()
        f.setBold(True)
        self.title_label.setFont(f)
        root.addWidget(self.title_label)

        self.info_label = QLabel("正在查询磁力元数据（whatslink.info），新磁力可能需要等一会…")
        self.info_label.setWordWrap(True)
        self.info_label.setObjectName("hintLabel")
        root.addWidget(self.info_label)

        line = QFrame()
        line.setFrameShape(QFrame.Shape.HLine)
        line.setFrameShadow(QFrame.Shadow.Sunken)
        root.addWidget(line)

        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._body = QWidget()
        self._images_layout = QVBoxLayout(self._body)
        self._images_layout.setContentsMargins(0, 0, 0, 0)
        self._images_layout.setSpacing(8)
        self._images_layout.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignHCenter)
        self.scroll.setWidget(self._body)
        root.addWidget(self.scroll, 1)

        footer = QHBoxLayout()
        self.status_label = QLabel("")
        self.status_label.setObjectName("hintLabel")
        footer.addWidget(self.status_label, 1)
        self.copy_btn = QPushButton("复制磁力链接")
        self.copy_btn.setEnabled(bool(result.magnet))
        self.copy_btn.clicked.connect(self._copy_magnet)
        footer.addWidget(self.copy_btn)
        close_btn = QPushButton("关闭")
        close_btn.clicked.connect(self.accept)
        footer.addWidget(close_btn)
        root.addLayout(footer)

        if start:
            self._start()

    def _start(self) -> None:
        self._worker = PreviewWorker(self.result.magnet, self.proxy, self)
        self._worker.meta_ready.connect(self._on_meta)
        self._worker.image_ready.connect(self._on_image)
        self._worker.finished.connect(self._on_worker_finished)
        self._worker.start()

    def _copy_magnet(self) -> None:
        from PySide6.QtGui import QGuiApplication

        if self.result.magnet:
            QGuiApplication.clipboard().setText(self.result.magnet)
            self.status_label.setText("已复制磁力链接")

    # ---------- 后台结果 ----------
    def _on_meta(self, info: PreviewInfo) -> None:
        if not info.ok:
            self.info_label.setText(f"无法获取预览：{info.error}")
            self.status_label.setText("预览失败")
            return
        parts: list[str] = []
        if info.name:
            parts.append(f"名称：{info.name}")
        parts.append(f"类型：{info.type_text}")
        if info.size_text:
            parts.append(f"大小：{info.size_text}")
        if info.count:
            parts.append(f"文件数：{info.count}")
        if info.screenshots:
            parts.append(f"截图：{len(info.screenshots)} 张")
        else:
            parts.append("暂无截图（新资源可能还在解析，稍后再试）")
        self.info_label.setText(" · ".join(parts))
        self.status_label.setText("正在加载截图…" if info.screenshots else "已获取元数据")
        if not info.screenshots:
            self.info_label.setText(self.info_label.text())

    def _on_image(self, data: bytes) -> None:
        pix = QPixmap()
        if not pix.loadFromData(data):
            return
        self._images += 1
        max_w = max(320, self.scroll.width() - 28)
        if pix.width() > max_w:
            pix = pix.scaledToWidth(max_w, Qt.TransformationMode.SmoothTransformation)
        label = QLabel()
        label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        label.setPixmap(pix)
        self._images_layout.addWidget(label)
        self.status_label.setText(f"已加载 {self._images} 张截图")

    def _on_worker_finished(self) -> None:
        if self._worker is not None:
            self._worker.deleteLater()
            self._worker = None
        if self.status_label.text() == "正在加载截图…":
            self.status_label.setText("已获取元数据")

    def closeEvent(self, event) -> None:  # noqa: N802
        if self._worker is not None and self._worker.isRunning():
            self._worker.stop()
            self._worker.wait(1500)
        super().closeEvent(event)
