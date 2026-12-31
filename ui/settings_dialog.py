"""设置对话框：下载软件关联、User-Agent、代理、并发数、超时、SSL 校验。"""
from __future__ import annotations

import os
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
)

from core.downloaders import Downloader, detect_downloaders, ensure_downloaders, system_default
from core.logger import get_logger
from core.storage import AppSettings
from ui.workers import ProxyTestWorker

log = get_logger("ui")

UA_PRESETS = [
    (
        "Chrome · Windows",
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36",
    ),
    (
        "Edge · Windows",
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36 Edg/126.0.0.0",
    ),
    (
        "Firefox · Windows",
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:128.0) Gecko/20100101 Firefox/128.0",
    ),
]


class DownloaderEditDialog(QDialog):
    """添加 / 编辑一个下载软件。"""

    def __init__(self, downloader: Downloader | None = None, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("下载软件")
        self.setMinimumWidth(520)
        root = QVBoxLayout(self)
        form = QFormLayout()

        self.name_edit = QLineEdit()
        self.name_edit.setPlaceholderText("例如：迅雷")
        form.addRow("名称", self.name_edit)

        path_row = QHBoxLayout()
        self.path_edit = QLineEdit()
        self.path_edit.setPlaceholderText(r"例如 C:\Program Files (x86)\Thunder Network\Thunder\Thunder.exe")
        browse = QPushButton("浏览…")
        browse.clicked.connect(self._browse)
        path_row.addWidget(self.path_edit, 1)
        path_row.addWidget(browse)
        form.addRow("程序路径", path_row)

        self.args_edit = QLineEdit("{magnet}")
        self.args_edit.setPlaceholderText("{magnet}")
        form.addRow("启动参数", self.args_edit)

        hint = QLabel(
            "启动参数里的 {magnet} 会被替换成磁力链接，{hash} 会被替换成 info hash。\n"
            "迅雷、qBittorrent、BitComet、Motrix 等一般保持 {magnet} 就行。\n"
            "程序路径留空表示交给系统默认关联的下载程序打开。"
        )
        hint.setObjectName("hintLabel")
        hint.setWordWrap(True)
        form.addRow("", hint)

        root.addLayout(form)

        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.button(QDialogButtonBox.Ok).setText("确定")
        buttons.button(QDialogButtonBox.Cancel).setText("取消")
        buttons.accepted.connect(self._on_accept)
        buttons.rejected.connect(self.reject)
        root.addWidget(buttons)

        if downloader is not None:
            self.name_edit.setText(downloader.name)
            self.path_edit.setText(downloader.path)
            self.args_edit.setText(downloader.args or "{magnet}")

    def _browse(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "选择下载程序", self.path_edit.text().strip() or str(Path.home()), "程序 (*.exe);;所有文件 (*)"
        )
        if path:
            self.path_edit.setText(os.path.normpath(path))

    def result_downloader(self) -> Downloader:
        name = self.name_edit.text().strip()
        path = self.path_edit.text().strip().strip('"').strip()
        if not path:
            return Downloader(name=name or "系统默认", path="", args=self.args_edit.text().strip() or "{magnet}")
        if not name:
            name = Path(path).stem
        return Downloader(name=name, path=path, args=self.args_edit.text().strip() or "{magnet}")

    def _on_accept(self) -> None:
        d = self.result_downloader()
        if not d.name:
            QMessageBox.warning(self, "缺少名称", "请填写下载软件的名称。")
            return
        if d.path and not Path(d.path).is_file():
            QMessageBox.warning(self, "找不到程序", f"这个路径下没有找到程序：\n{d.path}")
            return
        if "{magnet}" not in d.args and "{hash}" not in d.args:
            QMessageBox.warning(self, "启动参数有误", "启动参数里需要包含 {magnet} 或 {hash} 占位符。")
            return
        self.accept()


class SettingsDialog(QDialog):
    def __init__(self, settings: AppSettings, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("设置")
        self.setMinimumWidth(620)
        self._settings = settings
        self._downloaders: list[Downloader] = [Downloader(d.name, d.path, d.args) for d in settings.downloaders]
        if not self._downloaders:
            self._downloaders = ensure_downloaders([])

        root = QVBoxLayout(self)
        root.setSpacing(10)

        # ---------- 下载软件 ----------
        dl_box = QGroupBox("下载软件（结果的「下载」按钮和右键菜单使用）")
        dl_lay = QVBoxLayout(dl_box)
        dl_hint = QLabel(
            "列表第一项是默认下载器。点「自动检测」会查找本机已安装的迅雷、qBittorrent、BitComet、"
            "uTorrent、Motrix 等；也可以手动添加其它程序。"
        )
        dl_hint.setObjectName("hintLabel")
        dl_hint.setWordWrap(True)
        dl_lay.addWidget(dl_hint)

        self.dl_list = QListWidget()
        self.dl_list.setMinimumHeight(108)
        self.dl_list.setMaximumHeight(140)
        self.dl_list.itemDoubleClicked.connect(lambda _item: self._edit_downloader())
        dl_lay.addWidget(self.dl_list)

        btns = QHBoxLayout()
        btns.setSpacing(6)
        btn_detect = QPushButton("自动检测")
        btn_detect.setToolTip("重新扫描本机已安装的下载软件")
        btn_detect.clicked.connect(self._auto_detect)
        btn_add = QPushButton("添加…")
        btn_add.clicked.connect(self._add_downloader)
        self.btn_edit_dl = QPushButton("编辑…")
        self.btn_edit_dl.clicked.connect(self._edit_downloader)
        btn_del = QPushButton("删除")
        btn_del.clicked.connect(self._remove_downloader)
        self.btn_set_default = QPushButton("设为默认")
        self.btn_set_default.clicked.connect(self._set_default_downloader)
        for b in (btn_detect, btn_add, self.btn_edit_dl, btn_del, self.btn_set_default):
            btns.addWidget(b)
        btns.addStretch(1)
        dl_lay.addLayout(btns)
        root.addWidget(dl_box)

        # ---------- 抓取设置 ----------
        form = QFormLayout()

        self.ua_combo = QComboBox()
        self.ua_combo.addItem("自定义")
        for name, ua in UA_PRESETS:
            self.ua_combo.addItem(name, ua)
        self.ua_combo.currentIndexChanged.connect(self._apply_preset)
        self.ua_edit = QLineEdit(settings.user_agent)
        form.addRow("浏览器标识", self.ua_combo)
        form.addRow("User-Agent", self.ua_edit)
        ua_hint = QLabel("有些站点会拦截非浏览器请求，可以换成常见浏览器的标识。")
        ua_hint.setObjectName("hintLabel")
        form.addRow("", ua_hint)

        self._proxy_worker: ProxyTestWorker | None = None
        self.proxy_edit = QLineEdit(settings.proxy)
        self.proxy_edit.setPlaceholderText("例如 http://127.0.0.1:7890，留空直连")
        proxy_row = QHBoxLayout()
        proxy_row.setSpacing(6)
        proxy_row.addWidget(self.proxy_edit, 1)
        self.proxy_test_btn = QPushButton("测试代理")
        self.proxy_test_btn.setToolTip("先做 TCP 连通性检查，再经代理请求一次外网，结果会写入运行日志")
        self.proxy_test_btn.clicked.connect(self._test_proxy)
        proxy_row.addWidget(self.proxy_test_btn)
        form.addRow("代理地址", proxy_row)
        self.proxy_status_label = QLabel("")
        self.proxy_status_label.setObjectName("hintLabel")
        self.proxy_status_label.setWordWrap(True)
        form.addRow("", self.proxy_status_label)
        self.proxy_fallback_chk = QCheckBox(
            "代理预检不通过或请求失败时自动改用直连（直连失败也会再试代理）"
        )
        self.proxy_fallback_chk.setChecked(getattr(settings, "proxy_fallback", True))
        form.addRow("", self.proxy_fallback_chk)

        self.workers_spin = QSpinBox()
        self.workers_spin.setRange(1, 32)
        self.workers_spin.setValue(settings.max_workers)
        self.workers_spin.setSuffix(" 个")
        form.addRow("同时抓取的站点数", self.workers_spin)

        self.timeout_spin = QSpinBox()
        self.timeout_spin.setRange(3, 120)
        self.timeout_spin.setValue(settings.timeout)
        self.timeout_spin.setSuffix(" 秒")
        form.addRow("单站默认超时", self.timeout_spin)

        self.pages_spin = QSpinBox()
        self.pages_spin.setRange(0, 200)
        self.pages_spin.setValue(settings.max_pages)
        self.pages_spin.setSpecialValueText("按原站全部页")
        self.pages_spin.setSuffix(" 页")
        form.addRow("每站翻页上限", self.pages_spin)
        pages_hint = QLabel(
            "默认按原站的尾页一直翻，原网站给多少页就取多少页；遇到空页或重复页自动停止。\n"
            "如果某个站页数特别多、搜索太慢，可以在这里设置每站最多翻几页。"
        )
        pages_hint.setObjectName("hintLabel")
        pages_hint.setWordWrap(True)
        form.addRow("", pages_hint)

        self.page_size_spin = QSpinBox()
        self.page_size_spin.setRange(20, 1000)
        self.page_size_spin.setSingleStep(50)
        self.page_size_spin.setValue(settings.page_size)
        self.page_size_spin.setSuffix(" 条")
        form.addRow("结果每页显示", self.page_size_spin)
        page_hint = QLabel(
            "搜到的结果先缓存下来，表格每页只显示这里的条数；可以立刻翻页查看，"
            "后台继续抓完所有站点与页，页面不会卡顿。"
        )
        page_hint.setObjectName("hintLabel")
        page_hint.setWordWrap(True)
        form.addRow("", page_hint)

        self.batch_spin = QSpinBox()
        self.batch_spin.setRange(0, 200)
        self.batch_spin.setValue(max(0, int(getattr(settings, "batch_pages", 20))))
        self.batch_spin.setSpecialValueText("关闭（全部搜完再统一整理）")
        self.batch_spin.setSuffix(" 页")
        form.addRow("分批整理节点", self.batch_spin)
        batch_hint = QLabel(
            "不用等所有页抓完才排序：每抓满这里设的页数就算一个节点，"
            "这一批结果立刻按当前排序（大小、名称、时间等）整理好，边搜边翻页看；"
            "后面的页再按同样页数合成下一个节点，以此类推。"
        )
        batch_hint.setObjectName("hintLabel")
        batch_hint.setWordWrap(True)
        form.addRow("", batch_hint)

        self.dedupe_chk = QCheckBox("合并同类项（同名、或名字相近且大小相近的合并成一条）")
        self.dedupe_chk.setChecked(bool(settings.dedupe))
        form.addRow("是否合并同类项", self.dedupe_chk)
        dedupe_hint = QLabel(
            "取消勾选则显示全部：每个原站搜到的条目原样全部保留，不做合并；"
            "勾选后同名、或名字相近且文件大小差不多的自动并成一条。"
        )
        dedupe_hint.setObjectName("hintLabel")
        dedupe_hint.setWordWrap(True)
        form.addRow("", dedupe_hint)

        self.cache_chk = QCheckBox("把搜索结果缓存到本地（停止或重启后可从「缓存」菜单载入）")
        self.cache_chk.setChecked(settings.cache_results)
        form.addRow("", self.cache_chk)

        self.insecure_chk = QCheckBox("忽略 SSL 证书校验（有些站点证书过期时勾上）")
        self.insecure_chk.setChecked(not settings.verify_ssl)
        form.addRow("", self.insecure_chk)

        root.addLayout(form)

        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.button(QDialogButtonBox.Ok).setText("保存")
        buttons.button(QDialogButtonBox.Cancel).setText("取消")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        root.addWidget(buttons)

        self._reload_downloader_list()

    # ---------- 下载软件列表 ----------
    def _reload_downloader_list(self, select: int | None = None) -> None:
        self.dl_list.clear()
        for idx, d in enumerate(self._downloaders):
            prefix = "★ " if idx == 0 else "   "
            path_text = d.path or "系统默认关联的下载程序"
            item = QListWidgetItem(f"{prefix}{d.name}    {path_text}")
            item.setData(Qt.ItemDataRole.UserRole, idx)
            item.setToolTip(f"启动参数：{d.args or '{magnet}'}")
            self.dl_list.addItem(item)
        if select is not None and 0 <= select < self.dl_list.count():
            self.dl_list.setCurrentRow(select)
        elif self.dl_list.count():
            self.dl_list.setCurrentRow(0)

    def _selected_index(self) -> int:
        row = self.dl_list.currentRow()
        return row if 0 <= row < len(self._downloaders) else -1

    def _auto_detect(self) -> None:
        found = detect_downloaders(refresh=True)
        if not found:
            QMessageBox.information(
                self,
                "没有检测到",
                "没有找到常见的下载软件。可以点「添加…」手动指定程序路径，或保留「系统默认」。",
            )
            return
        if all(not d.path for d in self._downloaders):
            self._downloaders = []  # 原来只有「系统默认」时，用检测到的软件替换
        seen = {os.path.normcase(os.path.normpath(d.path)) for d in self._downloaders if d.path}
        added = 0
        for d in found:
            key = os.path.normcase(os.path.normpath(d.path))
            if key in seen:
                continue
            seen.add(key)
            self._downloaders.append(d)
            added += 1
        if not self._downloaders:
            self._downloaders = [system_default()]
        self._reload_downloader_list(max(0, len(self._downloaders) - 1) if added else 0)
        QMessageBox.information(
            self,
            "检测完成",
            f"检测到 {len(found)} 个下载软件，新加入 {added} 个。\n列表第一项为默认下载器。",
        )

    def _add_downloader(self) -> None:
        dlg = DownloaderEditDialog(None, self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            self._downloaders.append(dlg.result_downloader())
            self._reload_downloader_list(len(self._downloaders) - 1)

    def _edit_downloader(self) -> None:
        idx = self._selected_index()
        if idx < 0:
            return
        dlg = DownloaderEditDialog(self._downloaders[idx], self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            self._downloaders[idx] = dlg.result_downloader()
            self._reload_downloader_list(idx)

    def _remove_downloader(self) -> None:
        idx = self._selected_index()
        if idx < 0:
            return
        self._downloaders.pop(idx)
        if not self._downloaders:
            self._downloaders = [system_default()]
        self._reload_downloader_list(min(idx, len(self._downloaders) - 1))

    def _set_default_downloader(self) -> None:
        idx = self._selected_index()
        if idx <= 0:
            return
        d = self._downloaders.pop(idx)
        self._downloaders.insert(0, d)
        self._reload_downloader_list(0)

    # ---------- 其它设置 ----------
    def _apply_preset(self, index: int) -> None:
        ua = self.ua_combo.itemData(index)
        if ua:
            self.ua_edit.setText(ua)

    def _test_proxy(self) -> None:
        if self._proxy_worker is not None and self._proxy_worker.isRunning():
            return
        proxy = self.proxy_edit.text().strip()
        if not proxy:
            self.proxy_status_label.setText("没有填写代理地址，当前是直连。")
            return
        self.proxy_test_btn.setEnabled(False)
        self.proxy_test_btn.setText("测试中…")
        self.proxy_status_label.setText("正在检查代理连通性…")
        worker = ProxyTestWorker(proxy, self)
        worker.done.connect(self._on_proxy_tested)
        worker.finished.connect(self._on_proxy_worker_finished)
        self._proxy_worker = worker
        worker.start()

    def _on_proxy_tested(self, ok: bool, message: str) -> None:
        self.proxy_status_label.setText(message)
        self.proxy_test_btn.setEnabled(True)
        self.proxy_test_btn.setText("测试代理")
        log.info("代理测试：%s", message)

    def _on_proxy_worker_finished(self) -> None:
        if self._proxy_worker is not None:
            self._proxy_worker.deleteLater()
            self._proxy_worker = None

    def closeEvent(self, event) -> None:  # noqa: N802
        if self._proxy_worker is not None and self._proxy_worker.isRunning():
            self._proxy_worker.wait(9000)
        super().closeEvent(event)

    def result_settings(self) -> AppSettings:
        dl = [Downloader(d.name, d.path, d.args) for d in self._downloaders] or [system_default()]
        return AppSettings(
            user_agent=self.ua_edit.text().strip() or AppSettings().user_agent,
            proxy=self.proxy_edit.text().strip(),
            proxy_fallback=self.proxy_fallback_chk.isChecked(),
            max_workers=self.workers_spin.value(),
            timeout=self.timeout_spin.value(),
            verify_ssl=not self.insecure_chk.isChecked(),
            downloaders=dl,
            search_mode=self._settings.search_mode,
            sort_key=self._settings.sort_key,
            sort_desc=self._settings.sort_desc,
            sort_rules=[list(r) for r in getattr(self._settings, "sort_rules", [])],
            weight_sort=bool(getattr(self._settings, "weight_sort", True)),
            max_pages=self.pages_spin.value(),
            dedupe=self.dedupe_chk.isChecked(),
            page_size=self.page_size_spin.value(),
            cache_results=self.cache_chk.isChecked(),
            batch_pages=self.batch_spin.value(),
        )
