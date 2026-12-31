"""结果排序与搜索模式：名称相关度、大小、时间等字段的解析和排序。

搜索模式：
- normal  普通搜索：站点返回什么就显示什么
- exact   精准搜索：标题里必须连续出现整串关键词
- hit     命中关键字：按空格拆词，标题里每个词都要出现（顺序不限）
- scatter 分散搜索：按空格拆词，每个词单独向站点各搜一次，结果合并去重
"""
from __future__ import annotations

import math
import re
import time
import unicodedata
from datetime import datetime, timedelta
from typing import Iterable

from .models import MagnetResult

MODE_NORMAL = "normal"
MODE_EXACT = "exact"
MODE_HIT = "hit"
MODE_SCATTER = "scatter"

MODE_CHOICES: list[tuple[str, str]] = [
    (MODE_NORMAL, "普通搜索"),
    (MODE_EXACT, "精准搜索"),
    (MODE_HIT, "命中关键字"),
    (MODE_SCATTER, "分散搜索"),
]
MODE_KEYS = [m for m, _ in MODE_CHOICES]
MODE_LABELS = dict(MODE_CHOICES)

SORT_CHOICES: list[tuple[str, str]] = [
    ("relevance", "按相关度"),
    ("size", "按大小"),
    ("date", "按时间"),
    ("title", "按名称"),
    ("site", "按来源"),
]
SORT_KEYS = [k for k, _ in SORT_CHOICES]
SORT_LABELS = dict(SORT_CHOICES)
# 默认排序规则：第 1 优先相关度 + 第 2 优先大小，走综合加权评分（不硬分档）
DEFAULT_SORT_RULES: list[list] = [["relevance", True], ["size", True]]
RELEVANCE_BAND_WIDTH = 10
# 参与数值加权评分的条件；名称/来源属于文本条件，按字典序参与排序
NUMERIC_SORT_KEYS = ("relevance", "size", "date")
# 多条件权重分配：第 1 优先占大头（相关度第 1 时占 62%），大小等第 2 优先负责拉大文件压小文件
WEIGHT_PROFILES: dict[int, tuple[float, ...]] = {
    1: (1.0,),
    2: (0.62, 0.38),
    3: (0.52, 0.31, 0.17),
}


def rule_weights(count: int) -> list[float]:
    """按选中条件的个数返回各优先级的权重（和为 1）。"""
    if count <= 0:
        return []
    if count in WEIGHT_PROFILES:
        return list(WEIGHT_PROFILES[count])
    raw = [0.5 ** i for i in range(count)]
    total = sum(raw)
    return [w / total for w in raw]


def normalize(text: str) -> str:
    """全角转半角、小写、合并空白，用于匹配和打分。"""
    t = unicodedata.normalize("NFKC", text or "").lower()
    return re.sub(r"\s+", " ", t).strip()


def split_terms(keyword: str) -> list[str]:
    """按空白把关键词拆成若干词（去空、去重，保持原顺序）。"""
    out: list[str] = []
    for part in normalize(keyword).split(" "):
        if part and part not in out:
            out.append(part)
    return out


def mode_terms(mode: str, keyword: str) -> list[str]:
    """这种搜索模式实际要发给站点的关键词列表。"""
    kw = (keyword or "").strip()
    if not kw:
        return []
    if mode == MODE_SCATTER:
        terms = split_terms(kw)
        return terms or [kw]
    return [kw]


# --------------------------------------------------------------------------
# 相关度
# --------------------------------------------------------------------------
_COLLECTION_WORDS = ("合集", "全集", "系列", "打包", "合辑", "boxset")
_CLIP_WORDS = ("预告片", "预告", "花絮", "片花", "片段")
_CAM_WORDS = ("枪版", "抢先版", "抢先")


def relevance(title: str, keyword: str) -> float:
    """我们自己的相关度打分算法（0~100），不采用任何网站的默认顺序。

    打分构成：
    - 关键词覆盖率（最高 38 分）：空格拆出的词命中了几个
    - 整串连续命中（30 分）：标题里原样连着出现关键词
    - 出现位置（连续命中最高 20 分，分散命中最高 8 分）：越靠前越高
    - 独立词边界（10 分）：关键词后面紧跟空格/标点/结尾才加分；像「流浪地球2」「流浪地球前传」
      这种紧贴着后缀/续集数字的，说明是另一部片子，不拿这 10 分（续集数字额外再扣 4 分）
    - 多词顺序与紧凑度（最高 7 分）
    - 质量与内容扣分：大合集只轻扣 5 分（允许大合集凭体积拿高权重排前面）；预告/花絮扣 14 分、
      枪版/抢先版扣 14 分，避免低质小体积资源混进前面。
    标题恰好等于关键词时给满分 100；其余标题封顶 98，拉开正片、续集、合集之间的层次。
    """
    tokens = split_terms(keyword)
    if not tokens:
        return 0.0
    t = normalize(title)
    if not t:
        return 0.0
    phrase = " ".join(tokens)
    hit_tokens = [w for w in tokens if w in t]
    if not hit_tokens:
        return 0.0
    if t == phrase:
        return 100.0

    ratio = len(hit_tokens) / len(tokens)
    score = 38.0 * ratio  # 覆盖率 最高 38
    phrase_hit = phrase in t
    pos = t.find(phrase) if phrase_hit else min(t.find(w) for w in hit_tokens)

    if phrase_hit:
        score += 30.0
        score += 20.0 * max(0.0, 1.0 - pos / 30.0)
        end_idx = pos + len(phrase)
        next_ch = t[end_idx] if end_idx < len(t) else ""
        if not next_ch or not (next_ch.isalnum() or "\u4e00" <= next_ch <= "\u9fff"):
            score += 10.0  # 独立成词/成句
        elif next_ch.isdigit() and not phrase[-1:].isdigit():
            score -= 4.0  # 紧贴续集数字，如搜「流浪地球」出「流浪地球2」
    else:
        score += 8.0 * ratio * max(0.0, 1.0 - pos / 30.0)

    if len(tokens) > 1 and len(hit_tokens) == len(tokens):
        last = -1
        in_order = True
        first_pos = t.find(tokens[0])
        end_pos = first_pos
        for w in tokens:
            p = t.find(w, last + 1)
            if p < 0:
                in_order = False
                break
            last = p
            end_pos = max(end_pos, p + len(w))
        if in_order:
            score += 4.0  # 词序一致
            span = max(end_pos - first_pos, 1)
            tight = min(1.0, sum(len(w) for w in tokens) / span)
            score += 3.0 * tight  # 挨得越紧分越高

    if any(w in t for w in _COLLECTION_WORDS) and not any(w in phrase for w in _COLLECTION_WORDS):
        score -= 5.0
    if any(w in t for w in _CLIP_WORDS) and not any(w in phrase for w in _CLIP_WORDS):
        score -= 14.0
    if (any(w in t for w in _CAM_WORDS) or re.search(r"\b(?:cam|tc)\b", t)) and not any(
        w in phrase for w in _CAM_WORDS
    ):
        score -= 14.0
    return round(max(1.0, min(98.0, score)), 1)


def relevance_band(score: float, width: int = RELEVANCE_BAND_WIDTH) -> int:
    """把相关度按分数段分档：默认每 10% 一档，90~100 为最高档（含 100），80~90 次之。"""
    w = max(1, int(width or RELEVANCE_BAND_WIDTH))
    try:
        s = max(0.0, min(100.0, float(score)))
    except (TypeError, ValueError):
        s = 0.0
    if 100.0 % w == 0:
        s = min(s, 100.0 - 1e-6)  # 满分并入最高档（如 90~100），不单独成档
    return int(s // w)


def relevance_band_label(score: float, width: int = RELEVANCE_BAND_WIDTH) -> str:
    """返回分数所在档位的文字说明，例如「90%~100%」。"""
    w = max(1, int(width or RELEVANCE_BAND_WIDTH))
    b = relevance_band(score, w)
    lo = b * w
    hi = min(100, (b + 1) * w)
    return f"{lo}%~{hi}%"


def ensure_scores(results: Iterable[MagnetResult], keyword: str) -> None:
    """给每条结果写入相关度分数和命中词，存在 extra 里。"""
    tokens = split_terms(keyword)
    for r in results:
        r.extra["score"] = relevance(r.title, keyword)
        r.extra["hits"] = [w for w in tokens if w in normalize(r.title)]


def score_of(r: MagnetResult) -> float:
    try:
        return float(r.extra.get("score", 0.0))
    except (TypeError, ValueError):
        return 0.0


def hits_of(r: MagnetResult) -> list[str]:
    hits = r.extra.get("hits")
    return list(hits) if isinstance(hits, list) else []


# --------------------------------------------------------------------------
# 搜索模式过滤
# --------------------------------------------------------------------------
def matches_mode(title: str, keyword: str, mode: str) -> bool:
    """一条结果的标题是否满足该搜索模式。"""
    if mode == MODE_EXACT:
        phrase = " ".join(split_terms(keyword))
        return bool(phrase) and phrase in normalize(title)
    if mode == MODE_HIT:
        tokens = split_terms(keyword)
        t = normalize(title)
        return bool(tokens) and all(w in t for w in tokens)
    return True  # 普通、分散不做本地过滤


def filter_by_mode(
    results: list[MagnetResult], keyword: str, mode: str
) -> tuple[list[MagnetResult], int]:
    """按搜索模式过滤，返回 (保留的结果, 被过滤掉的条数)。"""
    if mode not in (MODE_EXACT, MODE_HIT):
        return list(results), 0
    kept = [r for r in results if matches_mode(r.title, keyword, mode)]
    return kept, len(results) - len(kept)


# --------------------------------------------------------------------------
# 大小解析
# --------------------------------------------------------------------------
_SIZE_UNITS = {
    "b": 1,
    "k": 1024,
    "m": 1024 ** 2,
    "g": 1024 ** 3,
    "t": 1024 ** 4,
}
_SIZE_WITH_B_RE = re.compile(r"(\d[\d.,]*)\s*(t|g|m|k)?\s*i?b\b", re.I)
_SIZE_SHORT_RE = re.compile(r"(\d+(?:\.\d+)?)\s*(t|g|m|k)\b", re.I)


def _parse_number(token: str) -> float:
    t = token.strip()
    if "," in t and "." in t:
        t = t.replace(",", "")
    elif "," in t:
        # 1,024 是千分位；1,5 这种才当小数点
        t = t.replace(",", "") if re.fullmatch(r"\d{1,3}(?:,\d{3})+", t) else t.replace(",", ".")
    return float(t)


def parse_size(text: str) -> int | None:
    """把 '1.2 GB'、'800MB'、'1,024 KB' 这类文本换算成字节数，认不出返回 None。"""
    s = normalize(text)
    if not s:
        return None
    m = _SIZE_WITH_B_RE.search(s)
    if m:
        try:
            num = _parse_number(m.group(1))
        except ValueError:
            return None
        unit = (m.group(2) or "b").lower()
        return int(num * _SIZE_UNITS[unit])
    m = _SIZE_SHORT_RE.search(s)
    if m:
        try:
            return int(float(m.group(1)) * _SIZE_UNITS[m.group(2).lower()])
        except ValueError:
            return None
    if re.fullmatch(r"\d+", s):
        return int(s)
    return None


def format_size_text(text: str) -> str:
    """把接口返回的纯字节数显示成 KB/MB/GB/TB；已有单位的文本原样返回。"""
    s = (text or "").strip()
    if not re.fullmatch(r"\d{5,}", s):
        return s
    value = float(s)
    units = ("B", "KB", "MB", "GB", "TB")
    idx = 0
    while value >= 1024 and idx < len(units) - 1:
        value /= 1024
        idx += 1
    if idx == 0:
        return s
    num = f"{value:.2f}".rstrip("0").rstrip(".")
    return f"{num} {units[idx]}"


# --------------------------------------------------------------------------
# 时间解析
# --------------------------------------------------------------------------
_DT_RE = re.compile(
    r"(?P<y>\d{4})\s*[-/.年]\s*(?P<m>\d{1,2})\s*[-/.月]\s*(?P<d>\d{1,2})\s*日?"
    r"(?:\s+|T)(?P<H>\d{1,2}):(?P<M>\d{2})(?::(?P<S>\d{2}))?"
)
_DATE_RE = re.compile(r"(?P<y>\d{4})\s*[-/.年]\s*(?P<m>\d{1,2})\s*[-/.月]\s*(?P<d>\d{1,2})")
_MD_DT_RE = re.compile(
    r"(?<!\d)(?P<m>\d{1,2})\s*[-/.月]\s*(?P<d>\d{1,2})\s*日?"
    r"(?:\s+(?P<H>\d{1,2}):(?P<M>\d{2})(?::(?P<S>\d{2}))?)?"
)
_RELATIVE_RE = re.compile(r"(\d+)\s*(秒|分钟|分|小时|天|周|个月|月|年)\s*前")


def _to_ts(y: int, m: int, d: int, H: int = 0, M: int = 0, S: int = 0) -> float | None:
    try:
        return datetime(y, m, d, H, M, S).timestamp()
    except ValueError:
        return None


def parse_date(text: str, now: float | None = None) -> float | None:
    """把各种写法的日期/时间换算成时间戳，认不出返回 None。

    支持 2024-05-01、2024/5/1 12:30、2024年5月1日、05-01、3天前、昨天、今天、时间戳。
    """
    s = normalize(text)
    if not s:
        return None
    ref_ts = now if now is not None else time.time()
    ref = datetime.fromtimestamp(ref_ts)

    if s in ("刚刚", "刚才", "just now"):
        return ref_ts
    if s in ("今天", "today"):
        return ref.replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
    if s in ("昨天", "yesterday"):
        d = ref - timedelta(days=1)
        return d.replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
    if s == "前天":
        d = ref - timedelta(days=2)
        return d.replace(hour=0, minute=0, second=0, microsecond=0).timestamp()

    m = _RELATIVE_RE.search(s)
    if m:
        n = int(m.group(1))
        unit = m.group(2)
        seconds = {
            "秒": 1,
            "分钟": 60,
            "分": 60,
            "小时": 3600,
            "天": 86400,
            "周": 7 * 86400,
            "个月": 30 * 86400,
            "月": 30 * 86400,
            "年": 365 * 86400,
        }[unit]
        return (ref - timedelta(seconds=n * seconds)).timestamp()

    # 纯数字时间戳（10 位秒 / 13 位毫秒）
    if re.fullmatch(r"\d{10}", s):
        return float(int(s))
    if re.fullmatch(r"\d{13}", s):
        return int(s) / 1000.0

    for pat in (_DT_RE, _DATE_RE):
        m = pat.search(s)
        if not m:
            continue
        gd = m.groupdict()
        ts = _to_ts(
            int(gd["y"]),
            int(gd["m"]),
            int(gd["d"]),
            int(gd.get("H") or 0),
            int(gd.get("M") or 0),
            int(gd.get("S") or 0),
        )
        if ts is not None:
            return ts

    m = _MD_DT_RE.search(s)
    if m:
        gd = m.groupdict()
        ts = _to_ts(
            ref.year,
            int(gd["m"]),
            int(gd["d"]),
            int(gd.get("H") or 0),
            int(gd.get("M") or 0),
            int(gd.get("S") or 0),
        )
        if ts is not None:
            # 没写年份的日期通常都是过去的，如果算出来跑到明年就退回上一年
            if ts > ref_ts + 86400:
                ts = _to_ts(
                    ref.year - 1,
                    int(gd["m"]),
                    int(gd["d"]),
                    int(gd.get("H") or 0),
                    int(gd.get("M") or 0),
                    int(gd.get("S") or 0),
                )
            return ts
    return None


# --------------------------------------------------------------------------
# 文件格式
# --------------------------------------------------------------------------
# 只认常见扩展名，避免把标题里的「.1080p」「v2.0」当成格式
_KNOWN_FORMATS = {
    # 视频
    "mkv", "mp4", "avi", "wmv", "mov", "flv", "rmvb", "rm", "m4v", "ts", "m2ts",
    "mpg", "mpeg", "webm", "vob", "3gp", "f4v", "mts", "dat",
    # 压缩包 / 镜像
    "zip", "rar", "7z", "tar", "gz", "bz2", "xz", "iso", "img", "mdf", "nrg", "bin",
    # 文档 / 电子书
    "pdf", "epub", "mobi", "azw3", "txt", "doc", "docx", "xls", "xlsx", "ppt", "pptx", "chm",
    # 音频
    "mp3", "flac", "wav", "ape", "aac", "m4a", "ogg", "wma",
    # 其它
    "exe", "msi", "apk", "dmg", "pkg", "torrent",
}
# 扩展名后面只能是结尾、空白或右括号；像「.AAC-国语」这种是编码标记，不算格式
_EXT_RE = re.compile(r"\.([A-Za-z0-9]{2,5})(?=$|[\s\]\)】）])")


def file_format(title: str) -> str:
    """从标题/文件名后缀猜文件格式，返回大写扩展名（MKV、MP4…），认不出返回空串。"""
    text = (title or "").strip()
    if not text:
        return ""
    hits: list[str] = []
    for m in _EXT_RE.finditer(text):
        ext = m.group(1).lower()
        if ext in _KNOWN_FORMATS:
            hits.append(ext.upper())
    return hits[-1] if hits else ""


# --------------------------------------------------------------------------
# 排序
# --------------------------------------------------------------------------
def sort_results(
    results: list[MagnetResult], key: str = "relevance", desc: bool = True, keyword: str = ""
) -> list[MagnetResult]:
    """按指定字段排序，认不出大小/时间的条目始终排在最后。"""
    items = list(results)
    if key == "default":
        return items
    if key == "relevance" and keyword:
        ensure_scores(items, keyword)

    def known_value(r: MagnetResult):
        if key == "relevance":
            return score_of(r)
        if key == "size":
            return parse_size(r.size)
        if key == "date":
            return parse_date(r.date)
        if key == "title":
            return normalize(r.title)
        if key == "site":
            return normalize(r.site)
        return None

    known: list[tuple[object, int, MagnetResult]] = []
    unknown: list[MagnetResult] = []
    for idx, r in enumerate(items):
        v = known_value(r)
        if v is None or v == "":
            unknown.append(r)
        else:
            known.append((v, idx, r))
    # 值相同的时候保持原有先后顺序（Python 排序是稳定的）
    known.sort(key=lambda t: t[0], reverse=bool(desc))
    return [t[2] for t in known] + unknown


def _percentile_map(values: list[float]) -> dict[float, float]:
    """一组数值 -> 各自在分布里的百分位（0~1，相同值同分；只有一个值时取 0.5 中性值）。"""
    uniq = sorted(set(values))
    n = len(uniq)
    if n <= 1:
        return {uniq[0]: 0.5} if uniq else {}
    return {v: i / (n - 1) for i, v in enumerate(uniq)}


def _factor_goodness(
    key: str, items: list[MagnetResult], desc: bool
) -> tuple[list[float], list[bool]]:
    """把某个排序字段折算成 0~1 的「偏好分」（越大越该排前面）及「是否有有效值」列表。

    大小按当前这批结果的整体分布动态计算：
    - 对数归一化（0.55）：让 GB 和 TB、MB 之间的差距平滑可比，不被单个超大文件拉爆刻度；
    - 分布百分位（0.45）：看这一批里比它小的占多少比例，自动适应这批整体偏大还是偏小；
    - 强下压曲线（^2.2）+ 小体积折扣：几十 MB、一两百 MB 这类小文件大小得分几乎归零（300MB 以下再乘 0.35），
      直接沉到后面；GB 级大文件和超大合集拿到高分，大合集可以排在前面。
    """
    n = len(items)
    if key == "relevance":
        # 幂次曲线 1.5：高相关（90~100%）保持高分且彼此差距温和，中低相关（<70%）衰减更快，
        # 保证相关度始终是主导，大小主要用来在高相关层里把大文件往前推、小文件往后压。
        vals = [(max(0.0, min(100.0, score_of(r))) / 100.0) ** 1.5 for r in items]
        good = vals if desc else [1.0 - v for v in vals]
        return good, [True] * n

    if key == "size":
        raw = [parse_size(r.size) for r in items]
        valid = [v is not None for v in raw]
        known = [float(max(v, 1)) for v in raw if v is not None]
        if not known:
            return [0.0] * n, valid
        lo, hi = math.log(min(known)), math.log(max(known))
        pct = _percentile_map(known)
        good: list[float] = []
        for v in raw:
            if v is None:
                good.append(0.0)
                continue
            fv = float(max(v, 1))
            log_norm = (math.log(fv) - lo) / (hi - lo) if hi > lo else 0.5
            base = 0.55 * log_norm + 0.45 * pct[fv]
            if desc:
                g = base ** 2.2
                if fv < 300 * 1024 ** 2:      # 300MB 以下再降权
                    g *= 0.35
                elif fv < 800 * 1024 ** 2:    # 800MB 以下轻度降权
                    g *= 0.75
            else:
                g = (1.0 - base) ** 2.2
            good.append(g)
        return good, valid

    if key == "date":
        raw_d = [parse_date(r.date) for r in items]
        valid_d = [v is not None for v in raw_d]
        known_d = [float(v) for v in raw_d if v is not None]
        if not known_d:
            return [0.0] * n, valid_d
        lo, hi = min(known_d), max(known_d)
        pct_d = _percentile_map(known_d)
        good_d: list[float] = []
        for v in raw_d:
            if v is None:
                good_d.append(0.0)
                continue
            fv = float(v)
            lin = (fv - lo) / (hi - lo) if hi > lo else 0.5
            base = 0.5 * lin + 0.5 * pct_d[fv]
            good_d.append(base if desc else 1.0 - base)
        return good_d, valid_d

    return [0.0] * n, [True] * n


def sort_results_multi(
    results: list[MagnetResult],
    rules: list | None,
    keyword: str = "",
    band_width: int = 0,
    weighted: bool = True,
) -> list[MagnetResult]:
    """多条件排序：weighted=True 走综合加权评权，weighted=False 按所选字段值直接排。

    - weighted=False（关闭评权）：不做权重折算、不压小文件，严格按第 1 优先字段的实际值排，
      值相同的再按第 2、第 3 优先字段排（大小按字节数、时间按日期、相关度按分数、名称按字符）。
    - weighted=True 且多个数值条件（相关度 / 大小 / 时间）一起选时，按优先级分配权重：
      2 个条件为 62% + 38%，3 个条件为 52% + 31% + 17%。
      例如「相关度 + 大小」：相关度 62% 占大头，大小 38% 按本批分布折算并强力下压小文件——
      几十 MB~一两百 MB 的小文件权重降到很低沉底，大文件和大合集可以集中排在前面。
    - 单条件或含名称/来源条件时，按字段精确值依次排（同样不硬分档）。
    - 决胜永远用自己的算法（精确相关度 → 大小 → 时间），绝不退回网站默认顺序。
    """
    items = list(results)
    if keyword:
        ensure_scores(items, keyword)
    valid: list[tuple[str, bool]] = []
    seen: set[str] = set()
    for rule in rules or []:
        try:
            key, desc = str(rule[0]), bool(rule[1])
        except (TypeError, IndexError, KeyError):
            continue
        if key in SORT_KEYS and key != "default" and key not in seen:
            seen.add(key)
            valid.append((key, desc))
    if not weighted:
        # 关闭评权：清除旧的加权分标记，只做所选字段的精确值多轮稳定排序
        for r in items:
            for k in ("rank_score", "rank_weight_desc", "rank_detail"):
                r.extra.pop(k, None)
        for key, desc in reversed(valid):
            items = sort_results(items, key, desc, keyword)
        return items

    if not valid:
        valid = [("relevance", True)]  # 开启评权时不退回网站默认顺序

    numeric_rules = [r for r in valid if r[0] in NUMERIC_SORT_KEYS]
    use_weighted = len(numeric_rules) == len(valid) and len(valid) >= 2

    if use_weighted:
        weights = rule_weights(len(valid))
        n = len(items)
        short_label = {"relevance": "相关度", "size": "大小", "date": "时间"}
        factor_data = [_factor_goodness(key, items, desc) for key, desc in valid]

        totals = [0.0] * n
        complete = [True] * n
        for col_idx, ((key, _desc), w) in enumerate(zip(valid, weights)):
            good, ok = factor_data[col_idx]
            for i in range(n):
                totals[i] += w * good[i]
                if not ok[i]:
                    complete[i] = False  # 缺大小/时间的条目统一沉底，不混进大文件前面

        weight_desc = " + ".join(
            f"{short_label.get(key, key)}{w * 100:.0f}%" for (key, _), w in zip(valid, weights)
        )
        rel_desc = next((d for k, d in valid if k == "relevance"), True)
        # 预解析决胜字段，避免排序比较时重复跑正则解析
        tie_rows = []
        for i, r in enumerate(items):
            ts = parse_date(r.date) or 0.0
            sz = parse_size(r.size) or 0
            rel = score_of(r)
            tie_rows.append((
                not complete[i],            # False(字段齐全) 排在 True(缺值) 前面
                -totals[i],                 # 综合加权分高的在前
                -rel if rel_desc else rel,  # 同分再比精确相关度
                -sz,                        # 再比文件大小
                -ts,                        # 再比时间新旧
                normalize(r.title),         # 最后按名称，绝不退回网站默认顺序
            ))

        indexed = sorted(range(n), key=lambda i: tie_rows[i])
        ordered: list[MagnetResult] = []
        for i in indexed:
            r = items[i]
            detail_parts = []
            for col_idx, (key, _desc) in enumerate(valid):
                good = factor_data[col_idx][0][i]
                contrib = weights[col_idx] * good * 100.0
                detail_parts.append(f"{short_label.get(key, key)} {contrib:.1f}")
            r.extra["rank_score"] = round(totals[i] * 100.0, 1)
            r.extra["rank_weight_desc"] = weight_desc
            r.extra["rank_detail"] = " + ".join(detail_parts)
            ordered.append(r)
        return ordered

    # 单条件或含文本条件：按字段精确值多轮稳定排序（不做分数段硬切）
    in_rules = {k for k, _ in valid}
    tie_breakers = [
        (k, d)
        for k, d in (("date", True), ("size", True), ("relevance", True))
        if k not in in_rules
    ]
    for key, desc in tie_breakers:
        items = sort_results(items, key, desc, keyword)
    for key, desc in reversed(valid):
        items = sort_results(items, key, desc, keyword)
    for r in items:
        r.extra.pop("rank_score", None)
        r.extra.pop("rank_detail", None)
        r.extra.pop("rank_weight_desc", None)
    return items


def default_desc(key: str) -> bool:
    """各排序字段的默认方向：名称升序，其余降序。"""
    return key != "title"
