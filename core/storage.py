"""站点配置与全局设置的本地存储、导入导出。"""
from __future__ import annotations

import json
import os
import re
import shutil
import sys
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from .downloaders import Downloader, ensure_downloaders
from .models import SiteConfig


def _app_dir() -> Path:
    """打包成 EXE 后数据放在 EXE 旁边，源码运行时放在项目根目录。"""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


APP_DIR = _app_dir()
DEFAULT_DATA_DIR = APP_DIR / "data"


def bundled_data_file(name: str) -> Path | None:
    """找随程序一起打包的预置数据文件（EXE 解包目录或项目 data 目录）。"""
    candidates: list[Path] = []
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        candidates.append(Path(meipass) / "data" / name)
    candidates.append(APP_DIR / "data" / name)
    for path in candidates:
        if path.is_file():
            return path
    return None


@dataclass
class AppSettings:
    """全局设置。"""

    user_agent: str = (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
    )
    proxy: str = ""  # 例如 http://127.0.0.1:7890，留空直连
    proxy_fallback: bool = True  # 代理不可用时自动改用直连，代理失败也会尝试另一条路
    max_workers: int = 6  # 同时抓取的站点数
    timeout: int = 15
    verify_ssl: bool = True
    # 下载软件关联：列表第一项作为「下载」按钮的默认程序
    downloaders: list[Downloader] = field(default_factory=list)
    # 上次使用的搜索模式与排序方式
    search_mode: str = "normal"
    sort_key: str = "relevance"
    sort_desc: bool = True
    # 多条件综合加权排序：[[key, desc], ...]，越靠前权重越高，按当前结果批分布动态评权
    sort_rules: list = field(default_factory=lambda: [["relevance", True], ["size", True]])
    # 是否启用我们自己的「评权排序」算法（主界面大勾选框）；False 时按网站原样输出顺序显示
    weight_sort: bool = True
    # 翻页与去重：0 表示按原站实际页数一直翻到尾页；默认保留每个原站的条目
    max_pages: int = 0
    dedupe: bool = False
    # 结果表格分页：每页最多显示多少条，搜索结果先缓存再分批显示
    page_size: int = 100
    cache_results: bool = True
    # 分批整理节点：每抓满多少页就把这一批按当前排序整理好显示，0 表示关掉、全部搜完再统一整理
    batch_pages: int = 20

    def __post_init__(self) -> None:
        self.downloaders = ensure_downloaders(list(self.downloaders or []))

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "AppSettings":
        if not isinstance(data, dict):
            return cls()
        base = cls()
        raw_dl = data.get("downloaders")
        downloaders: list[Downloader] = []
        if isinstance(raw_dl, list):
            for item in raw_dl:
                try:
                    downloaders.append(Downloader.from_dict(item))
                except Exception:
                    continue
        rules = _parse_sort_rules(data.get("sort_rules"))
        if not rules:
            sk = str(data.get("sort_key") or "relevance")
            if sk in {"relevance", "size", "date", "title", "site"}:
                rules = [[sk, bool(data.get("sort_desc", True))]]
            else:
                rules = [["relevance", True], ["size", True]]
        return cls(
            user_agent=str(data.get("user_agent") or base.user_agent),
            proxy=str(data.get("proxy") or "").strip(),
            proxy_fallback=bool(data.get("proxy_fallback", True)),
            max_workers=max(1, min(32, _to_int(data.get("max_workers"), base.max_workers))),
            timeout=max(3, min(120, _to_int(data.get("timeout"), base.timeout))),
            verify_ssl=bool(data.get("verify_ssl", True)),
            downloaders=downloaders,
            search_mode=str(data.get("search_mode") or "normal"),
            sort_key=str(data.get("sort_key") or "relevance"),
            sort_desc=bool(data.get("sort_desc", True)),
            sort_rules=rules,
            weight_sort=bool(data.get("weight_sort", data.get("relevance_first", True))),
            max_pages=max(0, min(200, _to_int(data.get("max_pages"), 0))),
            dedupe=bool(data.get("dedupe", False)),
            page_size=max(20, min(1000, _to_int(data.get("page_size"), 100))),
            cache_results=bool(data.get("cache_results", True)),
            batch_pages=max(0, min(200, _to_int(data.get("batch_pages"), 20))),
        )


def _parse_sort_rules(value: Any) -> list[list]:
    """解析多条件排序配置为 [[key, desc], ...]，去掉无效键与重复项。"""
    valid = {"relevance", "size", "date", "title", "site"}
    out: list[list] = []
    seen: set[str] = set()
    if isinstance(value, list):
        for item in value:
            if isinstance(item, (list, tuple)) and item:
                key = str(item[0])
                desc = bool(item[1]) if len(item) > 1 else (key != "title")
            else:
                continue
            if key in valid and key not in seen:
                seen.add(key)
                out.append([key, desc])
    return out


def _to_int(value: Any, default: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


class Storage:
    """负责 data/ 目录下的 sites.json、settings.json、history.json。"""

    def __init__(self, data_dir: str | Path | None = None, seed_default: bool = False) -> None:
        self.data_dir = Path(data_dir) if data_dir else DEFAULT_DATA_DIR
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.sites_path = self.data_dir / "sites.json"
        self.settings_path = self.data_dir / "settings.json"
        self.history_path = self.data_dir / "history.json"
        if seed_default and not self.sites_path.exists():
            seed = bundled_data_file("sites.default.json")
            if seed is not None:
                try:
                    shutil.copyfile(seed, self.sites_path)
                except OSError:
                    pass

    # ---------- 站点 ----------
    def load_sites(self) -> list[SiteConfig]:
        if not self.sites_path.exists():
            return []
        try:
            raw = json.loads(self.sites_path.read_text(encoding="utf-8"))
        except Exception:
            # 文件损坏时尝试用备份
            backup = self.sites_path.with_suffix(".json.bak")
            if backup.exists():
                try:
                    raw = json.loads(backup.read_text(encoding="utf-8"))
                except Exception:
                    return []
            else:
                return []
        if isinstance(raw, dict):
            raw = raw.get("sites") or []
        sites: list[SiteConfig] = []
        if isinstance(raw, list):
            for item in raw:
                try:
                    sites.append(SiteConfig.from_dict(item))
                except Exception:
                    continue
        return sites

    def save_sites(self, sites: list[SiteConfig]) -> None:
        payload = {"version": 1, "sites": [s.to_dict() for s in sites]}
        self._atomic_write(self.sites_path, payload)

    # ---------- 设置 ----------
    def load_settings(self) -> AppSettings:
        if not self.settings_path.exists():
            return AppSettings()
        try:
            return AppSettings.from_dict(
                json.loads(self.settings_path.read_text(encoding="utf-8"))
            )
        except Exception:
            return AppSettings()

    def save_settings(self, settings: AppSettings) -> None:
        self._atomic_write(self.settings_path, asdict(settings))

    # ---------- 搜索历史 ----------
    def load_history(self, limit: int = 20) -> list[str]:
        if not self.history_path.exists():
            return []
        try:
            raw = json.loads(self.history_path.read_text(encoding="utf-8"))
            if isinstance(raw, list):
                return [str(x) for x in raw if str(x).strip()][:limit]
        except Exception:
            pass
        return []

    def add_history(self, keyword: str, limit: int = 20) -> list[str]:
        keyword = keyword.strip()
        if not keyword:
            return self.load_history(limit)
        items = [k for k in self.load_history(limit) if k != keyword]
        items.insert(0, keyword)
        items = items[:limit]
        self._atomic_write(self.history_path, items)
        return items

    # ---------- 导入导出 ----------
    def import_sites_file(self, path: str | Path) -> tuple[list[SiteConfig], list[str]]:
        """从文件导入站点配置，返回 (站点列表, 警告信息)。支持 JSON 或逐行文本。"""
        text = Path(path).read_text(encoding="utf-8-sig", errors="replace")
        return self.import_sites_text(text)

    def import_sites_text(self, text: str) -> tuple[list[SiteConfig], list[str]]:
        """导入文本：JSON（数组/{"sites":[...]}/单个对象）或逐行 `名称 | 搜索地址`。"""
        warnings: list[str] = []
        sites: list[SiteConfig] = []
        stripped = text.strip()
        if not stripped:
            return sites, ["内容为空"]

        if stripped[0] in "[{":
            try:
                data = json.loads(stripped)
            except json.JSONDecodeError as e:
                raise ValueError(f"JSON 格式有误（第 {e.lineno} 行）：{e.msg}")
            if isinstance(data, dict):
                items = data.get("sites") if isinstance(data.get("sites"), list) else [data]
            elif isinstance(data, list):
                items = data
            else:
                items = []
            for idx, item in enumerate(items, 1):
                try:
                    cfg = SiteConfig.from_dict(item)
                except Exception as e:
                    warnings.append(f"第 {idx} 个站点跳过：{e}")
                    continue
                if not cfg.search_url:
                    warnings.append(f"站点「{cfg.name}」缺少搜索地址，已跳过")
                    continue
                sites.append(cfg)
        else:
            # 逐行文本：名称 | 搜索地址   或   名称,搜索地址   或   裸地址
            for lineno, line in enumerate(stripped.splitlines(), 1):
                line = line.strip()
                if not line or line.startswith("#"):
                    continue
                name, url = "", ""
                if "|" in line:
                    name, _, url = line.partition("|")
                elif "," in line and "http" in line and line.index(",") < line.index("http"):
                    name, _, url = line.partition(",")
                else:
                    url = line
                name, url = name.strip(), url.strip()
                if not re.match(r"^https?://", url, re.I):
                    warnings.append(f"第 {lineno} 行不是有效的网址，已跳过")
                    continue
                if "{keyword}" not in url:
                    warnings.append(
                        f"第 {lineno} 行的地址没有 {{keyword}} 占位符，已跳过（可改用 JSON 导入）"
                    )
                    continue
                if not name:
                    name = re.sub(r"^https?://([^/]+).*$", r"\1", url)
                sites.append(SiteConfig(name=name, search_url=url))
        if not sites and not warnings:
            warnings.append("没有识别到可导入的站点")
        return sites, warnings

    def export_sites_file(self, sites: list[SiteConfig], path: str | Path) -> None:
        payload = {"version": 1, "sites": [s.to_dict() for s in sites]}
        Path(path).write_text(
            json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
        )

    def merge_sites(
        self, existing: list[SiteConfig], incoming: list[SiteConfig]
    ) -> tuple[list[SiteConfig], int]:
        """把导入的站点并入现有列表（按搜索地址去重），返回 (新列表, 实际新增数)。"""
        seen = {s.search_url.strip().lower() for s in existing}
        added = 0
        merged = list(existing)
        for s in incoming:
            key = s.search_url.strip().lower()
            if key in seen:
                continue
            seen.add(key)
            merged.append(s)
            added += 1
        return merged, added

    # ---------- 内部 ----------
    def _atomic_write(self, path: Path, payload: Any) -> None:
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        if path.exists():
            try:
                shutil.copyfile(path, path.with_suffix(path.suffix + ".bak"))
            except OSError:
                pass
        os.replace(tmp, path)
