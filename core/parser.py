"""结果页解析：CSS 选择器规则、正则规则、JSON 接口规则、选择器自动猜测。"""
from __future__ import annotations

import base64
import html as html_lib
import json
import re
from typing import Any
from urllib.parse import quote_plus, unquote, urljoin

from bs4 import BeautifulSoup, Tag

from .models import ParseRule, extract_magnet, infohash_of

_FLAG_MAP = {"s": re.S, "i": re.I, "m": re.M}
_KW_PLACEHOLDERS = ("{keyword}", "{keyword_b64}")
_ATOB_RE = re.compile(r"""atob\(\s*["']([A-Za-z0-9+/=\s]{24,})["']\s*\)""", re.I)


class ParseError(Exception):
    """解析规则写错时抛出，消息直接展示给用户。"""


def make_soup(html: str) -> BeautifulSoup:
    try:
        return BeautifulSoup(html, "lxml")
    except Exception:
        return BeautifulSoup(html, "html.parser")


def has_keyword_placeholder(template: str) -> bool:
    """地址或请求体里有没有可用的关键词占位符。"""
    t = template or ""
    return any(p in t for p in _KW_PLACEHOLDERS)


def _keyword_b64(keyword: str) -> str:
    """URL 安全的 base64（去掉 = 号填充），有些站点用它给关键词编码。"""
    return base64.urlsafe_b64encode(keyword.encode("utf-8")).decode("ascii").rstrip("=")


def render_template(template: str, keyword: str, page: int = 1, *, json_escape: bool = False) -> str:
    """替换 {keyword} / {keyword_b64} / {page}。

    地址里关键词按 URL 规则转义；JSON 请求体里只做 JSON 字符串转义（保留中文原文）。
    """
    kw = (keyword or "").strip()
    kw_text = json.dumps(kw, ensure_ascii=False)[1:-1] if json_escape else quote_plus(kw)
    out = (template or "").replace("{keyword}", kw_text)
    out = out.replace("{keyword_b64}", _keyword_b64(kw))
    return out.replace("{page}", str(max(1, page)))


def build_search_url(template: str, keyword: str, page: int = 1) -> str:
    """把搜索地址模板里的 {keyword}、{keyword_b64}、{page} 换成实际值。"""
    template = (template or "").strip()
    if not template:
        raise ValueError("该站点没有填写搜索地址")
    if not has_keyword_placeholder(template):
        raise ValueError("搜索地址里缺少 {keyword} 占位符")
    return render_template(template, keyword, page)


def expand_obfuscated_html(html: str) -> str:
    """有些站点把结果内容藏在 `window.atob("base64")` 里由脚本注入，这里解码后拼回原文。"""
    if not html or "atob(" not in html:
        return html
    decoded: list[str] = []
    for m in _ATOB_RE.finditer(html):
        raw = re.sub(r"\s+", "", m.group(1))
        try:
            text = base64.b64decode(raw + "=" * (-len(raw) % 4)).decode("utf-8", errors="ignore")
        except Exception:
            continue
        try:
            text = unquote(text)
        except Exception:
            pass
        if "<" in text and ">" in text:
            decoded.append(text)
    return html + "\n" + "\n".join(decoded) if decoded else html


def _clean(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip()


_INLINE_TAG_RE = re.compile(r"</?(?:em|b|strong|i|span|font|mark|u|small|sub|sup)\b[^>]*>", re.I)


def _strip_tags(text: str) -> str:
    # 关键词高亮用的行内标签直接去掉，免得把标题拆出空格
    text = _INLINE_TAG_RE.sub("", text or "")
    return html_lib.unescape(re.sub(r"<[^>]+>", " ", text))


def _split_field_rule(rule: str) -> tuple[str, str]:
    """把 `选择器@属性` 拆成 (选择器, 属性)。没有 @ 时属性为空（取文本）。"""
    rule = (rule or "").strip()
    if "@" in rule:
        sel, _, attr = rule.rpartition("@")
        return sel.strip(), attr.strip()
    return rule, ""


def _get_value(node, rule: str) -> str:
    sel, attr = _split_field_rule(rule)
    if not rule:
        return ""
    if sel:
        try:
            el = node.select_one(sel)
        except Exception:
            return ""  # 选择器写法有误时当没取到，交给后续兜底
    else:
        el = node
    if el is None:
        return ""
    if not attr or attr == "text":
        return _clean(el.get_text(" ", strip=True))
    if attr == "html":
        return str(el)
    val = el.get(attr)
    if val is None:
        return ""
    if isinstance(val, list):
        val = " ".join(str(v) for v in val)
    return str(val).strip()


def _normalize_row(row: dict, base_url: str) -> dict | None:
    """整理一条结果：补全相对链接、清洗标题、过滤空行。"""
    title = _clean(row.get("title") or "")
    magnet = (row.get("magnet") or "").strip()
    size = _clean(row.get("size") or "")
    date = _clean(row.get("date") or "")
    detail = (row.get("detail") or "").strip()
    if detail and not detail.lower().startswith("magnet:"):
        detail = urljoin(base_url, detail) if base_url else detail
    else:
        detail = ""
    if magnet and not magnet.lower().startswith("magnet:"):
        magnet = extract_magnet(magnet)
    if not title and not magnet and not detail:
        return None
    if not title and magnet:
        title = "未命名资源 " + infohash_of(magnet)[:8]
    return {"title": title, "magnet": magnet, "size": size, "date": date, "detail": detail}


def parse_css(html: str, rule: ParseRule, base_url: str = "") -> list[dict]:
    soup = make_soup(html)
    item_sel = (rule.item or "").strip()
    try:
        nodes = soup.select(item_sel) if item_sel else [soup]
    except Exception as e:
        raise ParseError(f"条目选择器写法有误：{e}")
    rows: list[dict] = []
    for node in nodes:
        title = _get_value(node, rule.title)
        magnet_raw = _get_value(node, rule.magnet)
        magnet = extract_magnet(magnet_raw)
        detail = _get_value(node, rule.detail)
        if not magnet and magnet_raw and re.match(r"^https?://", magnet_raw, re.I):
            # 磁力字段填的其实是个详情页链接，顺手当详情用
            detail = detail or magnet_raw
        if not magnet and item_sel:
            magnet = extract_magnet(str(node))  # 条目里直接藏着 magnet 链接
        row = _normalize_row(
            {"title": title, "magnet": magnet, "size": _get_value(node, rule.size),
             "date": _get_value(node, rule.date), "detail": detail},
            base_url,
        )
        if row:
            rows.append(row)
    return rows


def parse_regex(html: str, rule: ParseRule, base_url: str = "") -> list[dict]:
    pattern = rule.regex_item or ""
    if not pattern.strip():
        raise ParseError("正则模式下必须填写整条匹配正则")
    flags = 0
    for ch in (rule.regex_flags or "s").lower():
        if ch in _FLAG_MAP:
            flags |= _FLAG_MAP[ch]
    try:
        pat = re.compile(pattern, flags)
    except re.error as e:
        raise ParseError(f"正则写法有误：{e}")
    rows: list[dict] = []
    for m in pat.finditer(html):
        gd = m.groupdict()
        block = m.group(0)
        title = _clean(_strip_tags(gd.get("title") or ""))
        magnet = extract_magnet(gd.get("magnet") or "") or extract_magnet(block)
        detail = _strip_tags(gd.get("detail") or "").strip()
        if not magnet and detail and re.match(r"^https?://", detail, re.I):
            pass  # 详情页留给 follow_detail 二次抓取
        row = _normalize_row(
            {"title": title, "magnet": magnet, "size": _strip_tags(gd.get("size") or ""),
             "date": _strip_tags(gd.get("date") or ""), "detail": detail},
            base_url,
        )
        if row:
            rows.append(row)
    return rows


def _json_get(obj, path: str):
    """按点号路径取值，例如 data.list 或 data.0.name。"""
    cur = obj
    for part in [p for p in (path or "").split(".") if p != ""]:
        if isinstance(cur, dict):
            cur = cur.get(part)
        elif isinstance(cur, list):
            try:
                cur = cur[int(part)]
            except (ValueError, IndexError):
                return None
        else:
            return None
    return cur


def _json_field(item, template: str) -> str:
    """取字段值：模板里的 {字段路径} 会被替换成对应值，纯字段名则直接取值。"""
    template = (template or "").strip()
    if not template:
        return ""

    def value_of(path: str) -> str:
        v = _json_get(item, path)
        if v is None:
            return ""
        if isinstance(v, bool):
            return "true" if v else "false"
        if isinstance(v, (dict, list)):
            return json.dumps(v, ensure_ascii=False)
        return str(v)

    if "{" in template and "}" in template:
        return re.sub(r"\{([\w.]+)\}", lambda m: value_of(m.group(1)), template)
    return value_of(template)


def parse_json(text: str, rule: ParseRule, base_url: str = "") -> list[dict]:
    """解析 JSON 接口返回：item 是列表路径，其余字段是字段名或模板。"""
    try:
        data = json.loads(text)
    except (ValueError, TypeError) as e:
        head = _clean(text)[:80]
        raise ParseError(f"接口返回的不是合法 JSON（{e}）：{head}") from e
    items = _json_get(data, rule.item) if (rule.item or "").strip() else data
    if items is None:
        raise ParseError(f"JSON 里找不到列表路径「{rule.item}」")
    if isinstance(items, dict):
        items = [items]
    if not isinstance(items, list):
        raise ParseError(f"JSON 路径「{rule.item}」对应的是 {type(items).__name__}，不是列表")
    rows: list[dict] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        magnet_raw = _json_field(item, rule.magnet).strip()
        # 模板里取不到 hash 时会拼出 "...btih:" 这种残链，丢弃
        if magnet_raw.endswith(":") or magnet_raw.endswith("btih:"):
            magnet_raw = ""
        row = _normalize_row(
            {
                "title": _json_field(item, rule.title),
                "magnet": magnet_raw,
                "size": _json_field(item, rule.size),
                "date": _json_field(item, rule.date),
                "detail": _json_field(item, rule.detail),
            },
            base_url,
        )
        if row:
            if isinstance(item, dict) and isinstance(item.get("files"), (int, float)) and item.get("files") > 0:
                row["file_count"] = int(item["files"])
            rows.append(row)
    return rows


def parse_results(html: str, rule: ParseRule, base_url: str = "") -> list[dict]:
    """按规则解析搜索结果页，返回 dict 列表（title/magnet/size/date/detail）。"""
    if not html:
        return []
    mode = (rule.mode or "css").lower()
    if mode == "json":
        return parse_json(html, rule, base_url)
    html = expand_obfuscated_html(html)
    if mode == "regex":
        return parse_regex(html, rule, base_url)
    return parse_css(html, rule, base_url)


# --------------------------------------------------------------------------
# 自动猜测解析规则（给「从网址探测导入」用，猜完仍可在界面里改）
# --------------------------------------------------------------------------
def _node_sig(node) -> tuple[str, tuple[str, ...]]:
    classes = tuple(
        sorted(c for c in (node.get("class") or []) if re.match(r"^[A-Za-z_][\w-]*$", c))
    )
    return node.name, classes


def _sig_selector(sig: tuple[str, tuple[str, ...]]) -> str:
    tag, classes = sig
    return tag + "".join("." + c for c in classes)


def _candidate_selectors(node) -> list[str]:
    tag, classes = _node_sig(node)
    out: list[str] = []
    if classes:
        out.append(tag + "".join("." + c for c in classes))
    parent = node.parent
    if parent is not None and isinstance(parent, Tag) and parent.name not in ("body", "html", "[document]"):
        ptag, pcls = _node_sig(parent)
        if pcls:
            out.append(f"{ptag}{''.join('.' + c for c in pcls)} > {tag}")
    out.append(tag)
    return out


def guess_parse_rule(html: str) -> ParseRule | None:
    """从一页结果 HTML 里猜一个可用的 CSS 解析规则，猜不出返回 None。"""
    html = expand_obfuscated_html(html)
    soup = make_soup(html)
    links = soup.select('a[href^="magnet:"]')
    if not links:
        return None

    candidates: dict[tuple, list] = {}
    seen: set[int] = set()
    for a in links:
        node = a.parent
        depth = 0
        while node is not None and isinstance(node, Tag) and depth < 6:
            if node.name in ("body", "html", "[document]"):
                break
            key = id(node)
            if key not in seen:
                seen.add(key)
                candidates.setdefault(_node_sig(node), []).append(node)
            node = node.parent
            depth += 1

    best_sel, best_score = "", 0
    for sig, nodes in candidates.items():
        if len(nodes) < 2:
            continue
        sel = ""
        for cand in _candidate_selectors(nodes[0]):
            try:
                matched = soup.select(cand)
            except Exception:
                continue
            if len(matched) == len(nodes):
                sel = cand
                break
        if not sel:
            continue
        counts = [len(n.select('a[href^="magnet:"]')) for n in nodes]
        avg = sum(counts) / len(counts)
        if avg > 6:
            continue  # 这是外层列表容器，不是单条结果
        with_title = sum(1 for n in nodes if n.select_one('a:not([href^="magnet:"])'))
        score = len(nodes) + with_title * 3 + (10 if 1 <= avg <= 3 else 0)
        if score > best_score:
            best_score, best_sel = score, sel

    if not best_sel:
        return None
    return ParseRule(
        mode="css",
        item=best_sel,
        title='a:not([href^="magnet:"])',
        magnet='a[href^="magnet:"]@href',
        detail='a:not([href^="magnet:"])@href',
    )


# --------------------------------------------------------------------------
# 原站总页数识别（多页抓取用）
# --------------------------------------------------------------------------
_PAGE_KEYS = (
    "total_page", "totalpages", "total_pages", "page_count", "pagecount",
    "last_page", "lastpage", "max_page", "maxpage", "pages", "page_total",
)
_PAGE_PARAM_RE = re.compile(r"(?:[?&;]|(?:^|/))(?:p|page|pageindex|page_index|pn)\s*=\s*(\d+)", re.I)


def detect_total_pages(text: str) -> int:
    """从结果页里读出原站显示的总页数，认不出返回 0。

    HTML 看分页控件（尾页链接、共 N 页）；JSON 看明确表示页数的字段。
    不拿资源总数（如 data.count）推算页数，避免把 10000 条当成 1000 页。
    """
    if not text:
        return 0
    stripped = text.lstrip()
    if stripped.startswith("{") or stripped.startswith("["):
        try:
            data = json.loads(text)
        except ValueError:
            data = None
        if data is not None:
            def scan(obj: Any, depth: int = 0) -> int:
                if depth > 3 or not isinstance(obj, dict):
                    return 0
                for key, val in obj.items():
                    if isinstance(val, (dict, list)):
                        found = scan(val, depth + 1) if isinstance(val, dict) else 0
                        if found:
                            return found
                    elif key.lower().replace("-", "_") in _PAGE_KEYS:
                        try:
                            n = int(val)
                            if 1 <= n <= 10000:
                                return n
                        except (ValueError, TypeError):
                            pass
                return 0
            found = scan(data)
            if found:
                return found

    soup = make_soup(text)
    # 只看分页容器，避免页面其它地方的 p=1 / page=2 之类误判
    containers = [
        node for node in soup.find_all(True)
        if any("pag" in c.lower() for c in (node.get("class") or []))
        or "pagination" in str(node.get("id") or "").lower()
    ]
    for container in containers[:6]:
        links = container.find_all("a", href=True)
        if not links:
            continue
        tail = 0
        for a in links:
            label = _clean(a.get_text())
            if any(w in label for w in ("尾页", "末页", "最后一页", "末")):
                nums = _PAGE_PARAM_RE.findall(a["href"])
                if nums:
                    tail = max(tail, max(int(x) for x in nums))
        if tail:
            return tail
        nums: list[int] = []
        for a in links:
            nums.extend(int(x) for x in _PAGE_PARAM_RE.findall(a["href"]))
            label = _clean(a.get_text())
            if label.isdigit():
                nums.append(int(label))
        if nums:
            return max(nums)
    m = re.search(r"共\s*(\d+)\s*页", text)
    if m:
        n = int(m.group(1))
        if 1 <= n <= 10000:
            return n
    return 0


_PAGE_PARAM_NAMES = ("page", "p", "pn", "pageindex", "page_index", "page_no", "pageno")
_PAGE_PARAM_RE2 = re.compile(
    r"(?:[?&;])(" + "|".join(_PAGE_PARAM_NAMES) + r")=\d+", re.I
)


def guess_page_param(html: str) -> str:
    """从页面的分页链接里猜翻页参数名（page / p / pageindex 等），猜不出默认 page。"""
    if not html:
        return "page"
    soup = make_soup(html)
    containers = [
        node for node in soup.find_all(True)
        if any("pag" in c.lower() for c in (node.get("class") or []))
        or "pagination" in str(node.get("id") or "").lower()
    ]
    hrefs: list[str] = []
    for container in containers[:6]:
        hrefs.extend(a.get("href", "") for a in container.find_all("a", href=True))
    if not hrefs:
        hrefs = re.findall(r'href=["\']([^"\']+)["\']', html, re.I)[:200]
    found = [m.lower() for h in hrefs for m in _PAGE_PARAM_RE2.findall(h)]
    if not found:
        return "page"
    from collections import Counter
    counts = Counter(found)
    for name in _PAGE_PARAM_NAMES:
        if name in counts:
            return name
    return counts.most_common(1)[0][0]


def add_page_placeholder(url: str, param: str = "page") -> str:
    """给搜索地址模板补上 {page} 占位符，供自动导入的站点支持翻页。"""
    if not url or "{page}" in url:
        return url
    param = param or "page"
    m = re.search(r"([?&;])" + re.escape(param) + r"=[^&;#]*", url, re.I)
    if m:
        return url[:m.start()] + m.group(1) + param + "={page}" + url[m.end():]
    sep = "&" if "?" in url else "?"
    return f"{url}{sep}{param}={{page}}"
