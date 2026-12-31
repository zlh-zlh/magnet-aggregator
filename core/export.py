"""搜索结果导出：CSV（Excel 可直接打开）与 JSON。"""
from __future__ import annotations

import csv
import json
import time
from pathlib import Path

from .models import MagnetResult
from .ranking import file_format, score_of

CSV_HEADERS = ["名称", "磁力链接", "格式", "大小", "时间", "来源", "相关度", "详情页", "原站"]


def result_to_dict(r: MagnetResult) -> dict:
    """单条结果转成便于二次处理的字典。"""
    score = score_of(r)
    return {
        "title": r.title,
        "magnet": r.magnet,
        "infohash": r.infohash,
        "format": file_format(r.title),
        "size": r.size,
        "date": r.date,
        "site": r.site,
        "relevance": round(score, 2) if score > 0 else None,
        "detail_url": r.detail_url,
        "web_url": r.web_url,
        "source_url": r.source_url,
    }


def export_csv(path: str | Path, results: list[MagnetResult]) -> int:
    """写 UTF-8 BOM 的 CSV，避免 Excel 打开中文乱码。返回导出条数。"""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    with open(target, "w", encoding="utf-8-sig", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(CSV_HEADERS)
        for r in results:
            score = score_of(r)
            writer.writerow([
                r.title,
                r.magnet,
                file_format(r.title) or "",
                r.size,
                r.date,
                r.site,
                f"{score:g}%" if score > 0 else "",
                r.detail_url or r.web_url or "",
                r.source_url,
            ])
    return len(results)


def export_json(path: str | Path, results: list[MagnetResult], keyword: str = "") -> int:
    """写 JSON（含关键词、导出时间与全部字段）。返回导出条数。"""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "keyword": keyword,
        "exported_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "count": len(results),
        "results": [result_to_dict(r) for r in results],
    }
    target.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return len(results)
