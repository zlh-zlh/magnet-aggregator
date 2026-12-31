"""导航站持续爬引：从磁力导航页/索引 JSON 里发现搜索站链接，自动探测并更新站点库。

设计目标：
1. 导航站不当作搜索站使用，而是当作「站点种子来源」定期爬取。
2. 对每个外链做实际试搜，只有真能返回磁力结果的才生成可用 SiteConfig。
3. 全过程写日志、留存发现记录，方便排查与回退。
"""
from __future__ import annotations

import base64
import json
import re
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote_plus, urljoin, urlparse

from .fetcher import Fetcher
from .logger import get_logger
from .models import ParseRule, SiteConfig, extract_magnet
from .parser import (
    ParseError,
    add_page_placeholder,
    expand_obfuscated_html,
    guess_page_param,
    guess_parse_rule,
    make_soup,
    parse_results,
)
from .storage import Storage

log = get_logger("crawler")

# 明显不属于磁力搜索站的关键字（导航站里常混有影视、网盘、工具站）
_BLACKLIST = (
    "google.", "baidu.", "bing.com", "microsoft.", "apple.com", "github.com",
    "cloudflare.", "gov.cn", "w3.org", "schema.org", "mozilla.org",
    "bilibili.", "douban.", "taobao.", "jd.com", "weibo.", "qq.com", "weixin.",
    "youtube.", "twitter.", "facebook.", "instagram.", "tiktok.", "amazon.",
    "netflix.", "iqiyi.", "youku.", "vip.", "pan.baidu", "aliyundrive",
    "quark.cn", "115.com", "lanzou", "ctfile", "xunlei.", "thunder.",
    "qbittorrent", "utorrent", "chrome", "edge", "firefox", "7zip", "winrar",
    "icons/", ".ico", ".png", ".jpg", ".jpeg", ".gif", ".css", ".js",
    "安全中心", "广告合作", "备案", "论坛", "贴吧", "知乎", "短视频",
    # 导航页里常混的影视、音乐、工具、博客、AI 等非磁力搜索站
    "iq.com", "wetv.vip", "cctv.com", "kuwo.cn", "taihe.com", "music.163.com",
    "docuchina", "liumingye", "itingwa", "notion.so", "5118.com", "3dmgame.com",
    "jb51.net", "jiumodiary", "xiaokesoso", "r2coding", "isharepc", "aseoe.com",
    "92waiyu", "th-sjy", "09pc.com", "waodown", "rjsos.com", "unblockit", "proxybay",
    "985.so", "xibianyun", "zhangxinxu", "ysepan.com", "yinfans.me", "kamigami",
    "assrt.net", "jijidown", "motrix.app", "xdown.org", "freedownloadmanager",
    "kinhdown", "imdb.com", "rottentomatoes", "mtime.com", "open.163.com",
    "yixi.tv", "yiketalks", "xuetangx", "open.nlc.cn", "mooc.chaoxing",
    "wallhaven", "unsplash", "pexels", "huaban", "zcool", "dribbble", "uiiiuiii",
)

# 链接文字一看就不是搜索站的（发布页、导航、工具、博客等），提取候选时直接跳过
_JUNK_NAME_WORDS = (
    "发布页", "网址发布", "地址发布", "官方网址", "最新地址", "防走失", "导航",
    "在线工具", "转换工具", "文档搜索", "ai写作", "个人主页", "博客", "字幕",
    "播放器", "下载器", "客户端", "网盘", "影视", "音乐", "图库", "壁纸",
)

# 反爬/人机验证页的典型特征（只用明确的标记，避免误伤正常页面）
_CF_SIGNS = (
    "just a moment", "cf-chl", "checking your browser", "attention required",
    "cf-error-details", "checking if the site connection is secure",
)
_CAPTCHA_SIGNS = (
    "verify you are human", "captcha", "人机验证", "滑动验证", "请完成安全验证",
    "访问验证", "安全验证", "访问过于频繁",
)

# 磁力搜索站特征词，用来给候选链接排序（优先探测真搜索站）
_HINT_WORDS = (
    "cili", "magnet", "bt", "sou", "so", "torrent", "dht", "seed",
    "磁力", "种子", "搜索", "资源", "灯塔", "btso", "cilisou",
)

# 试搜模板：排在前面的命中率更高（word= 是磁力猫/磁力狗这类国内站常见写法）
_PATH_TEMPLATES = (
    "/search?word={keyword}",
    "/search?q={keyword}",
    "/search?keyword={keyword}",
    "/s?word={keyword}",
    "/s?q={keyword}",
    "/so?word={keyword}",
    "/so?q={keyword}",
    "/?q={keyword}",
    "/search.php?q={keyword}",
    "/index.php?q={keyword}",
    "/search?wd={keyword}",
)

_JSON_PATHS = ("/api/ssbc", "/api/v1/search", "/api/search")

_TEST_KEYWORD = "电影"

# 旧版默认导航源里确认无用的（磁力盒子 / 磁力河指向的 cilihezi.top 是同一个空壳导航页，只有 9 个无关外链）
_RETIRED_NAV_HOSTS = ("cilihezi.top",)


@dataclass
class NavSource:
    """一个导航站/索引地址。

    include / exclude 是针对这个导航源的「取链接规则」（对 url + 链接文字 + 所在分类做正则匹配）：
    - include 非空时是严格模式：只保留匹配上的链接，不再套用内置的站名启发式（适合导航页里混着大量无关链接、或链接文字看不出是磁力站的源）；
    - exclude 非空时：匹配上的链接直接丢掉；
    - 都留空时按内置规则走（跳过发布页/工具/影视/音乐等明显不是搜索站的链接，再按磁力/BT 特征排序）。
    """

    name: str
    url: str
    enabled: bool = True
    interval_hours: int = 12
    max_sites: int = 30
    include: str = ""
    exclude: str = ""
    note: str = ""

    @classmethod
    def from_dict(cls, data: Any) -> "NavSource":
        if not isinstance(data, dict):
            raise ValueError("导航源格式不对")
        url = str(data.get("url") or "").strip()
        if not re.match(r"^https?://", url, re.I):
            raise ValueError("导航源地址必须以 http:// 或 https:// 开头")
        include = str(data.get("include") or "").strip()
        exclude = str(data.get("exclude") or "").strip()
        for label, pattern in (("保留规则", include), ("剔除规则", exclude)):
            if pattern:
                try:
                    re.compile(pattern)
                except re.error as e:
                    raise ValueError(f"{label}不是有效的正则表达式：{e}") from e
        return cls(
            name=str(data.get("name") or urlparse(url).hostname or "导航站").strip(),
            url=url,
            enabled=bool(data.get("enabled", True)),
            interval_hours=max(1, min(168, _to_int(data.get("interval_hours"), 12))),
            max_sites=max(1, min(200, _to_int(data.get("max_sites"), 30))),
            include=include,
            exclude=exclude,
            note=str(data.get("note") or ""),
        )

    def to_dict(self) -> dict:
        return asdict(self)


NAV_CONFIG_VERSION = 2


@dataclass
class NavConfig:
    """爬引总开关、导航源列表与全局剔除名单。"""

    auto_update: bool = True
    auto_add: bool = True
    check_interval_minutes: int = 60
    sources: list[NavSource] = field(default_factory=list)
    # 全局剔除的域名（实测已失效/被抢注/纯 JS 空壳/反爬拦截，探测也拿不到结果），所有导航源都跳过，也不参与探测
    block_hosts: list[str] = field(default_factory=list)
    last_crawl: str = ""
    last_summary: str = ""

    @classmethod
    def from_dict(cls, data: Any) -> "NavConfig":
        if not isinstance(data, dict):
            return cls()
        sources: list[NavSource] = []
        for item in data.get("sources") or []:
            try:
                sources.append(NavSource.from_dict(item))
            except Exception as e:
                log.warning("跳过无效导航源：%s", e)
        block_hosts: list[str] = []
        for h in data.get("block_hosts") or []:
            host = str(h or "").strip().lower().lstrip(".")
            if host and host not in block_hosts:
                block_hosts.append(host)
        return cls(
            auto_update=bool(data.get("auto_update", True)),
            auto_add=bool(data.get("auto_add", True)),
            check_interval_minutes=max(15, min(1440, _to_int(data.get("check_interval_minutes"), 60))),
            sources=sources,
            block_hosts=block_hosts,
            last_crawl=str(data.get("last_crawl") or ""),
            last_summary=str(data.get("last_summary") or ""),
        )

    def to_dict(self) -> dict:
        return {
            "version": NAV_CONFIG_VERSION,
            **asdict(self),
            "sources": [s.to_dict() for s in self.sources],
        }


@dataclass
class DiscoveredSite:
    """一次探测的结果记录。"""

    url: str
    name: str = ""
    source: str = ""
    status: str = ""  # added / ready / duplicate / failed
    reason: str = ""
    checked_at: str = ""
    site: SiteConfig | None = None

    def to_dict(self) -> dict:
        return {
            "url": self.url,
            "name": self.name,
            "source": self.source,
            "status": self.status,
            "reason": self.reason,
            "checked_at": self.checked_at,
        }


def _to_int(value: Any, default: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M")


def _domain(url: str) -> str:
    try:
        return (urlparse(url).hostname or "").lower()
    except Exception:
        return ""


def _host_key(url: str) -> str:
    """用于去重的主机键，去掉 www. 与端口。"""
    host = _domain(url)
    if host.startswith("www."):
        host = host[4:]
    return host


def _clean_url(url: str, page_url: str) -> str:
    url = (url or "").strip()
    if not url or url.startswith(("#", "javascript:", "mailto:", "data:", "tel:")):
        return ""
    if not re.match(r"^https?://", url, re.I):
        if url.startswith("//"):
            url = "https:" + url
        elif url.startswith("/"):
            url = urljoin(page_url, url)
        else:
            return ""
    parts = urlparse(url)
    if not parts.hostname or ("." not in parts.hostname and parts.hostname != "localhost"):
        return ""
    # 带 {keyword} 的现成搜索模板要保留查询串；其它链接去掉跟踪参数与锚点
    if "{keyword}" in url or "{keyword_b64}" in url:
        return f"{parts.scheme}://{parts.netloc}{parts.path}?{parts.query}".rstrip("/")
    return f"{parts.scheme}://{parts.netloc}{parts.path}".rstrip("/")


def _is_blacklisted(url: str) -> bool:
    low = url.lower()
    return any(word in low for word in _BLACKLIST)


# 主机名里的磁力站特征：按边界匹配，避免 notion.so 之类被 "so" 误伤
_HOST_HINT_RE = re.compile(
    r"cili|magnet|torrent|btso|btfox|cilisou|(?<![a-z])(?:bt|sou|dht|seed)(?![a-z])", re.I
)
_NON_SEARCH_WORDS = (
    "影视", "网盘", "账号", "音乐", "工具", "ai写作", "文档", "博客", "个人主页",
    "游戏", "壁纸", "图片", "素材", "学习", "外语", "社区", "论坛", "教程", "字幕", "直播",
)
_PUBLISH_WORDS = ("发布页", "网址发布", "官方网址", "地址发布", "最新地址", "防走失")


def _score_candidate(url: str, name: str, category: str = "") -> int:
    host = (urlparse(url).hostname or "").lower()
    text = (name + " " + category).lower()
    score = 0
    if "磁力搜索" in category:
        score += 10
    for word in ("磁力", "种子", "dht"):
        if word in text:
            score += 3
    if _HOST_HINT_RE.search(host):
        score += 4
    if re.search(r"/(s|search|so)/?$", urlparse(url).path, re.I) or "{keyword" in url:
        score += 2
    for word in _NON_SEARCH_WORDS:
        if word in text:
            score -= 6
    if any(w in name for w in _PUBLISH_WORDS):
        score -= 10
    return score


def _looks_like_search_candidate(url: str, name: str, category: str = "") -> bool:
    """粗筛：这个外链像不像磁力搜索站；不像的只在候选不够时才拿来兜底试搜。"""
    low_name = (name or "").lower()
    if _is_blacklisted(url) or any(w in low_name for w in _JUNK_NAME_WORDS):
        return False
    host = (urlparse(url).hostname or "").lower()
    text = f"{name} {category}".lower()
    if any(w in text for w in ("磁力", "种子", "磁链", "dht")):
        return True
    if re.search(r"(?<![a-z])(bt|btso|sou|dht|seed|magnet|torrent)(?![a-z])", host):
        return True
    if "{keyword}" in url or "{keyword_b64}" in url:
        return True
    return bool(re.search(r"(?<![a-z])(bt|dht|sou)(?![a-z])", text))


def _detect_block(text: str) -> str:
    """判断页面是不是反爬拦截/人机验证页，是的话返回简短说明。"""
    low = (text or "").lower()
    if any(sign in low for sign in _CF_SIGNS):
        return "Cloudflare 人机验证/拦截页"
    if len(text or "") < 8000 and any(sign in low for sign in _CAPTCHA_SIGNS):
        return "人机验证/验证码页"
    return ""


def _looks_like_js_shell(soup, text: str) -> bool:
    """首页只有脚本外壳、没有表单和链接：搜索入口靠 JS 动态渲染。"""
    if not soup or "<script" not in (text or "").lower():
        return False
    links = soup.find_all("a", href=True)
    body_text = soup.get_text(" ", strip=True)
    return len(links) <= 1 and not soup.find_all("form") and len(body_text) < 60


def extract_links(
    text: str,
    page_url: str,
    *,
    include: str = "",
    exclude: str = "",
) -> list[tuple[str, str, str]]:
    """从导航页 HTML 或索引 JSON 里提取 (url, name, category) 候选列表。

    include / exclude 是导航源自带的取链接规则（正则，匹配 url + 链接文字 + 分类）：
    include 非空时只保留匹配上的链接（严格模式），exclude 匹配上的直接丢掉。
    """
    text = (text or "").strip()
    if not text:
        return []
    found: dict[str, tuple[str, str, str]] = {}
    origin_host = _host_key(page_url)

    def add(url: str, name: str = "", category: str = "") -> None:
        clean = _clean_url(url, page_url)
        if not clean or _is_blacklisted(clean):
            return
        if _host_key(clean) == origin_host:
            return  # 导航站自己不当搜索候选
        # 去掉导航站常见的 ✅ 🔒 等装饰字符
        name = re.sub(r"[\U0001F000-\U0001FAFF\u2600-\u27BF\uFE0F\u2705\u274C\u2122]", "", name).strip()
        name = re.sub(r"\s+", " ", name)[:80]
        if clean not in found or (name and not found[clean][1]):
            found[clean] = (clean, name, (category or "").strip()[:40])

    if text.startswith("[") or text.startswith("{"):
        try:
            data = json.loads(text)
        except ValueError:
            data = None
        if data is not None:
            def walk(obj: Any, category: str = "") -> None:
                if isinstance(obj, list):
                    for item in obj:
                        walk(item, category)
                elif isinstance(obj, dict):
                    cat = str(
                        obj.get("categoryName") or obj.get("category")
                        or obj.get("group") or category or ""
                    )
                    url = obj.get("url") or obj.get("link") or obj.get("href") or ""
                    if isinstance(url, str) and re.match(r"^https?://", url, re.I):
                        name = str(obj.get("name") or obj.get("title") or "")
                        add(url, name, cat)
                    for key, val in obj.items():
                        if key in ("url", "link", "href"):
                            continue
                        walk(val, cat)
                elif isinstance(obj, str) and re.match(r"^https?://", obj, re.I):
                    add(obj, "", category)
            walk(data)
        else:
            for u in set(re.findall(r"https?://[^\s\"'<>()]+", text)):
                add(u)
    else:
        soup = make_soup(text)
        for a in soup.find_all("a", href=True):
            href = a.get("href") or ""
            if "{keyword}" in href:
                add(href, a.get_text(" ", strip=True))
                continue
            name = a.get_text(" ", strip=True) or str(a.get("title") or "")
            parent_text = ""
            if a.parent is not None:
                parent_text = a.parent.get_text(" ", strip=True)[:120]
            add(href, name, parent_text)

    items = list(found.values())
    inc_re = re.compile(include, re.I) if include else None
    exc_re = re.compile(exclude, re.I) if exclude else None
    if inc_re is not None:
        # 严格模式：只认规则命中的链接，不再用站名黑名单猜
        items = [x for x in items if inc_re.search(f"{x[0]} {x[1]} {x[2]}")]
    else:
        items = [x for x in items if not any(w in (x[1] or "").lower() for w in _JUNK_NAME_WORDS)]
    if exc_re is not None:
        items = [x for x in items if not exc_re.search(f"{x[0]} {x[1]} {x[2]}")]
    items.sort(key=lambda x: _score_candidate(x[0], x[1], x[2]), reverse=True)
    return items


def _host_blocked(url: str, block_hosts: list[str] | tuple[str, ...] | set[str]) -> bool:
    """域名是否在全局剔除名单里（含子域名）。"""
    if not block_hosts:
        return False
    host = _host_key(url)
    for raw in block_hosts:
        h = str(raw or "").strip().lower().lstrip(".")
        if not h:
            continue
        if host == h or host.endswith("." + h):
            return True
    return False


# --------------------------------------------------------------------------
# 候选站点探测
# --------------------------------------------------------------------------
_KEYWORD_FIELDS = {"keyword", "keywords", "kw", "q", "word", "wd", "query", "key", "search", "s", "k"}


def _form_candidates(soup, page_url: str) -> list[tuple[str, str]]:
    """从页面表单里提取 (请求模板, 请求方法)。"""
    out: list[tuple[str, str]] = []
    for form in soup.find_all("form"):
        method = (form.get("method") or "get").lower()
        if method not in ("get", "post"):
            continue
        inp = None
        for candidate in form.find_all("input"):
            itype = (candidate.get("type") or "text").lower()
            if itype in ("hidden", "submit", "button", "checkbox", "radio", "image", "file", "password"):
                continue
            if (candidate.get("name") or "").strip().lower() in _KEYWORD_FIELDS:
                inp = candidate
                break
        if inp is None:
            continue
        field = (inp.get("name") or "").strip()
        action = (form.get("action") or "").strip()
        target = urljoin(page_url, action) if action else page_url
        if method == "get":
            if re.search(rf"[?&]{re.escape(field)}=[^&]*", target):
                template = re.sub(rf"([?&]{re.escape(field)}=)[^&]*", r"\1{keyword}", target)
            else:
                template = target + ("&" if "?" in target else "?") + field + "={keyword}"
            out.append((template, "GET"))
        else:
            out.append((target, "POST:" + field))
    return out


def _find_json_rule(data: Any, path: str = "") -> ParseRule | None:
    """递归找 JSON 里带 infohash/magnet 的列表，生成解析规则。"""
    if isinstance(data, dict):
        for key, val in data.items():
            rule = _find_json_rule(val, f"{path}.{key}" if path else key)
            if rule is not None:
                return rule
        return None
    if not isinstance(data, list) or not data:
        return None
    first = data[0]
    if not isinstance(first, dict):
        return None
    keys = {str(k).lower(): k for k in first.keys()}
    hash_key = next((keys[k] for k in ("infohash", "hash", "btih", "magnet", "magnet_link", "magnet_uri") if k in keys), "")
    title_key = next((keys[k] for k in ("name_simple", "name", "title", "filename", "file_name", "file") if k in keys), "")
    if not (hash_key and title_key):
        # 深入子列表继续找
        for idx, item in enumerate(data[:5]):
            if isinstance(item, (dict, list)):
                rule = _find_json_rule(item, f"{path}.{idx}" if path else str(idx))
                if rule is not None:
                    return rule
        return None
    magnet = "{" + hash_key + "}" if "magnet" in hash_key else f"magnet:?xt=urn:btih:{{{hash_key}}}"
    size_key = next((keys[k] for k in ("size_format", "size", "filesize", "file_size") if k in keys), "")
    date_key = next((keys[k] for k in ("created_at", "createdate", "date", "add_time", "update_time", "time") if k in keys), "")
    return ParseRule(
        mode="json",
        item=path,
        title=title_key,
        magnet=magnet,
        size=size_key,
        date=date_key,
    )


def _valid_rows(rows: list[dict]) -> list[dict]:
    return [r for r in rows if r.get("magnet") and re.match(r"^magnet:\?", r.get("magnet", ""), re.I)]


def _js_endpoint_candidates(html: str, root: str) -> list[str]:
    """从首页脚本里找可能的搜索接口路径。"""
    out: list[str] = []
    patterns = (
        r"""["'](/(?:api|search|s|so)[A-Za-z0-9_\-./]*(?:\.php|\.json)?)["']""",
        r"""url\s*:\s*["']([^"']{3,120})["']""",
        r"""value=["'](api/[a-zA-Z0-9_\-/]{3,60})["']""",
        r"""/(api/[a-zA-Z0-9_\-/]{3,60})""",
    )
    for pat in patterns:
        for m in re.findall(pat, html, re.I):
            if m.startswith("api/"):
                m = "/" + m
            u = root + m if m.startswith("/") else m
            if not u.startswith("http") or u.lower().endswith((".js", ".css", ".png", ".ico", ".jpg")):
                continue
            if u not in out:
                out.append(u)
    return out[:5]


def _try_endpoint(
    fetcher: Fetcher,
    url: str,
    *,
    method: str = "GET",
    post_field: str = "",
    body_kind: str = "form",
    headers: dict[str, str] | None = None,
    root: str = "",
    trace: list[str] | None = None,
    keyword: str = _TEST_KEYWORD,
) -> tuple[ParseRule | None, list[dict], bool]:
    """请求一个候选接口并验证能否真正解析出磁力结果，返回 (规则, 预览行, 是否需进详情页)。

    trace 传入列表时会把这次尝试的失败原因记进去（HTTP 错误、反爬页、无磁力等），供探测结果说明用。
    keyword 默认用测试词「电影」，复核时换成乱写的词看接口是否真的按关键词过滤。
    """
    def note(msg: str) -> None:
        if trace is not None:
            trace.append(msg)

    # GET 试搜地址里必须带关键词占位符，否则页面跟关键词无关（比如首页/排行榜），不能当成搜索接口
    if not method.startswith("POST") and "{keyword}" not in url and "{keyword_b64}" not in url:
        note("接口地址里没有关键词占位符，结果与关键词无关")
        return None, [], False

    kw = quote_plus(keyword)
    b64 = base64.urlsafe_b64encode(keyword.encode("utf-8")).decode("ascii").rstrip("=")
    req_url = url.replace("{keyword}", kw).replace("{keyword_b64}", b64)
    req_headers = dict(headers or {})
    body = None
    if method.startswith("POST"):
        field = post_field or method.split(":", 1)[-1] or "keyword"
        if body_kind == "json":
            body = json.dumps({field: keyword, "page": 1, "in_app": True}).encode("utf-8")
            req_headers.setdefault("Content-Type", "application/json")
        else:
            body = f"{field}={kw}&type=all&from=1".encode("utf-8")
            req_headers.setdefault("Content-Type", "application/x-www-form-urlencoded")
    res = fetcher.fetch(req_url, headers=req_headers, data=body, method="POST" if body else "GET",
                        timeout=6, retries=0, verify=False)
    if not res.ok or not res.text:
        note(res.error or "请求失败")
        return None, [], False
    text = res.text.strip()
    if text.startswith("[") or text.startswith("{"):
        try:
            js = json.loads(text)
        except ValueError:
            js = None
        if js is not None:
            rule = _find_json_rule(js)
            if rule:
                try:
                    rows = _valid_rows(parse_results(text, rule, root))
                except ParseError:
                    rows = []
                if rows:
                    return rule, rows, False
            note("返回 JSON 但没找到磁力字段")
        else:
            note("返回内容像被截断或需要验证的 JSON")
        return None, [], False

    expanded = expand_obfuscated_html(text)
    block = _detect_block(expanded)
    if block:
        note(block)
        return None, [], False
    has_magnet = "magnet:?" in expanded.lower()
    has_hash = bool(re.search(r"\b[0-9a-fA-F]{40}\b", expanded))
    def detail_fill(rows: list[dict]) -> bool:
        """列表页拿不到磁力时进前 3 条详情页验证。"""
        hit = False
        for row in rows[:3]:
            detail = row.get("detail") or ""
            if not detail or detail.lower().startswith("magnet:"):
                continue
            dr = fetcher.fetch(detail, headers=req_headers, timeout=5, retries=0, verify=False)
            if dr.ok:
                mag = extract_magnet(expand_obfuscated_html(dr.text))
                if mag:
                    row["magnet"] = mag
                    hit = True
        return hit

    rule = guess_parse_rule(expanded) if (has_magnet or has_hash) else None
    if rule:
        try:
            rows = parse_results(expanded, rule, root)
        except ParseError:
            rows = []
        good = _valid_rows(rows)
        if good:
            return rule, good, False
        if detail_fill(rows) and _valid_rows(rows):
            return rule, _valid_rows(rows), True

    # 详情页型站点：结果列表只给详情链接，磁力藏在详情页里
    links = re.findall(r'href=["\']([^"\']*(?:/information/|/detail/|/torrent/)[^"\']+)["\']', text, re.I)
    if not links:
        links = re.findall(r'href=["\'](/(?:[a-zA-Z0-9_\-]+/)?\d{3,}[^"\']*)["\']', text, re.I)
    if not links:
        # 短视频详情页常见的短 slug：/!mmaA、/@xxxx 这类单段短路径
        links = re.findall(r'href=["\'](/[!@][A-Za-z0-9_\-]{3,30})["\']', text, re.I)
    if not links:
        links = re.findall(
            r'href=["\'](/(?:hash|info|info\.php|thread|view|topic|magnet)[^"\']*)["\']', text, re.I
        )
    if links:
        # 前缀截到最后一个 / 为止（/information/123.html → /information/）；
        # /!mmaA、/@xxxx 这类单段 slug 取前两个字符 /! 或 /@ 当特征
        first = links[0]
        if first.startswith(("/!", "/@")):
            prefix = first[:2]
        else:
            prefix = first[: first.rfind("/") + 1] or "/"
        sample = [
            {"title": "", "magnet": "", "detail": urljoin(root, u)}
            for u in links[:3]
        ]
        if detail_fill(sample) and _valid_rows(sample):
            pattern = (
                r'<a[^>]+href="(?P<detail>'
                + re.escape(prefix)
                + r'[^"]+)"[^>]*>(?P<title>.*?)</a>'
            )
            fallback = ParseRule(mode="regex", regex_item=pattern, regex_flags="si")
            return fallback, _valid_rows(sample), True
    if "请开启javascript" in text.lower() or "enable javascript" in text.lower() or len(text) < 3000:
        note("页面像是 JS 动态渲染，静态请求里没有磁力结果")
    else:
        note("页面无磁力结果")
    return None, [], False


# 探测失败后把各次尝试的原因汇总成一句人话，方便在「发现记录」里看出是反爬还是死站
def _summarize_probe_failure(traces: list[str]) -> str:
    if not traces:
        return "试搜未返回磁力结果（可能需登录、JS 渲染或已失效）"
    if any("与关键词无关" in t for t in traces):
        return "搜索结果与关键词无关（页面不按关键词过滤），不算可用搜索接口"
    http_blocked = sum(1 for t in traces if t.startswith(("HTTP 403", "HTTP 429")))
    net_err = sum(1 for t in traces if "超时" in t or "连接失败" in t or "SSL" in t)
    challenge = sum(1 for t in traces if "验证" in t or "拦截" in t)
    js_only = sum(1 for t in traces if "JS 动态渲染" in t)
    json_none = sum(1 for t in traces if "JSON" in t)
    if challenge:
        return f"试搜遇到人机验证/Cloudflare 反爬页（{challenge} 次），自动请求拿不到结果"
    if http_blocked:
        return f"试搜接口返回 403/429（反爬或限流 {http_blocked} 次），未能拿到磁力结果"
    if js_only:
        return "搜索结果页靠 JS 动态加载，静态请求里没有磁力结果"
    if net_err and net_err == len(traces):
        return "试搜全部超时或连不上（网络不通/域名失效）"
    if json_none:
        return "试搜返回了 JSON 但没有磁力字段（接口可能需要签名或令牌）"
    return "试搜未返回磁力结果（可能需登录、JS 渲染或已失效）"


# 复核用的乱写关键词：真搜索接口搜它应该没有结果，不按关键词过滤的页面照样吐内容
_NONSENSE_KEYWORD = "zzqx9v7k"


def _respects_keyword(
    fetcher: Fetcher,
    url: str,
    *,
    method: str,
    post_field: str,
    body_kind: str,
    headers: dict[str, str],
    root: str,
) -> bool:
    """换乱写关键词再请求一次：还返回磁力结果说明这页跟关键词无关，不是真搜索接口。"""
    try:
        _rule, junk_rows, _follow = _try_endpoint(
            fetcher, url, method=method, post_field=post_field, body_kind=body_kind,
            headers=headers, root=root, keyword=_NONSENSE_KEYWORD,
        )
    except Exception:
        return True  # 复核请求本身出错时按原结果算，不误杀
    return not junk_rows


def probe_candidate(url: str, fetcher: Fetcher, source_name: str, known_hosts: set[str]) -> DiscoveredSite:
    """探测一个导航站外链，成功后返回可直接使用的 SiteConfig。"""
    url = (url or "").strip().rstrip("/")
    host = _host_key(url)
    if host in known_hosts:
        return DiscoveredSite(url=url, source=source_name, status="duplicate",
                              reason="已在站点库中", checked_at=_now())
    name = _domain(url) or host
    try:
        home = fetcher.fetch(url, timeout=6, retries=0, verify=False)
    except Exception as e:
        return DiscoveredSite(url=url, name=name, source=source_name, status="failed",
                              reason=f"首页异常：{e.__class__.__name__}", checked_at=_now())
    if not home.ok:
        err = home.error or "打不开首页"
        if err.startswith(("HTTP 403", "HTTP 429")):
            err += "（站点拒绝自动请求，疑似反爬/限流）"
        return DiscoveredSite(url=url, name=name, source=source_name, status="failed",
                              reason=err, checked_at=_now())
    page_url = home.final_url or url
    parts = urlparse(page_url)
    root = f"{parts.scheme}://{parts.netloc}"
    home_text = home.text or ""
    soup = make_soup(home_text)
    title = (soup.title.get_text(" ", strip=True) if soup.title else "") or name
    title = re.split(r"[-_|—]", title)[0].strip()[:40] or name
    page_param = guess_page_param(home_text)

    block = _detect_block(home_text)
    if block:
        return DiscoveredSite(url=url, name=title, source=source_name, status="failed",
                              reason=f"首页是{block}（反爬拦截），自动爬虫过不去", checked_at=_now())
    if _looks_like_js_shell(soup, home_text):
        redir = f"，已跳转到 {parts.netloc}" if _host_key(page_url) != host else ""
        return DiscoveredSite(
            url=url, name=title, source=source_name, status="failed",
            reason=f"首页只有脚本外壳{redir}，搜索入口和结果靠 JS 动态渲染，静态爬虫抓不到",
            checked_at=_now(),
        )

    attempts: list[tuple[str, str, str, str]] = []
    for tpl, method in _form_candidates(soup, page_url)[:2]:
        attempts.append((tpl, method, "", "form"))
    for u in _js_endpoint_candidates(home.text, root)[:2]:
        attempts.append((u, "POST", "keyword", "json"))
        attempts.append((u, "GET", "", "form"))
    attempts.append((root + "/search?word={keyword_b64}", "GET", "", "form"))
    for path in _JSON_PATHS:
        attempts.append((root + path, "POST", "key", "form"))
        attempts.append((root + path, "POST", "keyword", "json"))
    for path in _PATH_TEMPLATES:
        attempts.append((root + path, "GET", "", "form"))
    # 去重并限制试搜次数，避免爬引太慢
    seen_attempts: set[tuple[str, str, str]] = set()
    unique: list[tuple[str, str, str, str]] = []
    for item in attempts:
        key = (item[0], item[1], item[3])
        if key not in seen_attempts:
            seen_attempts.add(key)
            unique.append(item)
        if len(unique) >= 16:
            break

    last_reason = "试搜未返回磁力结果（可能需登录、JS 渲染或已失效）"
    traces: list[str] = []
    for tpl, method, post_field, body_kind in unique:
        attempt_trace: list[str] = []
        try:
            rule, rows, follow = _try_endpoint(
                fetcher, tpl, method=method, post_field=post_field,
                body_kind=body_kind, headers={"Referer": page_url}, root=root, trace=attempt_trace,
            )
        except Exception as e:
            last_reason = f"试搜异常：{e.__class__.__name__}"
            continue
        if rule is None:
            traces.extend(attempt_trace)
            continue
        # 复核：把关键词换成乱写的字符串再试一次，仍返回磁力结果说明这页不按关键词过滤（排行榜/首页），不能当搜索站
        if not _respects_keyword(
            fetcher, tpl, method=method, post_field=post_field,
            body_kind=body_kind, headers={"Referer": page_url}, root=root,
        ):
            traces.append("搜索结果与关键词无关（页面不按关键词过滤）")
            last_reason = "搜索结果与关键词无关（页面不按关键词过滤），不算可用搜索接口"
            continue
        search_url = add_page_placeholder(tpl, page_param) if not method.startswith("POST") else tpl
        post_body = ""
        headers = {"Referer": page_url}
        if method.startswith("POST"):
            field = post_field or method.split(":", 1)[-1]
            post_body = (
                '{' + json.dumps(field) + ': "{keyword}", "page": {page}, "in_app": true}'
                if body_kind == "json" else f"{field}={{keyword}}&type=all&from={{page}}"
            )
        site = SiteConfig(
            name=title,
            search_url=search_url,
            web_url=page_url if "?q=" not in page_url else "",
            base_url=root,
            enabled=True,
            method="POST" if post_body else "GET",
            encoding="",
            timeout=15,
            headers=headers,
            parse=rule,
            post_body=post_body,
            follow_detail=follow,
            verify_ssl=False,
            note=f"由导航站「{source_name}」自动爬引发现（{_now()}），证书校验已按该站放宽",
        )
        return DiscoveredSite(
            url=url, name=title, source=source_name, status="added",
            reason=f"试搜命中 {len(rows)} 条，解析模式 {rule.mode}"
                   + ("，需进详情页取磁力" if follow else ""),
            checked_at=_now(), site=site,
        )
    return DiscoveredSite(url=url, name=title, source=source_name, status="failed",
                          reason=_summarize_probe_failure(traces) if traces else last_reason,
                          checked_at=_now())


class NavCrawler:
    """导航站爬引器：抓取导航源 → 提取外链 → 自动探测 → 合并进站点库。"""

    def __init__(self, storage: Storage, fetcher: Fetcher | None = None) -> None:
        self.storage = storage
        self.fetcher = fetcher or Fetcher(storage.load_settings())
        self.config_path = storage.data_dir / "nav_sources.json"
        self.discovered_path = storage.data_dir / "discovered.json"

    # ---------- 配置读写 ----------
    def load_config(self) -> NavConfig:
        candidate = self.config_path
        seed = Path(__file__).resolve().parent.parent / "data" / "nav_sources.default.json"
        if not candidate.exists():
            if seed.is_file():
                try:
                    cfg = NavConfig.from_dict(json.loads(seed.read_text(encoding="utf-8")))
                    self.save_config(cfg)
                    return cfg
                except Exception as e:
                    log.warning("读取默认导航源失败：%s", e)
            return NavConfig()
        try:
            raw = json.loads(candidate.read_text(encoding="utf-8"))
            cfg = NavConfig.from_dict(raw)
        except Exception as e:
            log.warning("读取导航源配置失败：%s", e)
            return NavConfig()
        old_version = _to_int(raw.get("version") if isinstance(raw, dict) else None, 1)
        if old_version < NAV_CONFIG_VERSION and seed.is_file():
            try:
                defaults = NavConfig.from_dict(json.loads(seed.read_text(encoding="utf-8")))
                cfg = self._migrate_config(cfg, defaults)
                self.save_config(cfg)
                log.info("导航源配置已升级到 v%d：套用按源取链接规则与剔除名单", NAV_CONFIG_VERSION)
            except Exception as e:
                log.warning("导航源配置升级失败：%s", e)
        return cfg

    @staticmethod
    def _migrate_config(old: NavConfig, defaults: NavConfig) -> NavConfig:
        """旧版配置升级：套用默认的按源规则和剔除名单，保留用户自己加的源与启停状态。"""
        default_by_url = {s.url.rstrip("/").lower(): s for s in defaults.sources}
        merged: list[NavSource] = []
        seen_urls: set[str] = set()
        for src in old.sources:
            key = src.url.rstrip("/").lower()
            if _host_key(src.url) in _RETIRED_NAV_HOSTS or key in seen_urls:
                continue  # 确认无用的导航源（空壳导航页）直接去掉
            seen_urls.add(key)
            base = default_by_url.get(key)
            if base is None:
                merged.append(src)  # 用户自己加的源原样保留
                continue
            merged.append(NavSource(
                name=base.name, url=base.url, enabled=src.enabled,
                interval_hours=base.interval_hours, max_sites=base.max_sites,
                include=base.include, exclude=base.exclude, note=base.note,
            ))
        for key, base in default_by_url.items():
            if key not in seen_urls:
                merged.append(base)
        blocks = list(old.block_hosts)
        for h in defaults.block_hosts:
            if h not in blocks:
                blocks.append(h)
        return NavConfig(
            auto_update=old.auto_update,
            auto_add=old.auto_add,
            check_interval_minutes=old.check_interval_minutes,
            sources=merged,
            block_hosts=blocks,
            last_crawl=old.last_crawl,
            last_summary=old.last_summary,
        )

    def save_config(self, cfg: NavConfig) -> None:
        self._atomic(self.config_path, cfg.to_dict())

    def load_discovered(self) -> list[DiscoveredSite]:
        if not self.discovered_path.exists():
            return []
        try:
            raw = json.loads(self.discovered_path.read_text(encoding="utf-8"))
            items = raw.get("items") if isinstance(raw, dict) else raw
            return [DiscoveredSite(**x) for x in items if isinstance(x, dict)] if isinstance(items, list) else []
        except Exception:
            return []

    def save_discovered(self, items: list[DiscoveredSite]) -> None:
        self._atomic(self.discovered_path, {"version": 1, "items": [x.to_dict() for x in items[:300]]})

    # ---------- 爬引流程 ----------
    def crawl(
        self,
        *,
        auto_add: bool | None = None,
        sources: list[NavSource] | None = None,
        max_per_source: int | None = None,
        force: bool = False,
    ) -> dict[str, Any]:
        """执行一次爬引，返回统计报告。force=True 时忽略「24 小时内失败过」的跳过规则（手动触发用）。"""
        cfg = self.load_config()
        add = cfg.auto_add if auto_add is None else auto_add
        src_list = sources if sources is not None else [s for s in cfg.sources if s.enabled]
        if not src_list:
            return {"sources": 0, "candidates": 0, "added": 0, "failed": 0, "items": []}
        t0 = datetime.now()
        log.info("开始导航站爬引：%d 个源，自动加入=%s", len(src_list), add)

        # 1. 并发抓取导航源并按各自的规则提取外链
        #    (名称, 导航源名, 分类, 是否来自带 include 规则的严格源)
        candidates: dict[str, tuple[str, str, str, bool]] = {}
        with ThreadPoolExecutor(max_workers=min(4, len(src_list))) as pool:
            futures = {pool.submit(self._fetch_source, s, max_per_source, cfg.block_hosts): s
                       for s in src_list}
            for fut in as_completed(futures):
                src = futures[fut]
                try:
                    links = fut.result()
                except Exception as e:
                    log.warning("导航源「%s」抓取异常：%s", src.name, e)
                    continue
                log.info("导航源「%s」提取到 %d 个候选链接", src.name, len(links))
                strict = bool(src.include)
                for url, name, category in links:
                    if url not in candidates:
                        candidates[url] = (name, src.name, category, strict)
                    else:
                        old_name, old_src, old_cat, old_strict = candidates[url]
                        candidates[url] = (
                            old_name, old_src, old_cat or category, old_strict or strict
                        )

        # 2. 优先探测高相关候选：严格源按规则命中的排最前，其次像磁力搜索站的，
        #    明显不相关的只在名额有空时兜底试一下
        def rank(item) -> tuple[int, int]:
            url, (name, _src, category, strict) = item
            return (1 if strict else 0, _score_candidate(url, name, category))

        ordered = sorted(candidates.items(), key=rank, reverse=True)
        relevant = [
            kv for kv in ordered
            if kv[1][3] or _looks_like_search_candidate(kv[0], kv[1][0], kv[1][2])
        ]
        others = [kv for kv in ordered if kv not in relevant]
        ordered = relevant + others
        # 已失败且 24 小时内刚查过的先跳过
        previous = {x.url: x for x in self.load_discovered()}
        known_hosts = {_host_key(s.search_url) for s in self.storage.load_sites()}
        known_hosts |= {_host_key(s.base_url) for s in self.storage.load_sites() if s.base_url}
        todo: list[tuple[str, str, str]] = []
        for url, (name, src_name, category, _strict) in ordered:
            host = _host_key(url)
            if host in known_hosts:
                continue
            prev = previous.get(url)
            if not force and prev and prev.status == "failed" and prev.checked_at:
                try:
                    age = (t0 - datetime.strptime(prev.checked_at, "%Y-%m-%d %H:%M")).total_seconds()
                    if age < 24 * 3600:
                        continue
                except ValueError:
                    pass
            todo.append((url, name, src_name))
            if len(todo) >= 40:
                break

        # 3. 并发探测候选
        results: list[DiscoveredSite] = []
        with ThreadPoolExecutor(max_workers=6) as pool:
            futures = {pool.submit(probe_candidate, u, self.fetcher, src, known_hosts): u
                       for u, _name, src in todo}
            for fut in as_completed(futures):
                try:
                    results.append(fut.result())
                except Exception as e:
                    results.append(DiscoveredSite(url=futures[fut], status="failed",
                                                  reason=f"探测异常：{e.__class__.__name__}",
                                                  checked_at=_now()))

        # 4. 合并可用站点
        added_sites = [r.site for r in results if r.site is not None]
        if add and added_sites:
            existing = self.storage.load_sites()
            merged, count = self.storage.merge_sites(existing, added_sites)
            self.storage.save_sites(merged)
            log.info("导航站爬引：新增 %d 个可用站点", count)
            for r in results:
                if r.site is not None:
                    r.status = "added" if count > 0 else "duplicate"

        # 5. 留存结果并更新最后爬引时间
        fresh = {r.url: r for r in results}
        history = [r for r in previous if r.url not in fresh] + list(fresh.values())
        self.save_discovered(history)
        cfg.last_crawl = t0.strftime("%Y-%m-%d %H:%M")
        cfg.last_summary = f"候选 {len(candidates)} 个，试搜 {len(todo)} 个，可用 {len(added_sites)} 个"
        self.save_config(cfg)
        log.info("导航站爬引结束：%s，耗时 %.1fs", cfg.last_summary, (datetime.now() - t0).total_seconds())
        return {
            "sources": len(src_list),
            "candidates": len(candidates),
            "probed": len(todo),
            "added": len(added_sites) if add else 0,
            "ready": len(added_sites),
            "failed": sum(1 for r in results if r.status == "failed"),
            "items": results,
        }

    def _fetch_source(
        self,
        src: NavSource,
        max_per_source: int | None = None,
        block_hosts: list[str] | None = None,
    ) -> list[tuple[str, str, str]]:
        res = self.fetcher.fetch(src.url, timeout=12, retries=1)
        if not res.ok:
            log.warning("导航源「%s」抓取失败：%s", src.name, res.error)
            return []
        links = extract_links(
            res.text, res.final_url or src.url,
            include=src.include, exclude=src.exclude,
        )
        blocked = block_hosts if block_hosts is not None else self.load_config().block_hosts
        if blocked:
            before = len(links)
            links = [x for x in links if not _host_blocked(x[0], blocked)]
            if before != len(links):
                log.info("导航源「%s」按剔除名单去掉 %d 个已知无用站点", src.name, before - len(links))
        limit = max_per_source or src.max_sites
        return links[:limit]

    def is_due(self) -> bool:
        """按自动更新配置判断现在是否该跑一次爬引。"""
        cfg = self.load_config()
        if not cfg.auto_update or not cfg.sources:
            return False
        if not cfg.last_crawl:
            return True
        try:
            last = datetime.strptime(cfg.last_crawl, "%Y-%m-%d %H:%M")
        except ValueError:
            return True
        return (datetime.now() - last).total_seconds() >= cfg.check_interval_minutes * 60

    @staticmethod
    def _atomic(path: Path, payload: Any) -> None:
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        path.parent.mkdir(parents=True, exist_ok=True)
        import os
        os.replace(tmp, path)
