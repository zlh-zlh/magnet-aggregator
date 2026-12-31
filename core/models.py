"""数据模型：站点配置、解析规则、搜索结果。"""
from __future__ import annotations

import base64
import re
from dataclasses import asdict, dataclass, field
from typing import Any

MAGNET_RE = re.compile(r"magnet:\?[^\s\"'<>]+", re.I)
INFOHASH_RE = re.compile(r"xt=urn:btih:([0-9a-zA-Z]{32,40})", re.I)


def extract_magnet(text: str) -> str:
    """从一段文本里找出第一个 magnet 链接，找不到返回空串。"""
    if not text:
        return ""
    m = MAGNET_RE.search(text)
    return m.group(0) if m else ""


def infohash_of(magnet: str) -> str:
    """取磁力链接里的 info hash，统一成 40 位小写十六进制，用于去重。"""
    m = INFOHASH_RE.search(magnet or "")
    if not m:
        return ""
    raw = m.group(1)
    if len(raw) == 32:
        # base32 编码的 hash 转成十六进制
        try:
            return base64.b32decode(raw.upper()).hex()
        except Exception:
            return raw.lower()
    return raw.lower()


@dataclass
class ParseRule:
    """一个站点的结果页解析规则。

    css 模式：item 是每条结果的容器选择器；其余字段写 `选择器` 或 `选择器@属性`。
    regex 模式：regex_item 对整个结果页做正则，可用命名分组 title / magnet / size / date / detail。
    json 模式：item 是结果列表在 JSON 里的路径（点号分隔，如 data.list）；
    其余字段写「字段名」或带占位符的模板（如 magnet:?xt=urn:btih:{hash}）。
    """

    mode: str = "css"  # css | regex | json
    # ---- css 模式（json 模式复用字段名：item 为列表路径，其余为字段模板）----
    item: str = ""
    title: str = ""
    magnet: str = ""
    size: str = ""
    date: str = ""
    detail: str = ""
    # ---- regex 模式 ----
    regex_item: str = ""
    regex_flags: str = "s"


@dataclass
class SiteConfig:
    """一个被聚合的磁力搜索站点。"""

    name: str = "未命名站点"
    search_url: str = ""  # 支持 {keyword}、{keyword_b64} 和 {page} 占位符
    web_url: str = ""  # 原站浏览页模板（可选）：结果没有详情页链接时，用它带关键词打开原站搜索结果页
    base_url: str = ""  # 补全相对链接用，留空则取搜索地址的域名
    enabled: bool = True
    method: str = "GET"
    encoding: str = ""  # 留空自动判断
    timeout: int = 15
    headers: dict[str, str] = field(default_factory=dict)
    parse: ParseRule = field(default_factory=ParseRule)
    post_body: str = ""  # 非空则用 POST，内容按 JSON 发送，支持 {keyword} {keyword_b64} {page}
    follow_detail: bool = False  # 列表页拿不到磁力时，进详情页再找
    verify_ssl: bool | None = None  # None 跟随全局设置；False 仅该站跳过证书校验
    note: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "SiteConfig":
        if not isinstance(data, dict):
            raise ValueError("站点配置必须是一个 JSON 对象")
        parse_data = data.get("parse") or {}
        if not isinstance(parse_data, dict):
            parse_data = {}
        known = set(ParseRule.__dataclass_fields__)
        parse = ParseRule(
            **{k: str(v) for k, v in parse_data.items() if k in known and v is not None}
        )
        headers = data.get("headers") or {}
        if not isinstance(headers, dict):
            headers = {}
        return cls(
            name=str(data.get("name") or "未命名站点").strip(),
            search_url=str(data.get("search_url") or "").strip(),
            web_url=str(data.get("web_url") or "").strip(),
            base_url=str(data.get("base_url") or "").strip(),
            enabled=bool(data.get("enabled", True)),
            method=str(data.get("method") or ("POST" if str(data.get("post_body") or "").strip() else "GET")).upper(),
            encoding=str(data.get("encoding") or "").strip(),
            timeout=_to_int(data.get("timeout"), 15),
            headers={str(k): str(v) for k, v in headers.items()},
            parse=parse,
            post_body=str(data.get("post_body") or ""),
            follow_detail=bool(data.get("follow_detail", False)),
            verify_ssl=None if data.get("verify_ssl") is None else bool(data.get("verify_ssl")),
            note=str(data.get("note") or ""),
        )


def _to_int(value: Any, default: int) -> int:
    try:
        n = int(value)
        return n if n > 0 else default
    except (TypeError, ValueError):
        return default


@dataclass
class MagnetResult:
    """一条聚合后的搜索结果。"""

    title: str
    magnet: str = ""
    size: str = ""
    date: str = ""
    site: str = ""  # 来源站点名
    detail_url: str = ""
    web_url: str = ""  # 原站里能打开这条结果（或本次搜索）的页面地址
    source_url: str = ""  # 本次搜索命中的页面地址
    infohash: str = ""
    extra: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not self.infohash and self.magnet:
            self.infohash = infohash_of(self.magnet)
