"""代理预检：先 TCP 连通性，再经代理请求一次外网，结果缓存 5 分钟。

借鉴开源项目 BT-Aggregate-Search 的思路：代理配置好后先判断能不能用，
不可用时本次搜索直接走直连，不再每条请求都在坏代理上等超时。
"""
from __future__ import annotations

import socket
import threading
import time
from urllib.parse import urlparse

import requests

# 轻量的外网探测地址，返回 2xx/204 都算通
PROBE_URL = "https://connect.rom.miui.com/generate_204"
CACHE_TTL = 300.0  # 预检结果缓存 5 分钟

_cache: dict[str, tuple[bool, str, float]] = {}
_lock = threading.Lock()


def normalize_proxy(proxy: str) -> str:
    """把 127.0.0.1:7890 这类省略协议的写法补成 http://127.0.0.1:7890。"""
    raw = (proxy or "").strip()
    if not raw:
        return ""
    if "://" not in raw:
        raw = "http://" + raw
    return raw


def parse_proxy(proxy: str) -> tuple[str, int] | None:
    """解析出 (主机, 端口)，格式不对返回 None。"""
    raw = normalize_proxy(proxy)
    if not raw:
        return None
    try:
        parts = urlparse(raw)
        host = parts.hostname
        port = parts.port
    except ValueError:
        return None
    if not host or not port:
        return None
    return host, int(port)


def check_proxy(proxy: str, timeout: float = 4.0, url: str = PROBE_URL) -> tuple[bool, str]:
    """真实检查一次代理是否可用，返回 (是否可用, 说明)。"""
    hp = parse_proxy(proxy)
    if not hp:
        return False, "代理地址格式不对，应类似 http://127.0.0.1:7890"
    host, port = hp
    t0 = time.perf_counter()
    try:
        with socket.create_connection((host, port), timeout=timeout):
            pass
    except OSError as e:
        return False, f"连不上代理 {host}:{port}（{e.__class__.__name__}）"
    tcp_ms = int((time.perf_counter() - t0) * 1000)
    normalized = normalize_proxy(proxy)
    proxies = {"http": normalized, "https": normalized}
    try:
        resp = requests.get(url, proxies=proxies, timeout=timeout, verify=False)
    except requests.exceptions.ProxyError:
        return False, f"代理能连上（TCP {tcp_ms}ms），但无法通过它访问外网"
    except requests.exceptions.Timeout:
        return False, f"代理能连上（TCP {tcp_ms}ms），但经代理请求外网超时"
    except requests.exceptions.RequestException as e:
        return False, f"代理能连上（TCP {tcp_ms}ms），但经代理请求外网失败：{e.__class__.__name__}"
    except Exception as e:  # noqa: BLE001 - 预检失败不应让程序崩
        return False, f"代理预检出错：{e.__class__.__name__}"
    if resp.status_code < 500:
        return True, f"代理可用（TCP {tcp_ms}ms，经代理外网请求 HTTP {resp.status_code}）"
    return False, f"代理能连上（TCP {tcp_ms}ms），但经代理外网请求返回 HTTP {resp.status_code}"


def proxy_status(proxy: str, refresh: bool = False, timeout: float = 4.0) -> tuple[bool, str]:
    """带 5 分钟缓存的预检结果。"""
    key = normalize_proxy(proxy)
    if not key:
        return False, ""
    now = time.monotonic()
    with _lock:
        hit = _cache.get(key)
        if hit and not refresh and now - hit[2] < CACHE_TTL:
            return hit[0], hit[1]
    ok, msg = check_proxy(key, timeout=timeout)
    with _lock:
        _cache[key] = (ok, msg, time.monotonic())
    return ok, msg


def clear_proxy_cache() -> None:
    with _lock:
        _cache.clear()
