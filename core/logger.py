"""运行日志：写 data/logs/app.log（按大小滚动），后台的「运行日志」面板读它来展示和搜索。"""
from __future__ import annotations

import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path

from .storage import DEFAULT_DATA_DIR

LOG_FORMAT = "%(asctime)s [%(levelname)s] %(message)s"
LOG_DATEFMT = "%Y-%m-%d %H:%M:%S"
_configured = False


def log_dir() -> Path:
    path = DEFAULT_DATA_DIR / "logs"
    path.mkdir(parents=True, exist_ok=True)
    return path


def log_file() -> Path:
    return log_dir() / "app.log"


def setup_logging() -> Path:
    """程序启动时调用一次。返回日志文件路径。"""
    global _configured
    target = log_file()
    if _configured:
        return target
    root = logging.getLogger("magnet")
    root.setLevel(logging.INFO)
    root.propagate = False
    handler = RotatingFileHandler(
        target, maxBytes=1_000_000, backupCount=3, encoding="utf-8", delay=True
    )
    handler.setFormatter(logging.Formatter(LOG_FORMAT, LOG_DATEFMT))
    root.addHandler(handler)
    _configured = True
    return target


def get_logger(name: str) -> logging.Logger:
    return logging.getLogger("magnet." + name)


def read_log_lines(limit: int = 800) -> list[str]:
    """读日志文件最后 limit 行。文件不存在返回空列表。"""
    target = log_file()
    if not target.exists():
        return []
    try:
        with open(target, "r", encoding="utf-8", errors="replace") as f:
            lines = f.read().splitlines()
    except OSError:
        return []
    return lines[-limit:]


def search_log_lines(keyword: str, limit: int = 800) -> list[str]:
    """按关键词过滤日志：空格分开的多个词要求全部命中（不区分大小写）。"""
    lines = read_log_lines(limit)
    words = [w.lower() for w in (keyword or "").split() if w.strip()]
    if not words:
        return lines
    return [ln for ln in lines if all(w in ln.lower() for w in words)]
