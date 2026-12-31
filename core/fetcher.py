"""HTTP 抓取层：requests 封装，带重试、超时、编码判断、代理。"""
from __future__ import annotations

import re
import threading
import time
from dataclasses import dataclass

import requests

from .logger import get_logger
from .proxy import normalize_proxy, proxy_status
from .storage import AppSettings

log = get_logger("fetcher")

DEFAULT_HEADERS = {
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
}


@dataclass
class FetchResult:
    ok: bool
    url: str = ""
    final_url: str = ""
    status: int = 0
    text: str = ""
    error: str = ""


def _decode_body(resp: requests.Response, forced: str = "") -> str:
    """按 强制编码 → 响应头 charset → meta charset → 自动探测 的顺序解码。"""
    raw = resp.content
    candidates: list[str] = []
    if forced:
        candidates.append(forced)
    ct = resp.headers.get("content-type", "")
    m = re.search(r"charset=([\w-]+)", ct, re.I)
    if m:
        candidates.append(m.group(1))
    head = raw[:4096].decode("ascii", errors="ignore")
    m = re.search(r"<meta[^>]+charset=[\"']?\s*([\w-]+)", head, re.I)
    if m:
        candidates.append(m.group(1))
    for enc in candidates:
        try:
            return raw.decode(enc, errors="replace")
        except LookupError:
            continue
    # 最后一招：让 requests 自己猜
    try:
        if resp.encoding and resp.encoding.lower() not in ("iso-8859-1",):
            return raw.decode(resp.encoding, errors="replace")
    except (LookupError, TypeError):
        pass
    apparent = resp.apparent_encoding
    if apparent:
        try:
            return raw.decode(apparent, errors="replace")
        except (LookupError, TypeError):
            pass
    return raw.decode("utf-8", errors="replace")


class Fetcher:
    """线程安全的抓取器：每个线程各用一个 requests.Session。"""

    def __init__(self, settings: AppSettings | None = None) -> None:
        self.settings = settings or AppSettings()
        self._local = threading.local()

    def update_settings(self, settings: AppSettings) -> None:
        self.settings = settings
        # 让各线程下次重新建 session 使代理生效
        for attr in ("session", "sessions"):
            if hasattr(self._local, attr):
                delattr(self._local, attr)

    def _session(self, use_proxy: bool = True) -> requests.Session:
        sessions = getattr(self._local, "sessions", None)
        if sessions is None:
            sessions = {}
            self._local.sessions = sessions
        key = "proxy" if use_proxy else "direct"
        session = sessions.get(key)
        if session is None:
            session = requests.Session()
            # 不走系统环境变量里的代理：走哪条路由程序自己的设置决定，避免「直连」被环境代理带偏
            session.trust_env = False
            proxy = normalize_proxy(self.settings.proxy)
            if use_proxy and proxy:
                session.proxies = {"http": proxy, "https": proxy}
            sessions[key] = session
        return session

    def _routes(self) -> list[tuple[bool, str]]:
        """本次请求先走哪条路：(是否用代理, 名称)。

        配置了代理时先做预检：代理可用就「先代理、失败再直连」；
        预检不通过就只走直连，避免每条请求都在坏代理上耗超时。
        """
        proxy = normalize_proxy(self.settings.proxy)
        if not proxy:
            return [(False, "直连")]
        if not getattr(self.settings, "proxy_fallback", True):
            return [(True, "代理")]
        ok, msg = proxy_status(proxy)
        if ok:
            return [(True, "代理"), (False, "直连")]
        log.warning("代理预检未通过（%s），本次搜索仅走直连", msg)
        return [(False, "直连")]

    def fetch(
        self,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        timeout: int | None = None,
        encoding: str = "",
        method: str = "GET",
        data: dict | None = None,
        retries: int = 2,
        verify: bool | None = None,
    ) -> FetchResult:
        req_headers = dict(DEFAULT_HEADERS)
        if self.settings.user_agent:
            req_headers["User-Agent"] = self.settings.user_agent
        if headers:
            req_headers.update(headers)
        timeout = timeout or self.settings.timeout
        last_error = "未知错误"
        routes = self._routes()
        for route_idx, (use_proxy, label) in enumerate(routes):
            if route_idx > 0:
                log.info("改用%s重试：%s", label, url)
            for attempt in range(retries + 1):
                try:
                    resp = self._session(use_proxy).request(
                        method.upper(),
                        url,
                        headers=req_headers,
                        data=data,
                        timeout=timeout,
                        verify=self.settings.verify_ssl if verify is None else verify,
                        allow_redirects=True,
                    )
                    if resp.status_code == 429 or resp.status_code >= 500:
                        last_error = f"HTTP {resp.status_code}（站点限流或故障）"
                        time.sleep(0.8 * (attempt + 1))
                        continue
                    if resp.status_code >= 400:
                        return FetchResult(
                            ok=False,
                            url=url,
                            final_url=resp.url,
                            status=resp.status_code,
                            error=f"HTTP {resp.status_code}",
                        )
                    text = _decode_body(resp, encoding)
                    if route_idx > 0:
                        log.info("经%s访问成功：%s", label, url)
                    return FetchResult(
                        ok=True,
                        url=url,
                        final_url=resp.url,
                        status=resp.status_code,
                        text=text,
                    )
                except requests.exceptions.SSLError:
                    last_error = "SSL 证书校验失败（可在设置里关闭证书校验）"
                    break
                except requests.exceptions.ProxyError:
                    last_error = "代理连接失败，请检查设置里的代理地址"
                except requests.exceptions.Timeout:
                    last_error = "请求超时"
                except requests.exceptions.ConnectionError:
                    last_error = "连接失败（域名无法解析、被墙或站点不可达）"
                except requests.exceptions.InvalidURL:
                    last_error = "搜索地址格式不对"
                    break
                except requests.exceptions.RequestException as e:
                    last_error = f"请求异常：{e.__class__.__name__}"
        return FetchResult(ok=False, url=url, error=last_error)
