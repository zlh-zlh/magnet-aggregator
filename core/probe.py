"""站点探测：给一个网站地址，自动找搜索表单、猜解析规则，生成一份站点配置初稿。"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from urllib.parse import quote_plus, urlparse

from bs4 import Tag

from .fetcher import Fetcher
from .models import ParseRule, SiteConfig
from .parser import (
    ParseError,
    add_page_placeholder,
    guess_page_param,
    guess_parse_rule,
    make_soup,
    parse_results,
)

_KEYWORD_HINTS = {
    "keyword", "keywords", "kw", "q", "word", "search", "wd", "query",
    "key", "k", "s", "searchword", "ss", "搜索",
}


@dataclass
class ProbeResult:
    ok: bool
    site: SiteConfig | None = None
    message: str = ""
    preview: list[dict] = field(default_factory=list)


def _normalize_url(url: str) -> str:
    url = (url or "").strip()
    if not url:
        return ""
    if not re.match(r"^https?://", url, re.I):
        if re.match(r"^[\w.-]+\.[a-z]{2,}(/|$|:|\?)", url, re.I):
            url = "https://" + url
        else:
            return ""
    return url


def _find_search_form(soup, page_url: str):
    """在页面里找最像搜索框的 form，返回 (form, input) 或 None。"""
    best = None
    for form in soup.find_all("form"):
        inputs = form.find_all(["input", "textarea"])
        chosen = None
        for inp in inputs:
            itype = (inp.get("type") or "text").lower()
            if itype in ("hidden", "submit", "button", "checkbox", "radio", "image", "file", "password"):
                continue
            name = (inp.get("name") or "").strip()
            if not name:
                continue
            hint = " ".join(
                str(x or "")
                for x in (name, inp.get("placeholder"), inp.get("id"),
                          " ".join(inp.get("class") or []))
            ).lower()
            tokens = set(re.split(r"[\s_\-\[\]]+", hint))
            score = 2 if tokens & _KEYWORD_HINTS else 0
            if itype == "search":
                score += 2
            if chosen is None or score > chosen[1]:
                chosen = (inp, score)
        if chosen is None:
            continue
        form_score = chosen[1] * 10 + len(inputs)
        if best is None or form_score > best[0]:
            best = (form_score, form, chosen[0])
    return (best[1], best[2]) if best else None


def _build_template(form, inp, page_url: str) -> tuple[str, str]:
    """根据表单生成搜索地址模板，返回 (模板, 方法)。"""
    method = (form.get("method") or "get").lower()
    name = (inp.get("name") or "").strip()
    action = (form.get("action") or "").strip()
    target = page_url.split("#")[0]
    if action:
        from urllib.parse import urljoin
        target = urljoin(page_url, action)
    if re.search(rf"[?&]{re.escape(name)}=[^&]*", target):
        template = re.sub(rf"([?&]{re.escape(name)}=)[^&]*", r"\1{keyword}", target)
    else:
        sep = "&" if "?" in target else "?"
        template = f"{target}{sep}{name}={{keyword}}"
    return template, method


def probe_site(url: str, fetcher: Fetcher, keyword: str = "1080p") -> ProbeResult:
    """探测一个网站：找搜索表单 + 猜解析规则 + 试搜一次给出预览。"""
    url = _normalize_url(url)
    if not url:
        return ProbeResult(False, message="请输入有效的网址，例如 https://example.com")
    res = fetcher.fetch(url)
    if not res.ok:
        return ProbeResult(False, message=f"打不开这个网址：{res.error}")

    page_url = res.final_url or url
    parts = urlparse(page_url)
    root = f"{parts.scheme}://{parts.netloc}"
    site = SiteConfig(name=parts.hostname or "新站点", search_url="", base_url=root)
    page_param = guess_page_param(res.text)
    notes: list[str] = []

    soup = make_soup(res.text)
    form_info = _find_search_form(soup, page_url)
    rules_html = ""
    if form_info:
        form, inp = form_info
        template, method = _build_template(form, inp, page_url)
        if method != "get":
            return ProbeResult(
                False,
                message="该站点的搜索是 POST 表单提交，当前框架只支持 GET 地址模板，需要手动适配。",
                site=site,
            )
        site.search_url = add_page_placeholder(template, page_param)
        test_url = site.search_url.replace("{keyword}", quote_plus(keyword)).replace("{page}", "1")
        sr = fetcher.fetch(test_url)
        if sr.ok:
            rules_html = sr.text
        else:
            notes.append(f"试搜请求失败（{sr.error}），改用首页内容猜规则")
            rules_html = res.text
    else:
        site.search_url = add_page_placeholder(page_url.split("?")[0] + "?q={keyword}", page_param)
        rules_html = res.text
        notes.append("页面里没找到搜索表单，搜索地址是按当前页面生成的，请手动改成站点实际的搜索地址")

    rule = guess_parse_rule(rules_html)
    preview: list[dict] = []
    if rule:
        site.parse = rule
        try:
            preview = parse_results(rules_html, rule, root)[:5]
        except ParseError:
            preview = []
        message = "已找到搜索表单并自动猜测了解析规则，请核对后保存。" if form_info else "已生成站点配置初稿，请核对。"
    else:
        site.parse = ParseRule(
            mode="css", item="", title="a", magnet='a[href^="magnet:"]@href', detail="a@href"
        )
        notes.append("没能自动猜出结果解析规则，请在编辑窗口里手动填写解析规则，再用「测试」验证")
        message = "已生成站点配置初稿，但解析规则需要手动填写。"
    if notes:
        message = message + " " + "；".join(notes) + "。"
    return ProbeResult(True, site=site, message=message, preview=preview)
