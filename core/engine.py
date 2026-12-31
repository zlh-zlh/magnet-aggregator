"""聚合搜索引擎：并发抓取所有启用站点的全部页，实时回调结果，可合并或保留原站条目。"""
from __future__ import annotations

import re
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from typing import Callable
from urllib.parse import unquote

from .fetcher import Fetcher
from .logger import get_logger
from .ranking import format_size_text
from .models import MagnetResult, SiteConfig, extract_magnet, infohash_of
from .parser import (
    ParseError,
    build_search_url,
    detect_total_pages,
    expand_obfuscated_html,
    has_keyword_placeholder,
    parse_results,
    render_template,
)
from .storage import AppSettings

log = get_logger("engine")

# 翻页安全上限：即使原站不给总页数，也不会无限翻下去
HARD_PAGE_LIMIT = 200


@dataclass
class SiteSearchOutcome:
    """单个站点一次的搜索结局。"""

    site: str
    ok: bool
    results: list[MagnetResult] = field(default_factory=list)
    error: str = ""
    elapsed: float = 0.0
    url: str = ""
    pages: int = 0  # 实际抓取页数
    total_pages: int = 0  # 原站显示的总页数，0 表示原站未给出


def dedupe_results(outcomes: list[SiteSearchOutcome]) -> list[MagnetResult]:
    """智能合并重复（info hash 相同 / 同名 / 名字相近且大小相当），保留先出现的那个。"""
    from .dedupe import ResultMerger

    merger = ResultMerger()
    merged: list[MagnetResult] = []
    for oc in outcomes:
        for r in oc.results:
            if merger.add(r) is None:
                merged.append(r)
    return merged


def result_key(r: MagnetResult) -> str:
    """结果的去重键：优先 info hash，没有时退回标题+大小。"""
    return r.infohash or ("t:" + r.title.strip().lower() + "|" + r.size.strip())


def _clean_title(text: str) -> str:
    """部分 JSON 接口的标题是 URL 编码过的，按原站页面显示的那样解回来。"""
    text = (text or "").strip()
    if "%" in text and re.search(r"%(?:[0-9A-Fa-f]{2}){2,}", text):
        try:
            decoded = unquote(text)
            if decoded and "\ufffd" not in decoded:
                return decoded
        except Exception:
            pass
    return text


def _page_signature(results: list[MagnetResult]) -> tuple[str, ...]:
    """用该页的标题+大小做指纹，用来发现「分页参数无效，一直返回同一页」。"""
    return tuple((r.title.strip(), r.size.strip()) for r in results)


def _has_page_placeholder(site: SiteConfig) -> bool:
    return "{page}" in (site.search_url or "") or "{page}" in (site.post_body or "")


class SearchEngine:
    """一次 search() = 把所有启用站点的全部页并发抓完，按页回调给调用方。"""

    def __init__(self, settings: AppSettings | None = None, fetcher: Fetcher | None = None) -> None:
        self.settings = settings or AppSettings()
        self.fetcher = fetcher or Fetcher(self.settings)

    # ---------- 单页 ----------
    def _request_page(self, site: SiteConfig, keyword: str, page: int = 1) -> tuple[SiteSearchOutcome, int]:
        """请求并解析一页，返回 (结局, 原站总页数)，不做详情页磁力补全。"""
        t0 = time.perf_counter()

        def elapsed() -> float:
            return round(time.perf_counter() - t0, 2)

        post_body = (site.post_body or "").strip()
        try:
            if post_body:
                # 关键词写在请求体里时，地址可以不含占位符（如站内搜索接口）
                url = render_template(site.search_url, keyword, page) if site.search_url.strip() else ""
                if not url:
                    raise ValueError("该站点没有填写接口地址")
                if not has_keyword_placeholder(post_body):
                    raise ValueError("请求体里缺少 {keyword} 占位符")
                is_json = post_body.lstrip().startswith("{")
                body = render_template(post_body, keyword, page, json_escape=is_json)
            else:
                url = build_search_url(site.search_url, keyword, page)
                body = ""
        except ValueError as e:
            log.warning("站点「%s」配置有误：%s", site.name, e)
            return SiteSearchOutcome(site.name, False, [], str(e)), 0

        req_headers = dict(site.headers)
        if body:
            req_headers.setdefault(
                "Content-Type",
                "application/json" if post_body.lstrip().startswith("{")
                else "application/x-www-form-urlencoded",
            )
        log.info("请求站点「%s」第 %d 页%s：%s", site.name, page, "（POST）" if body else "", unquote(url))
        res = self.fetcher.fetch(
            url,
            headers=req_headers,
            timeout=site.timeout or None,
            encoding=site.encoding,
            method="POST" if body else site.method,
            data=body.encode("utf-8") if body else None,
            verify=site.verify_ssl,
        )
        if not res.ok:
            log.warning("站点「%s」第 %d 页请求失败：%s（%s）", site.name, page, res.error, unquote(url))
            return SiteSearchOutcome(site.name, False, [], res.error, elapsed(), url), 0

        base = site.base_url or res.final_url or url
        try:
            rows = parse_results(res.text, site.parse, base)
        except ParseError as e:
            log.warning("站点「%s」解析规则有误：%s", site.name, e)
            return SiteSearchOutcome(site.name, False, [], str(e), elapsed(), url), 0

        total_pages = detect_total_pages(res.text)

        # 原站浏览页（没有单条详情页的站用它打开原站搜索结果页）
        web_template = (site.web_url or "").strip()
        web_url = render_template(web_template, keyword, page) if web_template else ""

        results = [
            MagnetResult(
                title=_clean_title(row["title"]),
                magnet=row["magnet"],
                size=format_size_text(row["size"]),
                date=row["date"],
                site=site.name,
                detail_url=row["detail"],
                web_url=web_url,
                source_url=url,
                extra={"file_count": row["file_count"]} if row.get("file_count") else {},
            )
            for row in rows
        ]
        hint = "" if results else "页面能打开，但没解析出结果，请检查解析规则"
        if results:
            log.info(
                "站点「%s」第 %d 页解析出 %d 条结果%s，耗时 %.2fs",
                site.name, page, len(results),
                f"（原站共 {total_pages} 页）" if total_pages else "",
                elapsed(),
            )
        else:
            log.warning("站点「%s」第 %d 页%s（%s，%d 字节）", site.name, page, hint, unquote(url), len(res.text))
        return SiteSearchOutcome(site.name, True, results, hint, elapsed(), url), total_pages

    def search_site(self, site: SiteConfig, keyword: str, page: int = 1) -> SiteSearchOutcome:
        """只抓一页（站点测试、简单调用用）。"""
        oc, _ = self._request_page(site, keyword, page)
        if site.follow_detail and oc.ok and oc.results:
            self._fill_detail_magnets(oc.results, site)
        return oc

    def check_site(self, site: SiteConfig, keyword: str = "1080p") -> SiteSearchOutcome:
        """健康检测：只请求第 1 页，不进详情页，看站点能不能返回结果。"""
        oc, _ = self._request_page(site, keyword, 1)
        return oc

    # ---------- 单站多页 ----------
    def search_site_pages(
        self,
        site: SiteConfig,
        keyword: str,
        max_pages: int | None = None,
        on_page: Callable[[SiteSearchOutcome], None] | None = None,
        should_stop: Callable[[], bool] | None = None,
    ) -> SiteSearchOutcome:
        """按原站分页一直翻到尾页；空页、重复页或达到上限时停止。

        每抓完一页就调用 on_page(page_outcome)，让界面边搜边显示。
        """
        t0 = time.perf_counter()
        limit = max_pages if (max_pages and max_pages > 0) else self.settings.max_pages
        limit = min(HARD_PAGE_LIMIT, max(1, int(limit) if limit and limit > 0 else HARD_PAGE_LIMIT))
        if not _has_page_placeholder(site):
            log.info("站点「%s」的搜索地址/请求体没有 {page} 占位符，只抓第 1 页", site.name)
            limit = 1

        all_results: list[MagnetResult] = []
        seen_sigs: set[tuple[str, ...]] = set()
        total_pages = 0
        ok_any = False
        errors: list[str] = []
        last_url = ""
        pages = 0

        for page in range(1, limit + 1):
            if should_stop and should_stop():
                log.info("站点「%s」收到停止指令，在第 %d 页前中止", site.name, page)
                break
            oc, detected = self._request_page(site, keyword, page)
            last_url = oc.url or last_url
            if detected:
                total_pages = max(total_pages, detected)
            if not oc.ok:
                if page == 1:
                    return SiteSearchOutcome(
                        site.name, False, [], oc.error, round(time.perf_counter() - t0, 2), last_url,
                        0, total_pages,
                    )
                errors.append(f"第 {page} 页：{oc.error}")
                break
            ok_any = True
            if not oc.results:
                if page == 1:
                    errors.append(oc.error or "第 1 页没有解析出结果")
                else:
                    log.info("站点「%s」第 %d 页无结果，停止翻页", site.name, page)
                break
            sig = _page_signature(oc.results)
            if sig in seen_sigs:
                log.warning("站点「%s」第 %d 页与前面重复，判定分页无效或已到尾页", site.name, page)
                break
            seen_sigs.add(sig)
            pages = page

            if site.follow_detail:
                self._fill_detail_magnets(oc.results, site)

            page_oc = SiteSearchOutcome(
                site.name, True, oc.results, "", oc.elapsed, oc.url, page, total_pages,
            )
            if on_page:
                try:
                    on_page(page_oc)
                except Exception:
                    log.exception("站点「%s」第 %d 页回调异常", site.name, page)
            all_results.extend(oc.results)

            if total_pages and page >= total_pages:
                log.info("站点「%s」已抓完原站全部 %d 页", site.name, total_pages)
                break
            if page >= limit:
                log.info("站点「%s」达到本次页数上限 %d 页", site.name, limit)
                break

        error = "；".join(errors)
        if not all_results and not error:
            error = "没有解析出结果"
        return SiteSearchOutcome(
            site.name, ok_any and bool(all_results), all_results, error,
            round(time.perf_counter() - t0, 2), last_url, pages, total_pages,
        )

    def _fill_detail_magnets(self, results: list[MagnetResult], site: SiteConfig, limit: int | None = None) -> None:
        """列表页没有磁力链接时，进详情页找。默认补全该页全部条目。"""
        pending = [
            r for r in results
            if not r.magnet and r.detail_url and not r.detail_url.lower().startswith("magnet:")
        ]
        if limit is not None:
            pending = pending[:limit]
        if not pending:
            return
        workers = min(8, len(pending))
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futures = {pool.submit(self._detail_magnet, r.detail_url, site): r for r in pending}
            for fut in as_completed(futures):
                r = futures[fut]
                try:
                    magnet = fut.result()
                except Exception:
                    magnet = ""
                if magnet:
                    r.magnet = magnet
                    r.infohash = infohash_of(magnet)

    def search_terms_site(
        self,
        site: SiteConfig,
        terms: list[str],
        page: int = 1,
        max_pages: int | None = None,
        on_page: Callable[[SiteSearchOutcome], None] | None = None,
        should_stop: Callable[[], bool] | None = None,
    ) -> SiteSearchOutcome:
        """分散搜索：对同一个站点按词逐个搜索（每个词都翻页），站内合并并记录命中词。"""
        terms = [t for t in (terms or []) if t.strip()]
        if not terms:
            return SiteSearchOutcome(site.name, False, [], "没有可用的搜索词")
        if len(terms) == 1:
            return self.search_site_pages(site, terms[0], max_pages=max_pages, on_page=on_page)
        t0 = time.perf_counter()
        merged: list[MagnetResult] = []
        index: dict[str, MagnetResult] = {}
        ok_any = False
        errors: list[str] = []
        last_url = ""
        pages = 0
        total_pages = 0
        for term in terms:
            if should_stop and should_stop():
                break
            def _capture(oc: SiteSearchOutcome, _term: str = term) -> None:
                for r in oc.results:
                    r.extra.setdefault("terms", [])
                    if _term not in r.extra["terms"]:
                        r.extra["terms"].append(_term)
                if on_page:
                    on_page(oc)

            oc = self.search_site_pages(
                site, term, max_pages=max_pages, on_page=_capture, should_stop=should_stop,
            )
            last_url = oc.url or last_url
            pages += oc.pages
            total_pages = max(total_pages, oc.total_pages)
            if oc.ok:
                ok_any = True
            elif oc.error:
                errors.append(f"{term}：{oc.error}")
            for r in oc.results:
                key = result_key(r)
                if key in index:
                    hit = index[key]
                    for t in r.extra.get("terms", []):
                        if t not in hit.extra.setdefault("terms", []):
                            hit.extra["terms"].append(t)
                    continue
                index[key] = r
                merged.append(r)
        elapsed = round(time.perf_counter() - t0, 2)
        if ok_any:
            log.info(
                "站点「%s」分散搜索 %d 个词、共 %d 页后合并得 %d 条，耗时 %.2fs",
                site.name, len(terms), pages, len(merged), elapsed,
            )
            return SiteSearchOutcome(
                site.name, True, merged, "" if merged else "没有解析出结果",
                elapsed, last_url, pages, total_pages,
            )
        return SiteSearchOutcome(
            site.name, False, [], "；".join(errors) or "全部请求失败", elapsed, last_url, pages, total_pages,
        )

    def _detail_magnet(self, url: str, site: SiteConfig) -> str:
        res = self.fetcher.fetch(
            url, headers=site.headers, timeout=site.timeout or None, encoding=site.encoding,
            verify=site.verify_ssl,
        )
        return extract_magnet(expand_obfuscated_html(res.text)) if res.ok else ""

    # ---------- 聚合 ----------
    def search(
        self,
        keyword: str,
        sites: list[SiteConfig],
        on_site_start: Callable[[str], None] | None = None,
        on_site_done: Callable[[SiteSearchOutcome], None] | None = None,
        terms: list[str] | None = None,
        max_pages: int | None = None,
        on_page_done: Callable[[SiteSearchOutcome], None] | None = None,
        should_stop: Callable[[], bool] | None = None,
    ) -> list[SiteSearchOutcome]:
        """并发搜索所有启用站点的全部页。回调在调用线程（通常是工作线程）里触发。

        terms 非空且多于一个时启用分散搜索：每个站点对每个词各搜一遍再合并。
        on_page_done 每抓完一页触发一次，用于界面实时追加结果。
        """
        keyword = (keyword or "").strip()
        targets = [s for s in sites if s.enabled]
        if not keyword or not targets:
            return []
        multi = [t.strip() for t in (terms or []) if t.strip()]
        if len(multi) > 1:
            log.info(
                "开始聚合搜索（分散）：「%s」拆成 %d 个词（%s），启用站点 %d 个，每站最多 %s 页",
                keyword, len(multi), "、".join(multi), len(targets), max_pages or self.settings.max_pages or "按原站",
            )
        else:
            multi = []
            log.info(
                "开始聚合搜索：「%s」，启用站点 %d 个（%s），每站最多 %s 页",
                keyword, len(targets), "、".join(s.name for s in targets),
                max_pages or self.settings.max_pages or "按原站",
            )
        outcomes: list[SiteSearchOutcome | None] = [None] * len(targets)
        workers = max(1, min(self.settings.max_workers, len(targets)))
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futures = {}
            for idx, site in enumerate(targets):
                if on_site_start:
                    on_site_start(site.name)
                if multi:
                    futures[pool.submit(
                        self.search_terms_site, site, multi, max_pages=max_pages,
                        on_page=on_page_done, should_stop=should_stop,
                    )] = idx
                else:
                    futures[pool.submit(
                        self.search_site_pages, site, keyword, max_pages=max_pages,
                        on_page=on_page_done, should_stop=should_stop,
                    )] = idx
            for fut in as_completed(futures):
                idx = futures[fut]
                try:
                    outcome = fut.result()
                except Exception as e:  # 单站内部错误不影响其它站
                    log.exception("站点「%s」内部异常", targets[idx].name)
                    outcome = SiteSearchOutcome(targets[idx].name, False, [], f"内部错误：{e}")
                outcomes[idx] = outcome
                if on_site_done:
                    on_site_done(outcome)
        done = [o for o in outcomes if o is not None]
        total = sum(len(o.results) for o in done)
        page_count = sum(o.pages for o in done)
        failed = [o.site for o in done if not o.ok]
        log.info(
            "聚合搜索结束：「%s」，共 %d 条（%d 页，去重前），失败站点 %d 个%s",
            keyword, total, page_count, len(failed), ("：" + "、".join(failed)) if failed else "",
        )
        return done
