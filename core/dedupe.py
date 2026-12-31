"""智能合并重复：同名、或名字相近且文件大小相当的磁力结果合并成一条。

判定顺序（任意一条命中即视为同一条资源）：
1. info hash 相同；
2. 归一化标题相同（忽略大小写、扩展名、标点和空格）；
3. 归一化标题足够相似（相似度 90% 以上，或一个是另一个的高占比子串），
   并且两边都有文件大小、相差在 5%（或 8 MB）以内。
"""
from __future__ import annotations

import difflib
import math
import re
import unicodedata

from .models import MagnetResult
from .ranking import parse_size

# 比较标题时忽略的常见文件扩展名
_EXT_RE = re.compile(
    r"\.(?:mkv|mp4|avi|rmvb|wmv|mov|ts|m2ts|flv|webm|iso|zip|rar|7z|tar|torrent|"
    r"srt|ass|ssa|sub|mp3|flac|wav|aac|m4a|epub|pdf|txt|exe|apk|jpg|png)$",
    re.I,
)
# 只保留中日韩文字和字母数字，其余标点、空格、括号装饰一律去掉
_SPLIT_RE = re.compile(r"[^0-9a-z\u4e00-\u9fff]+")

TITLE_RATIO = 0.88  # 名字相似度门槛
FUZZY_MIN_LEN = 8  # 太短的标题只认完全相同或高度包含，不做模糊相似
SIZE_TOLERANCE = 0.05  # 大小允许相差 5%
SIZE_FLOOR = 8 * 1024 * 1024  # 小文件至少允许差 8 MB


def normalize_title(title: str) -> str:
    """归一化标题：去扩展名、标点、空格，转小写。"""
    t = unicodedata.normalize("NFKC", title or "").strip().lower()
    t = _EXT_RE.sub("", t)
    return _SPLIT_RE.sub("", t)


def title_similar(a: str, b: str, ratio: float = TITLE_RATIO) -> bool:
    """两个已归一化的标题是否算「名字差不多」。"""
    if not a or not b:
        return False
    if a == b:
        return True
    shorter, longer = (a, b) if len(a) <= len(b) else (b, a)
    # 一个是另一个的子串，且占比够高（避免「流浪地球」把「流浪地球2」吞掉）
    if len(shorter) >= 6 and shorter in longer and len(shorter) >= len(longer) * 0.8:
        return True
    # 模糊相似只对够长的标题生效，避免把「流浪地球」「流浪地球2」这种短名误合并
    if len(shorter) < FUZZY_MIN_LEN:
        return False
    longest = len(longer)
    if abs(len(a) - len(b)) > max(3, int(longest * 0.3)):
        return False
    return difflib.SequenceMatcher(None, a, b).ratio() >= ratio


def size_close(bytes_a: int | None, bytes_b: int | None,
               tolerance: float = SIZE_TOLERANCE, floor: int = SIZE_FLOOR) -> bool:
    """两个文件大小是否「差不多」：相差不超过 5% 或 8 MB。"""
    if not bytes_a or not bytes_b or bytes_a <= 0 or bytes_b <= 0:
        return False
    return abs(bytes_a - bytes_b) <= max(floor, int(max(bytes_a, bytes_b) * tolerance))


def _bucket(size_bytes: int) -> int:
    """按 log2 刻度分桶（每桶约 3.5% 宽），查相邻几个桶即可覆盖 5% 容差。"""
    return int(math.floor(math.log2(max(1, size_bytes)) * 20))


class ResultMerger:
    """逐条喂入结果，命中同名或「名字相近 + 大小相当」时合并进已有条目。

    合并后的主条目保留第一位出现的结果，`extra` 里记录：
    - merged_count：合并了多少条原始结果（含自己）；
    - merged_sites：出现过的来源站点列表；
    - merged_titles：被合并进来的其他写法的标题（最多 20 个）。
    被合并条目缺失的字段（大小、时间、磁力、详情地址）会用来补全主条目。
    """

    def __init__(self, tolerance: float = SIZE_TOLERANCE) -> None:
        self._tolerance = tolerance
        self._by_hash: dict[str, MagnetResult] = {}
        self._by_name: dict[str, MagnetResult] = {}
        self._by_size: dict[int, list[tuple[str, int, MagnetResult]]] = {}

    # ---------- 查询 ----------
    def find(self, r: MagnetResult) -> MagnetResult | None:
        """找出与 r 重复的已有条目，没有返回 None。"""
        if r.infohash:
            hit = self._by_hash.get(r.infohash)
            if hit is not None:
                return hit
        name = normalize_title(r.title)
        if name:
            hit = self._by_name.get(name)
            if hit is not None:
                return hit
        size = parse_size(r.size) or 0
        # 模糊合并必须两边都有大小可比；没大小的只认前面的「同名」规则
        if name and size > 0:
            bucket = _bucket(size)
            for k in range(bucket - 2, bucket + 3):
                for cand_name, cand_size, cand in self._by_size.get(k, ()):
                    if cand_name == name:
                        continue
                    if not size_close(cand_size, size, self._tolerance):
                        continue
                    if title_similar(name, cand_name):
                        return cand
        return None

    # ---------- 登记 / 合并 ----------
    def add(self, r: MagnetResult) -> MagnetResult | None:
        """尝试把 r 合并到已有条目：命中返回已有条目（已合并），否则登记并返回 None。"""
        hit = self.find(r)
        if hit is not None:
            self._merge_into(hit, r)
            return hit
        self.register(r)
        return None

    def register(self, r: MagnetResult) -> None:
        """只登记，不当成重复合并（用于接管理已存在的结果列表）。"""
        name = normalize_title(r.title)
        size = parse_size(r.size) or 0
        if r.infohash and r.infohash not in self._by_hash:
            self._by_hash[r.infohash] = r
        if name and name not in self._by_name:
            self._by_name[name] = r
        if size > 0:
            self._by_size.setdefault(_bucket(size), []).append((name, size, r))

    @staticmethod
    def _merge_into(keep: MagnetResult, dup: MagnetResult) -> None:
        extra = keep.extra
        extra["merged_count"] = int(extra.get("merged_count") or 1) + 1
        sites = extra.get("merged_sites")
        if not isinstance(sites, list):
            sites = [keep.site] if keep.site else []
            extra["merged_sites"] = sites
        if dup.site and dup.site not in sites:
            sites.append(dup.site)
        if dup.title and dup.title != keep.title:
            titles = extra.get("merged_titles")
            if not isinstance(titles, list):
                titles = []
                extra["merged_titles"] = titles
            if dup.title not in titles and len(titles) < 20:
                titles.append(dup.title)
        # 用重复项补全主条目缺的字段
        for attr in ("magnet", "infohash", "size", "date", "detail_url", "web_url", "source_url"):
            if not getattr(keep, attr, "") and getattr(dup, attr, ""):
                setattr(keep, attr, getattr(dup, attr))
        # 分散搜索时合并命中词
        for term in dup.extra.get("terms") or []:
            terms = extra.setdefault("terms", [])
            if term not in terms:
                terms.append(term)
