"""站点编辑对话框：新增/编辑单个站点，带解析规则测试。"""
from __future__ import annotations

from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QRadioButton,
    QScrollArea,
    QSpinBox,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from core.engine import SiteSearchOutcome
from core.fetcher import Fetcher
from core.models import ParseRule, SiteConfig
from core.parser import has_keyword_placeholder
from ui.workers import SiteTestWorker


class SiteEditorDialog(QDialog):
    """编辑一个站点。exec() 返回 Accepted 后用 build_config() 取结果。"""

    def __init__(
        self, site: SiteConfig | None, fetcher: Fetcher, title: str = "编辑站点", parent=None
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setMinimumSize(680, 480)
        self.resize(720, 780)
        self.fetcher = fetcher
        self._test_worker: SiteTestWorker | None = None
        self._build()
        if site is not None:
            self._load(site)

    # ---------- 界面 ----------
    def _build(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        # 内容放进滚动区，小屏幕上也能完整操作
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        content = QWidget()
        root = QVBoxLayout(content)
        root.setContentsMargins(12, 10, 12, 8)
        root.setSpacing(10)

        # 基本信息
        box = QGroupBox("基本信息")
        form = QFormLayout(box)
        form.setLabelAlignment(form.labelAlignment())

        self.name_edit = QLineEdit()
        self.name_edit.setPlaceholderText("例如：某磁力站")
        self.enabled_chk = QCheckBox("启用（参与聚合搜索）")
        self.enabled_chk.setChecked(True)
        name_row = QHBoxLayout()
        name_row.addWidget(self.name_edit, 1)
        name_row.addWidget(self.enabled_chk)
        form.addRow("站点名称", name_row)

        self.url_edit = QLineEdit()
        self.url_edit.setPlaceholderText("https://example.com/search?q={keyword}　需要翻页可加 &page={page}")
        form.addRow("搜索地址", self.url_edit)
        url_hint = QLabel(
            "把网站搜索后地址栏里的搜索词换成 {keyword}；关键词要 base64 的站用 {keyword_b64}；有分页再加 {page}。"
            "JSON 接口模式下填接口地址，关键词可以写在下面的请求体里。"
        )
        url_hint.setObjectName("hintLabel")
        url_hint.setWordWrap(True)
        form.addRow("", url_hint)

        self.web_url_edit = QLineEdit()
        self.web_url_edit.setPlaceholderText(
            "可选：原站网页版的搜索地址，例如 https://example.com/result?keyword={keyword}"
        )
        form.addRow("原站浏览地址", self.web_url_edit)
        web_hint = QLabel(
            "结果没有单条详情页时（例如 JSON 接口站），点「原站」用这个地址在浏览器里打开原站搜索结果页；"
            "留空则打开本次请求的地址。"
        )
        web_hint.setObjectName("hintLabel")
        web_hint.setWordWrap(True)
        form.addRow("", web_hint)

        row2 = QHBoxLayout()
        self.base_edit = QLineEdit()
        self.base_edit.setPlaceholderText("留空自动取站点域名")
        self.encoding_combo = QComboBox()
        self.encoding_combo.setEditable(True)
        self.encoding_combo.addItems(["", "utf-8", "gbk", "gb2312", "big5"])
        self.encoding_combo.setCurrentText("")
        self.timeout_spin = QSpinBox()
        self.timeout_spin.setRange(3, 120)
        self.timeout_spin.setSuffix(" 秒")
        self.timeout_spin.setValue(15)
        row2.addWidget(self.base_edit, 1)
        row2.addWidget(QLabel("编码"))
        row2.addWidget(self.encoding_combo)
        row2.addWidget(QLabel("超时"))
        row2.addWidget(self.timeout_spin)
        form.addRow("基础地址", row2)

        self.headers_edit = QPlainTextEdit()
        self.headers_edit.setPlaceholderText("每行一条，例如：\nReferer: https://example.com/")
        self.headers_edit.setFixedHeight(54)
        form.addRow("附加请求头", self.headers_edit)

        self.follow_chk = QCheckBox("列表页里没有磁力链接时，逐个进详情页去找（会慢一些）")
        form.addRow("", self.follow_chk)

        self.note_edit = QLineEdit()
        self.note_edit.setPlaceholderText("备注（可选）")
        form.addRow("备注", self.note_edit)
        root.addWidget(box)

        # 解析规则
        pbox = QGroupBox("结果解析规则")
        pv = QVBoxLayout(pbox)
        mode_row = QHBoxLayout()
        self.mode_css = QRadioButton("CSS 选择器（常用）")
        self.mode_regex = QRadioButton("正则表达式")
        self.mode_json = QRadioButton("JSON 接口")
        self.mode_css.setChecked(True)
        for rb in (self.mode_css, self.mode_regex, self.mode_json):
            rb.toggled.connect(self._on_mode_toggled)
            mode_row.addWidget(rb)
        mode_row.addStretch(1)
        pv.addLayout(mode_row)

        self.stack = QStackedWidget()
        # --- CSS 页 ---
        css_page = QWidget()
        cform = QFormLayout(css_page)
        cform.setContentsMargins(0, 0, 0, 0)
        self.item_edit = QLineEdit()
        self.item_edit.setPlaceholderText("每条结果的外层元素，例如 tr.list-item 或 .result-item")
        self.title_edit = QLineEdit()
        self.title_edit.setPlaceholderText("a")
        self.magnet_edit = QLineEdit()
        self.magnet_edit.setPlaceholderText('a[href^="magnet:"]@href')
        self.size_edit = QLineEdit()
        self.size_edit.setPlaceholderText("td.size")
        self.date_edit = QLineEdit()
        self.date_edit.setPlaceholderText("td.date")
        self.detail_edit = QLineEdit()
        self.detail_edit.setPlaceholderText("a@href")
        cform.addRow("条目容器", self.item_edit)
        cform.addRow("标题", self.title_edit)
        cform.addRow("磁力链接", self.magnet_edit)
        cform.addRow("大小", self.size_edit)
        cform.addRow("时间", self.date_edit)
        cform.addRow("详情页", self.detail_edit)
        css_hint = QLabel(
            "字段写法：只写选择器取文字；写「选择器@属性」取属性值（如 a@href）。"
            "「条目容器」留空时把整页当一条。"
        )
        css_hint.setObjectName("hintLabel")
        css_hint.setWordWrap(True)
        cform.addRow("", css_hint)
        self.stack.addWidget(css_page)

        # --- 正则页 ---
        rx_page = QWidget()
        rform = QFormLayout(rx_page)
        rform.setContentsMargins(0, 0, 0, 0)
        self.regex_edit = QPlainTextEdit()
        self.regex_edit.setPlaceholderText(
            '每条结果匹配一次，例如：\n<a href="(?P<magnet>magnet:\\?[^"]+)"[^>]*>(?P<title>[^<]+)</a>'
        )
        self.regex_edit.setFixedHeight(74)
        self.flags_edit = QLineEdit("s")
        self.flags_edit.setPlaceholderText("s=跨行匹配 i=忽略大小写 m=多行")
        rform.addRow("整条正则", self.regex_edit)
        rform.addRow("正则标志", self.flags_edit)
        rx_hint = QLabel(
            "可用命名分组：(?P<title>…) (?P<magnet>…) (?P<size>…) (?P<date>…) (?P<detail>…)。"
            "没写 (?P<magnet>) 时会在整条匹配里自动找 magnet 链接。"
        )
        rx_hint.setObjectName("hintLabel")
        rx_hint.setWordWrap(True)
        rform.addRow("", rx_hint)
        self.stack.addWidget(rx_page)

        # --- JSON 接口页 ---
        js_page = QWidget()
        jform = QFormLayout(js_page)
        jform.setContentsMargins(0, 0, 0, 0)
        self.json_item_edit = QLineEdit()
        self.json_item_edit.setPlaceholderText("data.list")
        self.json_title_edit = QLineEdit()
        self.json_title_edit.setPlaceholderText("name")
        self.json_magnet_edit = QLineEdit()
        self.json_magnet_edit.setPlaceholderText("magnet:?xt=urn:btih:{hash}")
        self.json_size_edit = QLineEdit()
        self.json_size_edit.setPlaceholderText("size_format")
        self.json_date_edit = QLineEdit()
        self.json_date_edit.setPlaceholderText("created_at")
        self.json_detail_edit = QLineEdit()
        self.json_detail_edit.setPlaceholderText("详情页字段名（可选）")
        self.post_body_edit = QPlainTextEdit()
        self.post_body_edit.setPlaceholderText(
            '留空则用 GET 请求；填写则用 POST 按 JSON 发送，例如：\n{"page": {page}, "keyword": "{keyword}"}'
        )
        self.post_body_edit.setFixedHeight(64)
        jform.addRow("列表路径", self.json_item_edit)
        jform.addRow("标题字段", self.json_title_edit)
        jform.addRow("磁力字段", self.json_magnet_edit)
        jform.addRow("大小字段", self.json_size_edit)
        jform.addRow("时间字段", self.json_date_edit)
        jform.addRow("详情页字段", self.json_detail_edit)
        jform.addRow("POST 请求体", self.post_body_edit)
        js_hint = QLabel(
            "列表路径用点号分隔（如 data.list）。字段直接写 JSON 里的键名，"
            "也可以用 {键名} 拼模板（如 magnet:?xt=urn:btih:{hash}）。"
        )
        js_hint.setObjectName("hintLabel")
        js_hint.setWordWrap(True)
        jform.addRow("", js_hint)
        self.stack.addWidget(js_page)
        pv.addWidget(self.stack)
        root.addWidget(pbox)

        # 测试
        tbox = QGroupBox("测试解析")
        tv = QVBoxLayout(tbox)
        trow = QHBoxLayout()
        trow.addWidget(QLabel("测试关键词"))
        self.test_kw_edit = QLineEdit("1080p")
        trow.addWidget(self.test_kw_edit, 1)
        self.test_btn = QPushButton("测试")
        self.test_btn.clicked.connect(self._run_test)
        trow.addWidget(self.test_btn)
        tv.addLayout(trow)
        self.test_status = QLabel("点「测试」会用当前填写的配置实际搜一次，看能不能解析出结果。")
        self.test_status.setObjectName("hintLabel")
        self.test_status.setWordWrap(True)
        tv.addWidget(self.test_status)
        self.test_output = QPlainTextEdit()
        self.test_output.setReadOnly(True)
        self.test_output.setFixedHeight(92)
        tv.addWidget(self.test_output)
        root.addWidget(tbox)

        root.addStretch(1)
        scroll.setWidget(content)
        outer.addWidget(scroll, 1)

        btn_row = QHBoxLayout()
        btn_row.setContentsMargins(12, 8, 12, 10)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.button(QDialogButtonBox.Ok).setText("保存")
        buttons.button(QDialogButtonBox.Cancel).setText("取消")
        buttons.accepted.connect(self._on_save)
        buttons.rejected.connect(self.reject)
        btn_row.addWidget(buttons)
        outer.addLayout(btn_row)

    def _on_mode_toggled(self, checked: bool) -> None:
        if not checked:
            return
        if self.mode_css.isChecked():
            self.stack.setCurrentIndex(0)
        elif self.mode_regex.isChecked():
            self.stack.setCurrentIndex(1)
        else:
            self.stack.setCurrentIndex(2)

    # ---------- 读写 ----------
    def _load(self, site: SiteConfig) -> None:
        self.name_edit.setText(site.name)
        self.enabled_chk.setChecked(site.enabled)
        self.url_edit.setText(site.search_url)
        self.web_url_edit.setText(site.web_url)
        self.base_edit.setText(site.base_url)
        self.encoding_combo.setCurrentText(site.encoding or "")
        self.timeout_spin.setValue(site.timeout or 15)
        self.headers_edit.setPlainText(
            "\n".join(f"{k}: {v}" for k, v in site.headers.items())
        )
        self.follow_chk.setChecked(site.follow_detail)
        self.note_edit.setText(site.note)
        p = site.parse
        mode = (p.mode or "css").lower()
        self.mode_regex.setChecked(mode == "regex")
        self.mode_json.setChecked(mode == "json")
        self.mode_css.setChecked(mode not in ("regex", "json"))
        self.stack.setCurrentIndex({"regex": 1, "json": 2}.get(mode, 0))
        self.item_edit.setText(p.item)
        self.title_edit.setText(p.title)
        self.magnet_edit.setText(p.magnet)
        self.size_edit.setText(p.size)
        self.date_edit.setText(p.date)
        self.detail_edit.setText(p.detail)
        self.regex_edit.setPlainText(p.regex_item)
        self.flags_edit.setText(p.regex_flags or "s")
        self.json_item_edit.setText(p.item)
        self.json_title_edit.setText(p.title)
        self.json_magnet_edit.setText(p.magnet)
        self.json_size_edit.setText(p.size)
        self.json_date_edit.setText(p.date)
        self.json_detail_edit.setText(p.detail)
        self.post_body_edit.setPlainText(site.post_body or "")

    def build_config(self) -> SiteConfig:
        headers: dict[str, str] = {}
        for line in self.headers_edit.toPlainText().splitlines():
            line = line.strip()
            if not line or ":" not in line:
                continue
            k, _, v = line.partition(":")
            if k.strip():
                headers[k.strip()] = v.strip()
        is_css = self.mode_css.isChecked()
        is_regex = self.mode_regex.isChecked()
        is_json = self.mode_json.isChecked()
        if is_css:
            parse = ParseRule(
                mode="css",
                item=self.item_edit.text().strip(),
                title=self.title_edit.text().strip(),
                magnet=self.magnet_edit.text().strip(),
                size=self.size_edit.text().strip(),
                date=self.date_edit.text().strip(),
                detail=self.detail_edit.text().strip(),
            )
        elif is_regex:
            parse = ParseRule(
                mode="regex",
                regex_item=self.regex_edit.toPlainText().strip(),
                regex_flags=self.flags_edit.text().strip() or "s",
            )
        else:
            parse = ParseRule(
                mode="json",
                item=self.json_item_edit.text().strip(),
                title=self.json_title_edit.text().strip(),
                magnet=self.json_magnet_edit.text().strip(),
                size=self.json_size_edit.text().strip(),
                date=self.json_date_edit.text().strip(),
                detail=self.json_detail_edit.text().strip(),
            )
        post_body = self.post_body_edit.toPlainText().strip()
        return SiteConfig(
            name=self.name_edit.text().strip(),
            search_url=self.url_edit.text().strip(),
            web_url=self.web_url_edit.text().strip(),
            base_url=self.base_edit.text().strip(),
            enabled=self.enabled_chk.isChecked(),
            method="POST" if post_body else "GET",
            encoding=self.encoding_combo.currentText().strip(),
            timeout=self.timeout_spin.value(),
            headers=headers,
            parse=parse,
            post_body=post_body,
            follow_detail=self.follow_chk.isChecked(),
            note=self.note_edit.text().strip(),
        )

    # ---------- 动作 ----------
    def _config_error(self, cfg: SiteConfig) -> str:
        """返回配置缺什么；没问题返回空串。"""
        if not cfg.name:
            return "请填写站点名称。"
        if not cfg.search_url:
            return "请填写搜索地址，例如 https://example.com/search?q={keyword}"
        if has_keyword_placeholder(cfg.search_url):
            return ""
        if cfg.post_body and has_keyword_placeholder(cfg.post_body):
            return ""
        return (
            "搜索地址或 POST 请求体里必须包含 {keyword} 占位符，搜索时它会被替换成关键词。\n"
            "例如：https://example.com/search?q={keyword}"
        )

    def _on_save(self) -> None:
        cfg = self.build_config()
        err = self._config_error(cfg)
        if err:
            QMessageBox.warning(self, "配置不完整", err)
            return
        self.accept()

    def _run_test(self) -> None:
        if self._test_worker is not None:
            return
        cfg = self.build_config()
        if self._config_error(cfg):
            self.test_status.setText("搜索地址或 POST 请求体里需要包含 {keyword} 占位符才能测试。")
            return
        keyword = self.test_kw_edit.text().strip() or "1080p"
        self.test_btn.setEnabled(False)
        self.test_status.setText(f"正在请求并解析（关键词：{keyword}）…")
        self.test_output.clear()
        self._test_worker = SiteTestWorker(self.fetcher, cfg, keyword, self)
        self._test_worker.done.connect(self._on_test_done)
        self._test_worker.finished.connect(self._on_test_finished)
        self._test_worker.start()

    def _on_test_done(self, oc: SiteSearchOutcome) -> None:
        if oc.ok:
            msg = f"成功：解析出 {len(oc.results)} 条，耗时 {oc.elapsed} 秒"
            if oc.error:
                msg += f"（{oc.error}）"
            self.test_status.setText(msg)
            lines: list[str] = []
            for r in oc.results[:8]:
                lines.append(f"{r.title}  |  {r.size or '-'}  |  {r.date or '-'}")
                mag = r.magnet or ""
                lines.append("    " + (mag[:90] + ("…" if len(mag) > 90 else "") if mag else "（无磁力链接）"))
            if len(oc.results) > 8:
                lines.append(f"… 还有 {len(oc.results) - 8} 条未显示")
            self.test_output.setPlainText("\n".join(lines) if lines else "（这一页没解析出结果）")
        else:
            self.test_status.setText(f"失败：{oc.error}")
            detail = f"请求地址：{oc.url}\n错误：{oc.error}" if oc.url else f"错误：{oc.error}"
            self.test_output.setPlainText(detail)

    def _on_test_finished(self) -> None:
        self.test_btn.setEnabled(True)
        if self._test_worker is not None:
            self._test_worker.deleteLater()
            self._test_worker = None

    def done(self, result: int) -> None:
        # 关窗前等测试线程收尾，避免线程还在跑时对话框被销毁
        if self._test_worker is not None and self._test_worker.isRunning():
            self._test_worker.wait(15000)
        super().done(result)
