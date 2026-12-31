"""原站详情页「内部内容」抓取与解析：提取磁力包内部文件列表、大小、Hash 与说明参数。

适配：
- 磁力猫 / 磁力狗（详情 HTML 经 base64+URI 编码放在 window.atob 脚本里，含 ul.File_list）
- 无极磁链（dl 参数 + table.file-list 文件表，排除带链接的「相关资源」表）
- 其它用户自建站点：通用表格（文件路径/名称 + 大小列）与列表兜底解析
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from bs4 import BeautifulSoup

from .logger import get_logger
from .models import MagnetResult, SiteConfig, extract_magnet, infohash_of
from .parser import expand_obfuscated_html
from .ranking import format_size_text, parse_size

log = get_logger("detail_info")

_SIZE_RE = re.compile(
    r"(?<![\w.])(\d+(?:[.,]\d+)?)\s*(TiB|GiB|MiB|KiB|TB|GB|MB|KB|B)(?!\w)",
    re.I,
)
_HASH40_RE = re.compile(r"(?<![0-9a-fA-F])([0-9a-fA-F]{40})(?![0-9a-fA-F])")


@dataclass
class DetailFile:
    path: str
    size_text: str = ""
    size_bytes: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {"path": self.path, "size_text": self.size_text, "size_bytes": self.size_bytes}

    @classmethod
    def from_dict(cls, d: dict) -> "DetailFile":
        return cls(
            str(d.get("path") or ""),
            str(d.get("size_text") or ""),
            int(d.get("size_bytes") or 0),
        )


@dataclass
class DetailContent:
    ok: bool = True
    url: str = ""
    title: str = ""
    magnet: str = ""
    infohash: str = ""
    size_text: str = ""
    date_text: str = ""
    file_count: int = -1  # -1 表示未知
    files: list[DetailFile] = field(default_factory=list)
    meta: dict[str, str] = field(default_factory=dict)
    text_lines: list[str] = field(default_factory=list)
    note: str = ""
    error: str = ""
    from_site: bool = False  # True 表示从原站详情页成功抓到

    def to_cache(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "url": self.url,
            "title": self.title,
            "magnet": self.magnet,
            "infohash": self.infohash,
            "size_text": self.size_text,
            "date_text": self.date_text,
            "file_count": self.file_count,
            "files": [f.to_dict() for f in self.files[:5000]],
            "meta": dict(self.meta),
            "text_lines": list(self.text_lines[:150]),
            "note": self.note,
            "error": self.error,
            "from_site": self.from_site,
        }

    @classmethod
    def from_cache(cls, data: dict) -> "DetailContent":
        return cls(
            ok=bool(data.get("ok", True)),
            url=str(data.get("url") or ""),
            title=str(data.get("title") or ""),
            magnet=str(data.get("magnet") or ""),
            infohash=str(data.get("infohash") or ""),
            size_text=str(data.get("size_text") or ""),
            date_text=str(data.get("date_text") or ""),
            file_count=int(data.get("file_count", -1)),
            files=[DetailFile.from_dict(f) for f in (data.get("files") or []) if isinstance(f, dict)],
            meta={str(k): str(v) for k, v in (data.get("meta") or {}).items()},
            text_lines=[str(s) for s in (data.get("text_lines") or [])],
            note=str(data.get("note") or ""),
            error=str(data.get("error") or ""),
            from_site=bool(data.get("from_site", False)),
        )


def _clean(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip()


def _norm_size(text: str) -> tuple[str, int]:
    m = _SIZE_RE.search(text or "")
    if not m:
        return "", 0
    num = m.group(1).replace(",", "")
    unit = m.group(2).upper()
    pretty = f"{num} {unit}"
    # 统一用 parse_size 认标准单位
    b = parse_size(f"{num} {unit}") or 0
    return pretty, b


def _is_related_row(tr) -> bool:
    """「相关资源」行：里面是可点的详情链接，不是当前磁力包的内部文件。"""
    a = tr.find("a")
    if not a:
        return False
    href = str(a.get("href") or "")
    # 磁力链接、javascript 等不算跳转其它资源的链接；文件路径一般不带超链接
    return href.startswith(("/", "http://", "https://"))


def _parse_clm_style(soup: BeautifulSoup, out: DetailContent) -> bool:
    """磁力猫/磁力狗：ul.File_list 列表 + 磁链详情参数。"""
    found: list[DetailFile] = []
    seen: set[str] = set()
    for li in soup.select("ul.File_list li, ul[class*='File_list'] li"):
        btn = li.select_one(".File_btn")
        size_txt = _clean(btn.get_text(" ", strip=True)) if btn else ""
        if btn:
            for tag in li.select(".File_btn"):
                tag.extract()
        full = _clean(li.get_text(" ", strip=True))
        if not size_txt:
            size_txt, size_bytes = _norm_size(full)
            path = _clean(_SIZE_RE.sub("", full))
        else:
            _, size_bytes = _norm_size(size_txt)
            path = full
            # 去掉重复尾部的大小字符串
            if size_txt and path.endswith(size_txt):
                path = path[: -len(size_txt)].strip()
        if not path:
            continue
        key = f"{path}|{size_txt}"
        if key in seen:
            continue
        seen.add(key)
        found.append(DetailFile(path, size_txt, size_bytes))

    info_box = soup.select_one(".Information_info_wrapper")
    info_text = info_box.get_text(" ", strip=True) if info_box else soup.get_text(" ", strip=True)
    for label, key in (("文件数目", "file_count"), ("文件大小", "size_text"), ("收录时间", "date_text"), ("访问次数", "views")):
        m = re.search(label + r"[：:]\s*([^<\s]+(?:\s*[个文件]+)?|[^\n]+?)(?=\s*(?:文件|收录|访问|磁链|$))", info_text)
        if not m:
            # 简化匹配到下一个已知标签
            m = re.search(
                label + r"[：:]\s*(.+?)(?=\s*(?:文件大小|收录时间|访问次数|文件数目)[：:]|\s*$)",
                info_text,
            )
        if m:
            val = _clean(m.group(1))
            if key == "file_count":
                nm = re.search(r"\d+", val)
                if nm:
                    out.file_count = int(nm.group(0))
            elif key in ("size_text", "date_text"):
                setattr(out, key, val)
            else:
                out.meta[label] = val

    if found:
        out.files = found
        out.file_count = len(found) if out.file_count < 0 else max(out.file_count, len(found))
        return True
    return False


def _parse_table_style(soup: BeautifulSoup, out: DetailContent) -> bool:
    """无极磁链 table.file-list，以及其它站点通用的「路径 + 大小」表格。"""
    best: list[DetailFile] = []
    best_score = -1
    for table in soup.find_all("table"):
        cls = " ".join(table.get("class") or []).lower()
        head_text = _clean(table.find("thead").get_text(" ", strip=True)) if table.find("thead") else ""
        head_is_file = ("文件" in head_text or "file" in head_text.lower() or "file-list" in cls)
        rows_out: list[DetailFile] = []
        for tr in table.find_all("tr"):
            tds = tr.find_all("td")
            if len(tds) < 2 or _is_related_row(tr):
                continue
            path = _clean(tds[0].get_text(" ", strip=True))
            size_cell = tr.find("td", class_="td-size") or tds[-1]
            size_txt, size_bytes = _norm_size(size_cell.get_text(" ", strip=True))
            if not path or not size_txt or path == size_txt:
                continue
            rows_out.append(DetailFile(path, size_txt, size_bytes))
        if not rows_out:
            continue
        score = len(rows_out) * 10 + (100 if head_is_file else 0)
        # 避免把页脚、广告统计表当文件表
        if not head_is_file and best:
            score -= 50
        if score > best_score:
            best_score = score
            best = rows_out

    if best:
        # 去重但保持原顺序
        seen: set[str] = set()
        deduped: list[DetailFile] = []
        for f in best[:10000]:
            k = f"{f.path}|{f.size_text}"
            if k not in seen:
                seen.add(k)
                deduped.append(f)
        out.files = deduped
        if out.file_count < 0:
            out.file_count = len(out.files)
        return True
    return False


def parse_detail_html(html: str, page_url: str = "") -> DetailContent:
    """从详情页 HTML（含 atob 混淆注入）解析内部文件列表与详情参数。"""
    out = DetailContent(ok=True, url=page_url)
    if not html:
        out.ok = False
        out.error = "详情页返回内容为空"
        return out

    expanded = expand_obfuscated_html(html)
    out.magnet = extract_magnet(expanded)
    if out.magnet:
        out.infohash = infohash_of(out.magnet)

    # 先从字符串层面去掉 script/style，避免 expand_obfuscated_html 追加在 </html> 后的解码片段
    # 被 lxml/html5 解析器归进 script 节点而跟着一起删掉；html.parser 对残缺标签更宽容
    cleaned_html = re.sub(
        r"<(?:script|style|noscript)\b[^>]*>.*?</(?:script|style|noscript)\s*>",
        " ",
        expanded,
        flags=re.S | re.I,
    )
    soup = BeautifulSoup(cleaned_html, "html.parser")

    # 标题
    h1 = soup.select_one("h1[class*='title'], h1[class*='Title']") or soup.find("h1")
    if h1:
        out.title = _clean(h1.get_text(" ", strip=True))
    elif soup.title and soup.title.string:
        t = _clean(soup.title.string)
        out.title = re.split(r"\s*[-–|]\s*(?:磁力下载|详情)", t)[0].strip() or t

    # 无极 dl 参数（种子特征码 / 大小 / 发布日期等）
    for dt in soup.find_all("dt"):
        label = _clean(dt.get_text(" ", strip=True)).rstrip(" :：")
        dd = dt.find_next_sibling("dd")
        if not label or dd is None:
            continue
        val = _clean(dd.get_text(" ", strip=True))
        if not val or len(val) > 300:
            continue
        if label in ("大小", "文件大小") and not out.size_text:
            out.size_text = val
        elif label in ("发布日期", "创建时间", "收录时间") and not out.date_text:
            out.date_text = val
        else:
            out.meta.setdefault(label, val)
        if "特征码" in label or "hash" in label.lower() or "特征" in label:
            hm = _HASH40_RE.search(val)
            if hm and not out.infohash:
                out.infohash = hm.group(1).lower()

    # 先尝试磁力猫列表结构，再尝试表格结构
    has_files = _parse_clm_style(soup, out)
    if not has_files:
        has_files = _parse_table_style(soup, out)

    # 全文里兜底补大小 / Hash
    plain = soup.get_text(" ", strip=True)
    if not out.infohash:
        hm = _HASH40_RE.search(plain)
        if hm:
            out.infohash = hm.group(1).lower()
    if out.file_count < 0:
        m = re.search(r"文件\s*[（(]\s*(\d+)\s*[)）]|文件数目[：:]\s*(\d+)", plain)
        if m:
            out.file_count = int(m.group(1) or m.group(2))

    # 保留干净的详情文字行（供「详情参数与说明」页查看简介/参数）
    lines: list[str] = []
    prev = ""
    for raw in soup.get_text("\n", strip=True).splitlines():
        s = _clean(raw)
        if not s or s == prev or len(s) < 2:
            continue
        prev = s
        lines.append(s)
        if len(lines) >= 200:
            break
    if not has_files:
        # 没找到文件清单时，把页面可见文字（去掉明显导航词）作为内容展示
        nav_words = {"搜索", "首页", "登录", "注册", "返回", "排行榜", "最新", "导航", "关闭"}
        filtered = [s for s in lines if s not in nav_words and not s.startswith("©")]
        out.text_lines = filtered[:150]
        if filtered:
            out.note = "该详情页未解析到结构化的文件大小列表，下面展示页面提取到的文字内容（也可能含少量页面导航文字）。"
        else:
            out.note = "详情页能打开，但没有提取到可展示的文件列表或正文（内容可能由网页脚本二次加载）。"
    else:
        # 有文件清单时只保留少量说明性文字（如简介、规格标签，排除每个文件行）
        out.text_lines = []
        for s in lines:
            if _SIZE_RE.search(s) or len(s) > 180:
                continue
            if any(k in s for k in ("简介", "导演", "主演", "类型", "年份", "豆瓣", "豆瓣", "规格", "编码", "字幕", "备注")):
                out.text_lines.append(s)
            if len(out.text_lines) >= 30:
                break

    out.from_site = bool(has_files or out.text_lines)
    if not out.magnet:
        # 有些页面 magnet 放在 data 属性里
        m = re.search(r"data-[\w-]*magnet[\w-]*=[\"'](magnet:\?[^\"']+)", html, re.I)
        if m:
            out.magnet = m.group(1)
            out.infohash = infohash_of(out.magnet)
    return out


def fetch_detail_content(
    result: MagnetResult,
    site: SiteConfig | None = None,
    fetcher=None,
    force_refresh: bool = False,
) -> DetailContent:
    """抓取并解析一条结果的原站详情内容。失败时不抛异常，返回带本地信息和 error 的对象。"""
    cached = result.extra.get("_detail_cache")
    if cached and not force_refresh and isinstance(cached, dict):
        return DetailContent.from_cache(cached)

    url = (result.detail_url or "").strip()
    if not url or url.lower().startswith("magnet:"):
        cnt = result.extra.get("file_count")
        try:
            cnt = int(cnt) if cnt is not None else -1
        except (TypeError, ValueError):
            cnt = -1
        note = (
            "该来源站（如接口型搜索站）只返回了磁链/Hash，没有提供展示内部文件清单的详情页。"
            "可以点「截图/元数据预览」查询第三方解析结果，或点「下载」把磁链交给下载器读取文件列表。"
            if cnt < 0 else
            f"该来源站只提供了文件总数（{cnt} 个）和磁链，没有提供可抓取的文件清单详情页；"
            "可点「截图/元数据预览」或交给下载器查看具体文件名。"
        )
        out = DetailContent(
            ok=True,
            url="",
            title=result.title,
            magnet=result.magnet,
            infohash=result.infohash or infohash_of(result.magnet),
            size_text=result.size,
            date_text=result.date,
            file_count=cnt,
            note=note,
            from_site=False,
        )
        result.extra["_detail_cache"] = out.to_cache()
        return out

    headers = dict(site.headers) if site and site.headers else {}
    verify = site.verify_ssl if site else None
    timeout = (site.timeout or 15) if site else 15
    encoding = site.encoding if site else ""
    res = fetcher.fetch(url, headers=headers, timeout=timeout, encoding=encoding, verify=verify, retries=1)

    out = DetailContent(ok=res.ok, url=res.final_url or url, from_site=res.ok)
    if res.ok:
        try:
            parsed = parse_detail_html(res.text, page_url=url)
            out = parsed
            out.ok = True
            out.url = url
        except Exception as e:  # noqa: BLE001
            log.exception("解析详情页异常：%s", url)
            out.ok = False
            out.error = f"解析详情页出错：{e}"

    if not out.ok:
        out.error = out.error or res.error or "详情页请求失败"
        out.note = "原站详情页暂时打不开（可能被反爬拦截或网络超时），下面先显示本地已有的链接信息，可点「刷新内容」重试。"

    # 用结果里已有的信息补齐详情页缺失的字段
    out.title = out.title or result.title
    out.magnet = out.magnet or result.magnet
    out.infohash = out.infohash or result.infohash or infohash_of(out.magnet)
    if out.magnet and not result.magnet:
        result.magnet = out.magnet
    if out.infohash and not result.infohash:
        result.infohash = out.infohash
    out.size_text = out.size_text or result.size
    out.date_text = out.date_text or result.date
    result.extra["_detail_cache"] = out.to_cache()
    log.info(
        "详情内容加载完成：%s，文件 %d 个，成功=%s",
        url, len(out.files), out.ok and out.from_site,
    )
    return out
