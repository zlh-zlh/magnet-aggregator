"""搜索结果缓存：边搜边落盘，先缓存一部分就能翻页查看。"""
from __future__ import annotations

import json
import os
import time
from dataclasses import asdict
from pathlib import Path
from typing import Any

from .models import MagnetResult


class ResultCache:
    """把最近一次搜索的结果保存到 data/cache/last_search.json。

    搜索过程中定期增量落盘，即使中途停止或程序退出，也能载入已缓存的那部分。
    """

    def __init__(self, data_dir: str | Path, enabled: bool = True) -> None:
        self.dir = Path(data_dir) / "cache"
        self.path = self.dir / "last_search.json"
        self.enabled = enabled
        self.dir.mkdir(parents=True, exist_ok=True)

    def save(
        self,
        keyword: str,
        results: list[MagnetResult],
        completed: bool = False,
        pages: int = 0,
        merged_rows: int = 0,
        raw_results: list[MagnetResult] | None = None,
        dedupe: bool = False,
    ) -> bool:
        """原子写入当前已缓存的结果；raw_results 传原始未合并列表以便切换合并开关。"""
        if not self.enabled:
            return False
        payload = {
            "version": 1,
            "keyword": keyword,
            "saved_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "completed": bool(completed),
            "pages": int(pages),
            "merged_rows": int(merged_rows),
            "dedupe": bool(dedupe),
            "results": [asdict(r) for r in results],
        }
        if raw_results is not None:
            payload["raw_results"] = [asdict(r) for r in raw_results]
        try:
            self.dir.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, self.path)
            return True
        except OSError:
            return False

    def load(self) -> dict[str, Any] | None:
        """读取上次缓存；返回 keyword / saved_at / completed / results / pages。"""
        if not self.path.is_file():
            return None
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            if not isinstance(raw, dict):
                return None
            items = raw.get("results") or []
            results: list[MagnetResult] = []
            for item in items:
                try:
                    results.append(MagnetResult(**{
                        k: v for k, v in item.items()
                        if k in MagnetResult.__dataclass_fields__ and v is not None
                    }))
                except Exception:
                    continue
            raw_items = raw.get("raw_results")
            raw_results: list[MagnetResult] | None = None
            if isinstance(raw_items, list):
                raw_results = []
                for item in raw_items:
                    try:
                        raw_results.append(MagnetResult(**{
                            k: v for k, v in item.items()
                            if k in MagnetResult.__dataclass_fields__ and v is not None
                        }))
                    except Exception:
                        continue
            return {
                "keyword": str(raw.get("keyword") or ""),
                "saved_at": str(raw.get("saved_at") or ""),
                "completed": bool(raw.get("completed", False)),
                "pages": int(raw.get("pages") or 0),
                "merged_rows": int(raw.get("merged_rows") or 0),
                "dedupe": bool(raw.get("dedupe", False)),
                "results": results,
                "raw_results": raw_results if raw_results is not None else list(results),
            }
        except (OSError, ValueError):
            return None

    def clear(self) -> None:
        for p in (self.path, self.path.with_suffix(".json.bak")):
            try:
                if p.exists():
                    p.unlink()
            except OSError:
                pass
