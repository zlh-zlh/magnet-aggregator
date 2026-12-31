"""后台线程：聚合搜索、单站测试、站点探测。"""
from __future__ import annotations

from PySide6.QtCore import QThread, Signal

from core.engine import SearchEngine, SiteSearchOutcome
from core.fetcher import Fetcher
from core.logger import get_logger
from core.models import SiteConfig
from core.probe import ProbeResult, probe_site

log = get_logger("ui")


class SearchWorker(QThread):
    """在后台线程里跑一次聚合搜索，结果通过信号回主线程。"""

    site_started = Signal(str)
    page_done = Signal(object)  # SiteSearchOutcome（每一页）
    site_done = Signal(object)  # SiteSearchOutcome（每个站点全部页）
    all_done = Signal(list)  # list[SiteSearchOutcome]
    failed = Signal(str)

    def __init__(
        self,
        engine: SearchEngine,
        keyword: str,
        sites: list[SiteConfig],
        parent=None,
        terms: list[str] | None = None,
        max_pages: int | None = None,
    ) -> None:
        super().__init__(parent)
        self.engine = engine
        self.keyword = keyword
        self.sites = sites
        self.terms = terms or []
        self.max_pages = max_pages
        self._cancelled = False

    def cancel(self) -> None:
        """请求中止翻页（当前页请求完成后停下，已抓到的结果保留）。"""
        self._cancelled = True

    def run(self) -> None:  # noqa: D401
        try:
            outcomes = self.engine.search(
                self.keyword,
                self.sites,
                on_site_start=lambda name: self.site_started.emit(name),
                on_page_done=lambda oc: self.page_done.emit(oc),
                on_site_done=lambda oc: self.site_done.emit(oc),
                terms=self.terms or None,
                max_pages=self.max_pages,
                should_stop=lambda: self._cancelled,
            )
            self.all_done.emit(outcomes)
        except Exception as e:
            log.exception("聚合搜索线程异常")
            self.failed.emit(str(e))


class ProxyTestWorker(QThread):
    """在设置里测试代理是否可用。"""

    done = Signal(bool, str)

    def __init__(self, proxy: str, parent=None) -> None:
        super().__init__(parent)
        self.proxy = proxy

    def run(self) -> None:
        from core.proxy import check_proxy

        try:
            ok, msg = check_proxy(self.proxy)
        except Exception as e:  # noqa: BLE001
            log.exception("测试代理异常")
            ok, msg = False, f"测试出错：{e}"
        self.done.emit(ok, msg)


class PreviewWorker(QThread):
    """磁力预览：先取元数据，再逐张下载截图，拿到一张就通知界面显示。"""

    meta_ready = Signal(object)  # PreviewInfo
    image_ready = Signal(bytes)

    def __init__(self, magnet: str, proxy: str = "", parent=None) -> None:
        super().__init__(parent)
        self.magnet = magnet
        self.proxy = proxy
        self._stop = False

    def stop(self) -> None:
        self._stop = True

    def run(self) -> None:
        from core.preview import PreviewInfo, download_image, fetch_preview

        try:
            info = fetch_preview(self.magnet, proxy=self.proxy)
        except Exception as e:  # noqa: BLE001
            log.exception("磁力预览异常")
            info = PreviewInfo(False, error=f"预览出错：{e}")
        self.meta_ready.emit(info)
        if not info.ok or self._stop:
            return
        for url in info.screenshots[:8]:
            if self._stop:
                break
            data = download_image(url, proxy=self.proxy)
            if data and not self._stop:
                self.image_ready.emit(data)


class DetailLoadWorker(QThread):
    """后台抓取单条结果的原站详情内容（内部文件列表与参数），不卡界面。"""

    done = Signal(object)  # DetailContent

    def __init__(self, fetcher, result, site, force_refresh: bool = False, parent=None) -> None:
        super().__init__(parent)
        self.fetcher = fetcher
        self.result = result
        self.site = site
        self.force_refresh = force_refresh

    def run(self) -> None:
        from core.detail_info import DetailContent, fetch_detail_content

        try:
            info = fetch_detail_content(
                self.result, self.site, self.fetcher, force_refresh=self.force_refresh
            )
        except Exception as e:  # noqa: BLE001
            log.exception("加载详情内容异常")
            info = DetailContent(
                ok=False,
                title=self.result.title,
                error=f"加载详情内容异常：{e}",
                note="可点「刷新内容」重试，或点「打开原站详情页」在浏览器查看。",
            )
        self.done.emit(info)


class SiteTestWorker(QThread):
    """在编辑站点时测试解析规则。"""

    done = Signal(object)  # SiteSearchOutcome

    def __init__(self, fetcher: Fetcher, site: SiteConfig, keyword: str, parent=None) -> None:
        super().__init__(parent)
        self.fetcher = fetcher
        self.site = site
        self.keyword = keyword

    def run(self) -> None:
        engine = SearchEngine(settings=self.fetcher.settings, fetcher=self.fetcher)
        try:
            outcome = engine.search_site(self.site, self.keyword)
        except Exception as e:
            log.exception("测试站点「%s」异常", self.site.name)
            outcome = SiteSearchOutcome(self.site.name, False, [], f"内部错误：{e}")
        self.done.emit(outcome)


class ProbeWorker(QThread):
    """探测一个网址：找搜索表单 + 猜解析规则。"""

    done = Signal(object)  # ProbeResult

    def __init__(self, fetcher: Fetcher, url: str, keyword: str = "1080p", parent=None) -> None:
        super().__init__(parent)
        self.fetcher = fetcher
        self.url = url
        self.keyword = keyword

    def run(self) -> None:
        try:
            result = probe_site(self.url, self.fetcher, self.keyword)
        except Exception as e:
            log.exception("探测网址 %s 异常", self.url)
            result = ProbeResult(False, message=f"探测出错：{e}")
        self.done.emit(result)


class SiteHealthWorker(QThread):
    """一键检测所有启用站点：每站请求第 1 页，逐个回传结果。"""

    site_result = Signal(object)  # SiteSearchOutcome
    done = Signal(int, int)  # (检测数, 有结果的站点数)

    def __init__(self, engine: SearchEngine, sites: list[SiteConfig],
                 keyword: str = "1080p", parent=None) -> None:
        super().__init__(parent)
        self.engine = engine
        self.sites = [s for s in sites if s.enabled]
        self.keyword = keyword
        self._cancelled = False

    def cancel(self) -> None:
        self._cancelled = True

    def run(self) -> None:
        from concurrent.futures import ThreadPoolExecutor, as_completed

        targets = self.sites
        if not targets:
            self.done.emit(0, 0)
            return
        tested = 0
        ok_count = 0
        workers = max(1, min(self.engine.settings.max_workers, len(targets)))
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futures = {pool.submit(self.engine.check_site, s, self.keyword): s for s in targets}
            for fut in as_completed(futures):
                site = futures[fut]
                try:
                    oc = fut.result()
                except Exception as e:  # noqa: BLE001
                    log.exception("检测站点「%s」异常", site.name)
                    oc = SiteSearchOutcome(site.name, False, [], f"内部错误：{e}")
                tested += 1
                if oc.ok and oc.results:
                    ok_count += 1
                if not self._cancelled:
                    self.site_result.emit(oc)
        self.done.emit(tested, ok_count)


class CrawlWorker(QThread):
    """后台执行一次导航站爬引。"""

    done = Signal(object)  # dict 报告
    failed = Signal(str)

    def __init__(self, crawler, *, auto_add: bool | None = None,
                 max_per_source: int | None = None, force: bool = False, parent=None) -> None:
        super().__init__(parent)
        self.crawler = crawler
        self.auto_add = auto_add
        self.max_per_source = max_per_source
        self.force = force

    def run(self) -> None:
        try:
            report = self.crawler.crawl(
                auto_add=self.auto_add, max_per_source=self.max_per_source, force=self.force,
            )
            self.done.emit(report)
        except Exception as e:
            log.exception("导航站爬引线程异常")
            self.failed.emit(str(e))
