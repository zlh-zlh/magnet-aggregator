"""磁力预览：调用 whatslink.info 查询磁力的元数据与视频截图。

借鉴开源项目 BT-Aggregate-Search 的「磁力预览」功能：不必先下载，
就能看到这条磁力里大概是什么文件、多大、几张预览图。
"""
from __future__ import annotations

from dataclasses import dataclass, field

import requests

from .proxy import normalize_proxy
from .ranking import format_size_text

API_URL = "https://whatslink.info/api/v1/link"

# 接口返回的 file_type / type 常见取值
TYPE_LABELS = {
    "folder": "文件夹 / 合集",
    "file": "单个文件",
    "video": "视频",
    "audio": "音频",
    "image": "图片",
    "archive": "压缩包",
    "document": "文档",
}


@dataclass
class PreviewInfo:
    ok: bool
    name: str = ""
    file_type: str = ""
    size_bytes: int = 0
    count: int = 0
    screenshots: list[str] = field(default_factory=list)
    error: str = ""

    @property
    def size_text(self) -> str:
        return format_size_text(str(self.size_bytes)) if self.size_bytes else ""

    @property
    def type_text(self) -> str:
        key = (self.file_type or "").strip().lower()
        return TYPE_LABELS.get(key, self.file_type or "未知类型")


def _proxies(proxy: str) -> dict[str, str] | None:
    p = normalize_proxy(proxy)
    return {"http": p, "https": p} if p else None


def fetch_preview(
    magnet: str,
    timeout: float = 25.0,
    proxy: str = "",
    verify: bool = False,
    api_url: str = API_URL,
) -> PreviewInfo:
    """查询一条磁力的预览信息；新磁力的解析可能要等几秒到几十秒。"""
    magnet = (magnet or "").strip()
    if not magnet.lower().startswith("magnet:?"):
        return PreviewInfo(False, error="这条结果没有可用的磁力链接")
    try:
        resp = requests.get(
            api_url,
            params={"url": magnet},
            timeout=timeout,
            proxies=_proxies(proxy),
            verify=verify,
        )
        resp.raise_for_status()
        data = resp.json()
    except requests.exceptions.Timeout:
        return PreviewInfo(False, error="预览接口超时（新磁力解析可能需要更久，稍后再试）")
    except requests.exceptions.RequestException as e:
        return PreviewInfo(False, error=f"预览接口请求失败：{e.__class__.__name__}")
    except ValueError:
        return PreviewInfo(False, error="预览接口返回的不是有效 JSON")
    if not isinstance(data, dict):
        return PreviewInfo(False, error="预览接口返回格式不对")

    error = str(data.get("error") or "").strip()
    if error:
        return PreviewInfo(False, error=error)

    shots: list[str] = []
    for item in data.get("screenshots") or []:
        if isinstance(item, dict):
            url = str(item.get("screenshot") or "").strip()
            if url:
                shots.append(url)
        elif isinstance(item, str) and item.strip():
            shots.append(item.strip())
    try:
        size_bytes = int(data.get("size") or 0)
    except (TypeError, ValueError):
        size_bytes = 0
    try:
        count = int(data.get("count") or 0)
    except (TypeError, ValueError):
        count = 0
    return PreviewInfo(
        ok=True,
        name=str(data.get("name") or "").strip(),
        file_type=str(data.get("file_type") or data.get("type") or "").strip(),
        size_bytes=size_bytes,
        count=count,
        screenshots=shots,
    )


def download_image(
    url: str,
    timeout: float = 12.0,
    proxy: str = "",
    verify: bool = False,
) -> bytes:
    """下载一张预览截图，失败返回空字节（不抛异常）。"""
    if not url:
        return b""
    try:
        resp = requests.get(url, timeout=timeout, proxies=_proxies(proxy), verify=verify)
        if resp.ok and resp.content:
            return resp.content
    except Exception:  # noqa: BLE001 - 单张截图失败不影响其它截图
        pass
    return b""
