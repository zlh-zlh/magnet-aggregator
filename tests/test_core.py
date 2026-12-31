"""核心层单元测试：解析、去重、导入、聚合搜索（本地 mock 站点，不依赖外网和 PySide6）。

运行：python -m unittest discover -s tests -v
"""
from __future__ import annotations

import base64
import json
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.engine import SearchEngine, dedupe_results  # noqa: E402
from core.fetcher import Fetcher  # noqa: E402
from core.models import ParseRule, SiteConfig, extract_magnet, infohash_of  # noqa: E402
from core.parser import (  # noqa: E402
    ParseError,
    build_search_url,
    expand_obfuscated_html,
    guess_parse_rule,
    parse_results,
)
from core.storage import AppSettings, Storage  # noqa: E402

HASH1 = "0123456789abcdef0123456789abcdef01234567"
HASH2 = "abcdef0123456789abcdef0123456789abcdef01"

LIST_HTML = f"""<html><head><meta charset="utf-8"><title>搜索结果</title></head><body>
<div class="wrap">
<table class="list">
  <tr><th>标题</th><th>大小</th><th>时间</th></tr>
  <tr class="list-item">
    <td><a href="/detail/1.html">测试电影 2024 1080p 中字</a>
        <a href="magnet:?xt=urn:btih:{HASH1}&amp;dn=movie1">磁力</a></td>
    <td class="size">1.5 GB</td>
    <td class="date">2024-05-01</td>
  </tr>
  <tr class="list-item">
    <td><a href="/detail/2.html">另一部剧集 720p</a>
        <a href="magnet:?xt=urn:btih:{HASH2}">磁力</a></td>
    <td class="size">800 MB</td>
    <td class="date">2024-06-02</td>
  </tr>
</table>
</div>
</body></html>"""

DETAIL_HTML = f"""<html><body>
<h1>详情页</h1>
<a href="magnet:?xt=urn:btih:{HASH1}&amp;dn=from-detail">下载</a>
</body></html>"""

CSS_RULE = ParseRule(
    mode="css",
    item="tr.list-item",
    title='a:not([href^="magnet:"])',
    magnet='a[href^="magnet:"]@href',
    size="td.size",
    date="td.date",
    detail='a:not([href^="magnet:"])@href',
)


class _Handler(BaseHTTPRequestHandler):
    def _send(self, status: int, body: bytes, ctype: str = "text/html; charset=utf-8") -> None:
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):  # noqa: N802
        path = self.path.split("?")[0]
        if path == "/":
            home = (
                '<html><body><form action="/search" method="get">'
                '<input type="text" name="q" placeholder="搜索">'
                '<input type="submit" value="搜索"></form></body></html>'
            )
            self._send(200, home.encode("utf-8"))
        elif path == "/search":
            try:
                self.server.search_paths.append(self.path)  # 记录请求，给分散搜索测试用
            except Exception:
                pass
            self._send(200, LIST_HTML.encode("utf-8"))
        elif path.startswith("/detail/"):
            self._send(200, DETAIL_HTML.encode("utf-8"))
        elif path == "/paged":
            qs = parse_qs(urlparse(self.path).query)
            page = int((qs.get("p") or ["1"])[0])
            if page <= 2:
                h = HASH1 if page == 1 else HASH2
                body = (
                    f'<html><body><table><tr class="list-item">'
                    f'<td><a href="/detail/{page}.html">分页结果 {page}</a>'
                    f'<a href="magnet:?xt=urn:btih:{h}">磁力</a></td>'
                    f'<td class="size">1 GB</td><td class="date">2026-01-01</td></tr></table>'
                    f'<ul class="pagination"><li><a href="/paged?word=x&p=1">1</a></li>'
                    f'<li><a href="/paged?word=x&p=2">尾页</a></li></ul></body></html>'
                )
            else:
                body = '<html><body><table></table></body></html>'
            self._send(200, body.encode("utf-8"))
        elif path == "/repeat":
            body = (
                f'<html><body><table><tr class="list-item">'
                f'<td><a href="/detail/1.html">重复结果</a>'
                f'<a href="magnet:?xt=urn:btih:{HASH1}">磁力</a></td>'
                f'<td class="size">1 GB</td><td class="date">2026-01-01</td></tr></table></body></html>'
            )
            self._send(200, body.encode("utf-8"))
        elif path == "/gbk":
            body = '<html><head><meta charset="gbk"></head><body>中文编码测试</body></html>'
            self._send(200, body.encode("gbk"), "text/html")
        elif path == "/slow":
            self._send(500, b"server error")
        elif path == "/obf":
            inner = f'<a href="magnet:?xt=urn:btih:{HASH2}">脚本注入的磁力</a>'
            b64 = base64.b64encode(inner.encode("utf-8")).decode("ascii")
            page = (
                '<html><body><div id="box"></div>'
                f'<script>document.getElementById("box").innerHTML=decodeURIComponent(window.atob("{b64}"));</script>'
                "</body></html>"
            )
            self._send(200, page.encode("utf-8"))
        else:
            self._send(404, b"not found")

    def do_POST(self):  # noqa: N802
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length).decode("utf-8", errors="replace")
        if self.path != "/api/search":
            self._send(404, b'{"error":"not found"}', "application/json; charset=utf-8")
            return
        try:
            data = json.loads(raw)
        except ValueError:
            self._send(400, b'{"error":"bad json"}', "application/json; charset=utf-8")
            return
        kw = str(data.get("keyword") or "")
        payload = {
            "data": {
                "list": [
                    {"name": f"接口甲 {kw}", "hash": HASH1, "size_format": "1 GB", "created_at": "2026-01-01"},
                    {"name": "接口乙（无 hash）", "hash": "", "size_format": "2 GB", "created_at": "2026-01-02"},
                ]
            }
        }
        self._send(200, json.dumps(payload, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")

    def log_message(self, *args) -> None:  # 静默
        return


class ParserTests(unittest.TestCase):
    def test_extract_magnet(self):
        self.assertEqual(
            extract_magnet(f'<a href="magnet:?xt=urn:btih:{HASH1}&dn=x">x</a>'),
            f"magnet:?xt=urn:btih:{HASH1}&dn=x",
        )
        self.assertEqual(extract_magnet("没有链接"), "")

    def test_infohash_hex_and_base32(self):
        self.assertEqual(infohash_of(f"magnet:?xt=urn:btih:{HASH1.upper()}"), HASH1)
        b32 = base64.b32encode(bytes.fromhex(HASH1)).decode()
        self.assertEqual(len(b32), 32)
        self.assertEqual(infohash_of(f"magnet:?xt=urn:btih:{b32}"), HASH1)

    def test_build_search_url(self):
        url = build_search_url("https://x.com/search?q={keyword}&page={page}", "测试 电影", 2)
        self.assertIn("page=2", url)
        self.assertTrue(url.startswith("https://x.com/search?q="))
        with self.assertRaises(ValueError):
            build_search_url("https://x.com/search", "k")
        # {keyword_b64}：URL 安全 base64，不带 = 填充
        b64 = build_search_url("https://x.com/search?word={keyword_b64}", "流浪地球", 1)
        self.assertEqual(b64, "https://x.com/search?word=5rWB5rWq5Zyw55CD")

    def test_parse_json_mode(self):
        payload = {
            "data": {
                "list": [
                    {"name": "资源甲", "hash": HASH1, "size_format": "1 GB", "created_at": "2026-01-01"},
                    {"name": "资源乙", "hash": "", "size_format": "2 GB", "created_at": "2026-01-02"},
                ]
            }
        }
        rule = ParseRule(
            mode="json", item="data.list", title="name",
            magnet="magnet:?xt=urn:btih:{hash}", size="size_format", date="created_at",
        )
        rows = parse_results(json.dumps(payload, ensure_ascii=False), rule)
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["title"], "资源甲")
        self.assertEqual(rows[0]["magnet"], f"magnet:?xt=urn:btih:{HASH1}")
        self.assertEqual(rows[0]["size"], "1 GB")
        self.assertEqual(rows[0]["date"], "2026-01-01")
        self.assertEqual(rows[1]["magnet"], "")  # hash 为空时不能拼出残链
        with self.assertRaises(ParseError):
            parse_results("<html>不是 JSON</html>", rule)
        with self.assertRaises(ParseError):
            parse_results('{"data": {}}', rule)

    def test_expand_obfuscated_html(self):
        inner = f'<a href="magnet:?xt=urn:btih:{HASH2}">x</a>'
        b64 = base64.b64encode(inner.encode("utf-8")).decode("ascii")
        page = f'<html><script>el.innerHTML=decodeURIComponent(window.atob("{b64}"));</script></html>'
        self.assertIn(HASH2, expand_obfuscated_html(page))
        self.assertEqual(expand_obfuscated_html("<html>普通页面</html>"), "<html>普通页面</html>")

    def test_parse_css(self):
        rows = parse_results(LIST_HTML, CSS_RULE, "https://example.com/search?q=x")
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["title"], "测试电影 2024 1080p 中字")
        self.assertEqual(rows[0]["magnet"], f"magnet:?xt=urn:btih:{HASH1}&dn=movie1")
        self.assertEqual(rows[0]["size"], "1.5 GB")
        self.assertEqual(rows[0]["date"], "2024-05-01")
        self.assertEqual(rows[0]["detail"], "https://example.com/detail/1.html")
        self.assertEqual(rows[1]["size"], "800 MB")

    def test_parse_css_auto_magnet_fallback(self):
        # 磁力字段留空时，应从条目里自动找到 magnet 链接
        rule = ParseRule(mode="css", item="tr.list-item", title="td a")
        rows = parse_results(LIST_HTML, rule, "https://example.com/")
        self.assertEqual(len(rows), 2)
        self.assertTrue(rows[0]["magnet"].startswith("magnet:?xt=urn:btih:" + HASH1))

    def test_parse_regex(self):
        html = (
            f'<p><a href="magnet:?xt=urn:btih:{HASH1}">资源甲</a><span>2 GB</span></p>'
            f'<p><a href="magnet:?xt=urn:btih:{HASH2}">资源乙</a><span>4 GB</span></p>'
        )
        rule = ParseRule(
            mode="regex",
            regex_item=r'<a href="(?P<magnet>magnet:[^"]+)"[^>]*>(?P<title>[^<]+)</a><span>(?P<size>[^<]+)</span>',
        )
        rows = parse_results(html, rule)
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["title"], "资源甲")
        self.assertEqual(rows[0]["size"], "2 GB")
        self.assertEqual(rows[1]["title"], "资源乙")

    def test_parse_regex_bad_pattern(self):
        with self.assertRaises(ParseError):
            parse_results("<html></html>", ParseRule(mode="regex", regex_item="(["))

    def test_guess_parse_rule(self):
        rule = guess_parse_rule(LIST_HTML)
        self.assertIsNotNone(rule)
        self.assertEqual(rule.item, "tr.list-item")
        rows = parse_results(LIST_HTML, rule, "https://example.com/")
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["title"], "测试电影 2024 1080p 中字")
        self.assertTrue(rows[0]["magnet"].startswith("magnet:"))
        self.assertIsNone(guess_parse_rule("<html><body>没有磁力链接的页面</body></html>"))

    def test_detect_total_pages_and_page_param(self):
        from core.parser import add_page_placeholder, detect_total_pages, guess_page_param

        html = (
            '<ul class="pagination"><li><a href="/search?word=x&p=1">1</a></li>'
            '<li><a href="/search?word=x&p=26">尾页</a></li></ul>'
        )
        self.assertEqual(detect_total_pages(html), 26)
        self.assertEqual(guess_page_param(html), "p")
        self.assertEqual(detect_total_pages('{"data":{"count":10000,"last_page":59}}'), 59)
        self.assertEqual(detect_total_pages('{"data":{"count":10000}}'), 0)
        self.assertEqual(add_page_placeholder("https://a.com/s?q={keyword}", "p"),
                         "https://a.com/s?q={keyword}&p={page}")
        self.assertEqual(add_page_placeholder("https://a.com/s?q={keyword}&p=1", "p"),
                         "https://a.com/s?q={keyword}&p={page}")
        self.assertEqual(add_page_placeholder("https://a.com/s?q={keyword}&page={page}", "p"),
                         "https://a.com/s?q={keyword}&page={page}")


class StorageTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.storage = Storage(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_save_and_load_sites(self):
        sites = [
            SiteConfig(name="甲站", search_url="https://a.com/s?q={keyword}", parse=CSS_RULE),
            SiteConfig(name="乙站", search_url="https://b.com/s?q={keyword}", enabled=False),
        ]
        self.storage.save_sites(sites)
        loaded = self.storage.load_sites()
        self.assertEqual([s.name for s in loaded], ["甲站", "乙站"])
        self.assertEqual(loaded[0].parse.item, "tr.list-item")
        self.assertFalse(loaded[1].enabled)

    def test_import_json_and_dedupe(self):
        text = (
            '[{"name":"甲","search_url":"https://a.com/s?q={keyword}"},'
            ' {"name":"乙","search_url":"https://b.com/s?q={keyword}"},'
            ' {"name":"坏","search_url":""}]'
        )
        incoming, warnings = self.storage.import_sites_text(text)
        self.assertEqual([s.name for s in incoming], ["甲", "乙"])
        self.assertEqual(len(warnings), 1)
        merged, added = self.storage.merge_sites(
            [SiteConfig(name="甲", search_url="https://a.com/s?q={keyword}")], incoming
        )
        self.assertEqual(len(merged), 2)
        self.assertEqual(added, 1)

    def test_import_line_text(self):
        text = """
        # 注释行
        甲站 | https://a.com/search?q={keyword}
        乙站, https://b.com/search?q={keyword}
        https://c.com/search?q={keyword}
        无效行没有网址
        缺占位符 | https://d.com/search
        """
        incoming, warnings = self.storage.import_sites_text(text)
        self.assertEqual(len(incoming), 3)
        self.assertEqual(incoming[0].name, "甲站")
        self.assertEqual(incoming[1].name, "乙站")
        self.assertEqual(incoming[2].name, "c.com")
        self.assertEqual(len(warnings), 2)

    def test_export_roundtrip(self):
        sites = [SiteConfig(name="甲站", search_url="https://a.com/s?q={keyword}", parse=CSS_RULE)]
        path = Path(self.tmp.name) / "out.json"
        self.storage.export_sites_file(sites, path)
        incoming, warnings = self.storage.import_sites_file(path)
        self.assertEqual(warnings, [])
        self.assertEqual(incoming[0].to_dict(), sites[0].to_dict())

    def test_settings_and_history(self):
        s = self.storage.load_settings()
        self.assertEqual(s.max_workers, 6)
        s.proxy = "http://127.0.0.1:7890"
        self.storage.save_settings(s)
        self.assertEqual(self.storage.load_settings().proxy, "http://127.0.0.1:7890")
        self.storage.add_history("关键词一")
        self.storage.add_history("关键词二")
        self.storage.add_history("关键词一")
        self.assertEqual(self.storage.load_history(), ["关键词一", "关键词二"])


class EngineTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = HTTPServer(("127.0.0.1", 0), _Handler)
        cls.server.search_paths = []
        cls.base = f"http://127.0.0.1:{cls.server.server_port}"
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def _engine(self):
        settings = AppSettings(max_workers=4, timeout=5, verify_ssl=False)
        return SearchEngine(settings, Fetcher(settings))

    def _site(self, name: str, path: str = "/search?q={keyword}", **kw) -> SiteConfig:
        return SiteConfig(
            name=name, search_url=self.base + path, parse=CSS_RULE, timeout=5, **kw
        )

    def test_fetch_gbk_encoding(self):
        engine = self._engine()
        res = engine.fetcher.fetch(self.base + "/gbk")
        self.assertTrue(res.ok)
        self.assertIn("中文编码测试", res.text)

    def test_aggregate_search_and_dedupe(self):
        engine = self._engine()
        sites = [self._site("甲站"), self._site("乙站"), self._site("丙站")]
        seen_start = []
        outcomes = engine.search(
            "测试", sites, on_site_start=seen_start.append, on_site_done=lambda oc: None
        )
        self.assertEqual(len(outcomes), 3)
        self.assertEqual(sorted(seen_start), ["丙站", "乙站", "甲站"])
        self.assertTrue(all(o.ok for o in outcomes))
        self.assertTrue(all(len(o.results) == 2 for o in outcomes))
        self.assertEqual(outcomes[0].results[0].site, "甲站")
        merged = dedupe_results(outcomes)
        self.assertEqual(len(merged), 2)
        self.assertEqual(len({r.infohash for r in merged}), 2)

    def test_search_site_all_pages_and_callbacks(self):
        engine = self._engine()
        site = self._site("分页站", "/paged?word={keyword}&p={page}")
        pages = []

        def on_page(oc):
            pages.append((oc.pages, oc.total_pages, [r.title for r in oc.results]))

        oc = engine.search_site_pages(site, "测试", on_page=on_page)
        self.assertTrue(oc.ok, oc.error)
        self.assertEqual(oc.pages, 2)
        self.assertEqual(oc.total_pages, 2)
        self.assertEqual(len(oc.results), 2)
        self.assertEqual([p[0] for p in pages], [1, 2])
        self.assertEqual([p[1] for p in pages], [2, 2])
        self.assertEqual(oc.results[0].title, "分页结果 1")
        self.assertEqual(oc.results[1].title, "分页结果 2")

    def test_max_pages_limit_and_stop(self):
        engine = self._engine()
        site = self._site("分页站", "/paged?word={keyword}&p={page}")
        oc = engine.search_site_pages(site, "测试", max_pages=1)
        self.assertEqual(oc.pages, 1)
        self.assertEqual(len(oc.results), 1)
        oc2 = engine.search_site_pages(site, "测试", should_stop=lambda: True)
        self.assertEqual(oc2.pages, 0)
        self.assertEqual(oc2.results, [])

    def test_repeated_page_stops_paging(self):
        engine = self._engine()
        site = self._site("重复站", "/repeat?word={keyword}&p={page}")
        seen = []
        oc = engine.search_site_pages(site, "测试", max_pages=5, on_page=lambda o: seen.append(o.pages))
        self.assertEqual(seen, [1])  # 后面每页都是同一页，立刻停
        self.assertEqual(len(oc.results), 1)

    def test_site_failure_does_not_break_others(self):
        engine = self._engine()
        sites = [
            self._site("正常站"),
            SiteConfig(
                name="404站", search_url=self.base + "/missing?q={keyword}", parse=CSS_RULE, timeout=5
            ),
            SiteConfig(name="坏配置", search_url="https://x.com/search", parse=CSS_RULE),
        ]
        outcomes = engine.search("测试", sites)
        by_name = {o.site: o for o in outcomes}
        self.assertTrue(by_name["正常站"].ok)
        self.assertFalse(by_name["404站"].ok)
        self.assertIn("404", by_name["404站"].error)
        self.assertFalse(by_name["坏配置"].ok)
        self.assertIn("占位符", by_name["坏配置"].error)

    def test_disabled_site_is_skipped(self):
        engine = self._engine()
        sites = [self._site("甲站"), self._site("停用站", enabled=False)]
        outcomes = engine.search("测试", sites)
        self.assertEqual([o.site for o in outcomes], ["甲站"])

    def test_follow_detail_fills_magnet(self):
        engine = self._engine()
        rule = ParseRule(
            mode="css",
            item="tr.list-item",
            title='a:not([href^="magnet:"])',
            magnet="",  # 列表页没有磁力链接
            size="td.size",
            detail='a:not([href^="magnet:"])@href',
        )
        site = SiteConfig(
            name="详情站",
            search_url=self.base + "/search?q={keyword}",
            parse=rule,
            follow_detail=True,
            timeout=5,
        )
        oc = engine.search_site(site, "测试")
        self.assertTrue(oc.ok)
        self.assertEqual(len(oc.results), 2)
        self.assertTrue(all(r.magnet.startswith("magnet:?") for r in oc.results))
        self.assertEqual(oc.results[0].infohash, HASH1)

    def test_json_post_site(self):
        engine = self._engine()
        site = SiteConfig(
            name="接口站",
            search_url=self.base + "/api/search",
            method="POST",
            post_body='{"page": {page}, "keyword": "{keyword}", "in_app": true}',
            parse=ParseRule(
                mode="json", item="data.list", title="name",
                magnet="magnet:?xt=urn:btih:{hash}", size="size_format", date="created_at",
            ),
            timeout=5,
        )
        oc = engine.search_site(site, '测试"词')
        self.assertTrue(oc.ok, oc.error)
        self.assertEqual(len(oc.results), 2)
        self.assertEqual(oc.results[0].title, '接口甲 测试"词')  # 引号按 JSON 转义后服务端能解回
        self.assertEqual(oc.results[0].magnet, f"magnet:?xt=urn:btih:{HASH1}")
        self.assertEqual(oc.results[0].infohash, HASH1)
        self.assertEqual(oc.results[0].size, "1 GB")
        self.assertEqual(oc.results[0].date, "2026-01-01")
        self.assertEqual(oc.results[1].magnet, "")

    def test_json_site_web_url_lets_results_open_origin(self):
        engine = self._engine()
        site = SiteConfig(
            name="接口站",
            search_url=self.base + "/api/search",
            web_url=self.base + "/result?keyword={keyword}&page={page}",
            method="POST",
            post_body='{"page": {page}, "keyword": "{keyword}", "in_app": true}',
            parse=ParseRule(
                mode="json", item="data.list", title="name",
                magnet="magnet:?xt=urn:btih:{hash}", size="size_format", date="created_at",
            ),
            timeout=5,
        )
        oc = engine.search_site(site, "测试 词")
        self.assertTrue(oc.ok, oc.error)
        self.assertEqual(oc.results[0].detail_url, "")
        self.assertEqual(oc.results[0].web_url, self.base + "/result?keyword=%E6%B5%8B%E8%AF%95+%E8%AF%8D&page=1")
        # 没配原站浏览地址时为空，由界面退回 source_url
        plain = self._site("普通站")
        oc2 = engine.search_site(plain, "测试")
        self.assertEqual(oc2.results[0].web_url, "")
        # 站点配置能保存/读回 web_url
        self.assertEqual(SiteConfig.from_dict(site.to_dict()).web_url, site.web_url)

    def test_obfuscated_detail_magnet(self):
        engine = self._engine()
        res = engine.fetcher.fetch(self.base + "/obf")
        self.assertTrue(res.ok)
        from core.models import extract_magnet

        self.assertEqual(extract_magnet(expand_obfuscated_html(res.text)), f"magnet:?xt=urn:btih:{HASH2}")

    def test_scatter_search_requests_each_term_and_merges(self):
        engine = self._engine()
        self.server.search_paths.clear()
        outcomes = engine.search("测试 电影", [self._site("分散站")], terms=["测试", "电影"])
        self.assertEqual(len(outcomes), 1)
        oc = outcomes[0]
        self.assertTrue(oc.ok, oc.error)
        self.assertEqual(len(oc.results), 2)  # 两次请求返回同样的两条，站点内合并去重
        self.assertEqual(len(self.server.search_paths), 2)  # 两个词各请求一次
        joined = " ".join(self.server.search_paths)
        self.assertIn("%E6%B5%8B%E8%AF%95", joined)  # 测试
        self.assertIn("%E7%94%B5%E5%BD%B1", joined)  # 电影
        self.assertEqual(set(oc.results[0].extra.get("terms", [])), {"测试", "电影"})

    def test_scatter_single_term_falls_back_to_normal(self):
        engine = self._engine()
        self.server.search_paths.clear()
        outcomes = engine.search("测试", [self._site("单字站")], terms=["测试"])
        self.assertEqual(len(outcomes), 1)
        self.assertEqual(len(self.server.search_paths), 1)
        self.assertNotIn("terms", outcomes[0].results[0].extra)

    def test_search_errors_are_logged(self):
        from core.logger import read_log_lines, setup_logging

        setup_logging()
        engine = self._engine()
        engine.search("日志测试词", [self._site("日志站"), self._site("坏站", path="/missing?q={keyword}")])
        text = "\n".join(read_log_lines(200))
        self.assertIn("日志测试词", text)
        self.assertIn("日志站", text)
        self.assertIn("请求失败", text)


class ProbeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = HTTPServer(("127.0.0.1", 0), _Handler)
        cls.base = f"http://127.0.0.1:{cls.server.server_port}"
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def test_probe_form_and_rules(self):
        from core.probe import probe_site

        settings = AppSettings(timeout=5, verify_ssl=False)
        result = probe_site(self.base + "/", Fetcher(settings))
        self.assertTrue(result.ok, result.message)
        self.assertIsNotNone(result.site)
        self.assertEqual(result.site.search_url, self.base + "/search?q={keyword}&page={page}")
        self.assertEqual(result.site.parse.item, "tr.list-item")
        self.assertEqual(len(result.preview), 2)
        self.assertEqual(result.preview[0]["title"], "测试电影 2024 1080p 中字")
        self.assertTrue(result.preview[0]["magnet"].startswith("magnet:?"))

    def test_probe_bad_url(self):
        from core.probe import probe_site

        settings = AppSettings(timeout=3, verify_ssl=False)
        result = probe_site("not a url", Fetcher(settings))
        self.assertFalse(result.ok)
        self.assertIn("有效", result.message)
        result = probe_site(self.base + "/nope", Fetcher(settings))
        self.assertFalse(result.ok)
        self.assertIn("打不开", result.message)


class RankingTests(unittest.TestCase):
    def test_parse_size(self):
        from core.ranking import format_size_text, parse_size

        self.assertEqual(parse_size("1.5 GB"), int(1.5 * 1024 ** 3))
        self.assertEqual(parse_size("800MB"), 800 * 1024 ** 2)
        self.assertEqual(parse_size("1,024 KB"), 1024 * 1024)
        self.assertEqual(parse_size("3.4 GiB"), int(3.4 * 1024 ** 3))
        self.assertEqual(parse_size("1.5G"), int(1.5 * 1024 ** 3))
        self.assertEqual(parse_size("1024 B"), 1024)
        self.assertEqual(parse_size("1234"), 1234)
        self.assertIsNone(parse_size(""))
        self.assertIsNone(parse_size("未知"))
        self.assertIsNone(parse_size("2024-05-01"))
        self.assertEqual(format_size_text("687402444"), "655.56 MB")
        self.assertEqual(format_size_text("1.5 GB"), "1.5 GB")
        self.assertEqual(format_size_text("1234"), "1234")

    def test_parse_date(self):
        from datetime import datetime
        from core.ranking import parse_date

        now = datetime(2026, 12, 27, 22, 0, 0).timestamp()
        self.assertEqual(
            datetime.fromtimestamp(parse_date("2024-05-01", now)).date().isoformat(), "2024-05-01"
        )
        got = datetime.fromtimestamp(parse_date("2024/5/1 12:30", now))
        self.assertEqual((got.year, got.month, got.day, got.hour, got.minute), (2024, 5, 1, 12, 30))
        got = datetime.fromtimestamp(parse_date("2024年5月1日", now))
        self.assertEqual((got.year, got.month, got.day), (2024, 5, 1))
        got = datetime.fromtimestamp(parse_date("3天前", now))
        self.assertEqual((got.month, got.day, got.hour), (12, 24, 22))
        got = datetime.fromtimestamp(parse_date("2小时前", now))
        self.assertEqual((got.month, got.day, got.hour), (12, 27, 20))
        got = datetime.fromtimestamp(parse_date("昨天", now))
        self.assertEqual((got.month, got.day), (12, 26))
        # 不写年份的日期跨年时退回上一年
        got = datetime.fromtimestamp(parse_date("12-30", now))
        self.assertEqual((got.year, got.month, got.day), (2025, 12, 30))
        self.assertEqual(parse_date("1700000000", now), 1700000000.0)
        self.assertIsNone(parse_date("不是日期", now))
        self.assertIsNone(parse_date("", now))

    def test_relevance_ordering(self):
        from core.ranking import relevance

        exact = relevance("流浪地球 4K 蓝光", "流浪地球 4K")
        split = relevance("4K 流浪地球", "流浪地球 4K")
        partial = relevance("流浪地球2 蓝光", "流浪地球 4K")
        none = relevance("其它电影", "流浪地球 4K")
        self.assertGreater(exact, split)
        self.assertGreater(split, partial)
        self.assertGreater(partial, 0)
        self.assertEqual(none, 0.0)
        self.assertEqual(relevance("流浪地球 4K", "流浪地球 4K"), 100.0)

    def test_mode_filter(self):
        from core.models import MagnetResult
        from core.ranking import MODE_EXACT, MODE_HIT, MODE_NORMAL, filter_by_mode, mode_terms

        rows = [
            MagnetResult("流浪地球 4K 蓝光"),
            MagnetResult("流浪地球2 4K"),
            MagnetResult("4K 流浪地球"),
            MagnetResult("其它电影"),
        ]
        kept, dropped = filter_by_mode(rows, "流浪地球 4K", MODE_EXACT)
        self.assertEqual([r.title for r in kept], ["流浪地球 4K 蓝光"])
        self.assertEqual(dropped, 3)
        kept, dropped = filter_by_mode(rows, "流浪地球 4K", MODE_HIT)
        self.assertEqual(len(kept), 3)  # 前三条都含「流浪地球」和「4K」
        self.assertEqual(dropped, 1)
        kept, dropped = filter_by_mode(rows, "随便", MODE_NORMAL)
        self.assertEqual((len(kept), dropped), (4, 0))
        self.assertEqual(mode_terms("scatter", "流浪地球 4K 蓝光"), ["流浪地球", "4k", "蓝光"])
        self.assertEqual(mode_terms("exact", "流浪地球 4K"), ["流浪地球 4K"])

    def test_weighted_sort_adapts_to_batch_size_distribution(self):
        from core.models import MagnetResult
        from core.ranking import _factor_goodness, sort_results_multi

        target = MagnetResult("相关 5GB", size="5 GB")
        target.extra["score"] = 90.0

        # 同样一个 5GB 的文件：在一批都是 1GB 的偏小结果里算「大」，在一批都是 50GB 的结果里算「小」
        small_batch = [MagnetResult(f"小{i}", size="1 GB") for i in range(8)] + [target]
        large_batch = [MagnetResult(f"大{i}", size="50 GB") for i in range(8)] + [target]
        g_small, _ = _factor_goodness("size", small_batch, True)
        g_large, _ = _factor_goodness("size", large_batch, True)
        self.assertGreater(g_small[-1], 0.6)
        self.assertLess(g_large[-1], 0.05)

        # 相关度 + 大小加权：大合集可以靠前，几十 MB~200MB 的小文件权重压低沉到最后
        rows = [
            MagnetResult("流浪地球 4K", size="50 GB"),
            MagnetResult("流浪地球", size="2 GB"),
            MagnetResult("流浪地球 蓝光", size="10 GB"),
            MagnetResult("流浪地球系列 大合集 10部", size="200 GB"),
            MagnetResult("流浪地球 120MB小体积版", size="120 MB"),
            MagnetResult("流浪地球 45MB预览", size="45 MB"),
        ]
        out = sort_results_multi(rows, [("relevance", True), ("size", True)], "流浪地球")
        # 前两名由 200GB 大合集与 50GB 大片占据（大合集允许高权重）
        self.assertCountEqual([out[0].title, out[1].title], [rows[3].title, rows[0].title])
        # 120MB 和 45MB 小文件沉到最后两名
        self.assertCountEqual([out[-2].title, out[-1].title], [rows[4].title, rows[5].title])
        # 小文件的「大小」加权贡献接近 0
        self.assertTrue(all("大小 0." in r.extra["rank_detail"] for r in (out[-1],)))

    def test_sort_results(self):
        from core.models import MagnetResult
        from core.ranking import sort_results

        rows = [
            MagnetResult("B", size="1 GB", date="2024-01-01"),
            MagnetResult("A", size="2 GB", date="2024-05-01"),
            MagnetResult("C", size="", date="昨天"),
        ]
        self.assertEqual([r.title for r in sort_results(rows, "size", True)], ["A", "B", "C"])
        self.assertEqual([r.title for r in sort_results(rows, "size", False)], ["B", "A", "C"])
        self.assertEqual([r.title for r in sort_results(rows, "date", True)][0], "C")
        self.assertEqual([r.title for r in sort_results(rows, "title", False)], ["A", "B", "C"])
        self.assertEqual([r.title for r in sort_results(rows, "title", True)], ["C", "B", "A"])
        self.assertEqual([r.title for r in sort_results(rows, "default", True)], ["B", "A", "C"])

    def test_file_format(self):
        from core.ranking import file_format

        self.assertEqual(file_format("流浪地球2.mkv"), "MKV")
        self.assertEqual(file_format("流浪地球2.2024.1080p.BluRay.mp4 中字"), "MP4")
        self.assertEqual(file_format("[电影合集].7z"), "7Z")
        self.assertEqual(file_format("三体 全集.zip"), "ZIP")
        self.assertEqual(file_format("流浪地球.1080p"), "")  # 分辨率不是格式
        self.assertEqual(file_format("流浪地球.1080p.x264.AAC-国语中字"), "")  # 音频编码标记不是格式
        self.assertEqual(file_format("v2.0 修复版"), "")
        self.assertEqual(file_format("没有扩展名"), "")
        self.assertEqual(file_format(""), "")


class DownloaderTests(unittest.TestCase):
    def test_build_command(self):
        from core.downloaders import Downloader, build_command

        magnet = f"magnet:?xt=urn:btih:{HASH1}&dn=x"
        cmd = build_command(Downloader("迅雷", r"C:\Tools\Thunder.exe", "{magnet}"), magnet)
        self.assertEqual(cmd, [r"C:\Tools\Thunder.exe", magnet])
        cmd = build_command(
            Downloader("自定义", r"C:\Tools\a.exe", '-StartType:Url -Url "{magnet}" -Hash {hash}'), magnet
        )
        self.assertEqual(cmd[0], r"C:\Tools\a.exe")
        self.assertEqual(cmd[1], "-StartType:Url")
        self.assertEqual(cmd[2], "-Url")
        self.assertEqual(cmd[3], magnet)
        self.assertEqual(cmd[5], HASH1)
        # 参数里没写占位符时自动补上磁力链接
        cmd = build_command(Downloader("x", r"C:\a.exe", "-d"), magnet)
        self.assertEqual(cmd[-1], magnet)

    def test_downloader_roundtrip_and_default(self):
        from core.downloaders import Downloader, ensure_downloaders, launch_downloader, system_default

        d = Downloader("迅雷", r"C:\Tools\Thunder.exe", "{magnet}")
        self.assertEqual(Downloader.from_dict(d.to_dict()), d)
        self.assertEqual(Downloader.from_dict(r"C:\a\b.exe").name, "b.exe")
        dls = ensure_downloaders([d])
        self.assertEqual(dls[0].name, "迅雷")
        self.assertTrue(ensure_downloaders([]))  # 空列表会自动补上系统默认或检测到的软件
        ok, msg = launch_downloader(Downloader(name="系统默认", path=""), "not-a-magnet")
        self.assertFalse(ok)
        self.assertIn("没有磁力", msg)
        ok, msg = launch_downloader(Downloader("缺失", r"C:\definitely\missing\tool.exe"), f"magnet:?xt=urn:btih:{HASH1}")
        self.assertFalse(ok)
        self.assertIn("找不到下载器", msg)
        self.assertTrue(system_default().path == "")

    def test_launch_downloader_spawns_process(self):
        import sys as _sys
        import time
        from core.downloaders import Downloader, launch_downloader

        with tempfile.TemporaryDirectory() as td:
            script = Path(td) / "recv.py"
            out = Path(td) / "got.txt"
            script.write_text(
                "import pathlib, sys\npathlib.Path(sys.argv[2]).write_text(sys.argv[1], encoding='utf-8')\n",
                encoding="utf-8",
            )
            magnet = f"magnet:?xt=urn:btih:{HASH1}&dn=launch"
            d = Downloader("测试程序", _sys.executable, f'"{script}" "{{magnet}}" "{out}"')
            ok, msg = launch_downloader(d, magnet)
            self.assertTrue(ok, msg)
            deadline = time.time() + 10
            while time.time() < deadline and not out.exists():
                time.sleep(0.05)
            self.assertTrue(out.exists(), "子进程没有收到磁力链接")
            self.assertEqual(out.read_text(encoding="utf-8"), magnet)

    def test_detect_returns_downloaders(self):
        from core.downloaders import Downloader, detect_downloaders

        found = detect_downloaders()
        self.assertIsInstance(found, list)
        for d in found:
            self.assertIsInstance(d, Downloader)
            self.assertTrue(Path(d.path).is_file())

    def test_settings_persist_downloaders_and_sort(self):
        tmp = tempfile.TemporaryDirectory()
        try:
            from core.downloaders import Downloader

            storage = Storage(tmp.name)
            s = storage.load_settings()
            s.downloaders = [
                Downloader("迅雷", r"C:\Tools\Thunder.exe"),
                Downloader("qBittorrent", r"C:\Tools\qbittorrent.exe"),
            ]
            s.search_mode = "scatter"
            s.sort_key = "size"
            s.sort_desc = False
            storage.save_settings(s)
            loaded = storage.load_settings()
            self.assertEqual([d.name for d in loaded.downloaders], ["迅雷", "qBittorrent"])
            self.assertEqual(loaded.downloaders[0].path, r"C:\Tools\Thunder.exe")
            self.assertEqual(loaded.search_mode, "scatter")
            self.assertEqual((loaded.sort_key, loaded.sort_desc), ("size", False))
        finally:
            tmp.cleanup()


class TestNavCrawler(unittest.TestCase):
    def test_extract_links_from_html_and_json(self):
        from core.nav_crawler import extract_links

        html = (
            '<html><body><a href="https://cili.urls.mom/">无极</a>'
            '<a href="https://example.com/search?q={keyword}">测试站</a>'
            '<a href="https://www.baidu.com/">百度</a>'
            '<a href="/local/page">本地</a></body></html>'
        )
        links = extract_links(html, "https://nav.example.org/")
        urls = [u for u, _, _ in links]
        self.assertIn("https://cili.urls.mom", urls)
        self.assertIn("https://example.com/search?q={keyword}", urls)
        self.assertNotIn("https://www.baidu.com", urls)
        self.assertNotIn("https://nav.example.org", urls)

        js = json.dumps([
            {"name": "磁力站A", "url": "https://magnet-a.test/", "categoryName": "磁力搜索"},
            {"name": "影视站B", "url": "https://movie-b.test/", "categoryName": "免费影视"},
        ], ensure_ascii=False)
        jlinks = extract_links(js, "https://nav.example.org/index.json")
        self.assertEqual(jlinks[0][0], "https://magnet-a.test")
        self.assertEqual(jlinks[0][2], "磁力搜索")

    def test_nav_config_persistence(self):
        import tempfile
        from core.nav_crawler import NavConfig, NavCrawler, NavSource

        tmp = tempfile.TemporaryDirectory()
        try:
            storage = Storage(tmp.name)
            crawler = NavCrawler(storage)
            cfg = NavConfig(auto_update=True, auto_add=False, check_interval_minutes=90)
            cfg.sources.append(NavSource(name="测试导航", url="https://nav.test/"))
            crawler.save_config(cfg)
            loaded = crawler.load_config()
            self.assertFalse(loaded.auto_add)
            self.assertEqual(loaded.check_interval_minutes, 90)
            self.assertEqual(loaded.sources[0].url, "https://nav.test/")
            self.assertTrue(crawler.is_due())
            loaded.auto_update = False
            crawler.save_config(loaded)
            self.assertFalse(crawler.is_due())
        finally:
            tmp.cleanup()

    def test_find_json_rule(self):
        from core.nav_crawler import _find_json_rule

        data = {"code": 200, "data": {"infos": {"torrent": [
            {"name_simple": "测试片", "infohash": "a" * 40, "size": "123", "createdate": "2026-01-01"}
        ]}}}
        rule = _find_json_rule(data)
        self.assertIsNotNone(rule)
        self.assertEqual(rule.item, "data.infos.torrent")
        self.assertEqual(rule.magnet, "magnet:?xt=urn:btih:{infohash}")

    def test_probe_candidate_api_and_detail(self):
        import tempfile
        from core.fetcher import FetchResult
        from core.nav_crawler import NavCrawler, probe_candidate

        class FakeFetcher:
            def __init__(self):
                self.calls = []

            def fetch(self, url, **kw):
                self.calls.append(url)
                if url in ("https://demo.test", "https://demo.test/"):
                    return FetchResult(True, url=url, text="<html><title>Demo</title></html>")
                if url == "https://demo.test/api/ssbc":
                    # 只有带测试关键词「电影」才返回结果；乱写关键词返回空，模拟真实搜索接口按关键词过滤
                    payload = kw.get("data") or b""
                    if "%E7%94%B5%E5%BD%B1".encode("ascii") not in payload:
                        return FetchResult(True, url=url, text='{"data": {"infos": {"torrent": []}}}')
                    return FetchResult(True, url=url, text=json.dumps({
                        "data": {"infos": {"torrent": [
                            {"name_simple": "电影A", "infohash": "b" * 40, "size": "100"}
                        ]}}
                    }))
                return FetchResult(False, url=url, status=404, error="not found")

        tmp = tempfile.TemporaryDirectory()
        try:
            crawler = NavCrawler(Storage(tmp.name))
            found = probe_candidate("https://demo.test", FakeFetcher(), "测试源", set())
            self.assertEqual(found.status, "added")
            self.assertEqual(found.site.parse.mode, "json")
            self.assertEqual(found.site.post_body.split("&")[0], "key={keyword}")
        finally:
            tmp.cleanup()


    def test_probe_candidate_slug_detail_page(self):
        """列表页只给 /!slug 短链、磁力在详情页里的站（如无极磁链 cili.info），也要能探测出来。"""
        import tempfile
        from core.fetcher import FetchResult
        from core.nav_crawler import NavCrawler, probe_candidate

        class FakeFetcher:
            def fetch(self, url, **kw):
                if url in ("https://slug.test", "https://slug.test/"):
                    return FetchResult(True, url=url, text=(
                        '<html><title>无极测试</title><form action="/search" method="get">'
                        '<input name="q" type="text"></form></html>'
                    ))
                if url == "https://slug.test/search?q=%E7%94%B5%E5%BD%B1":
                    return FetchResult(True, url=url, text=(
                        '<html><body>'
                        '<a href="/search?q=x&sort=relevance">相关度</a>'
                        '<a href="/!abcD">测试资源一 1080p</a>'
                        '<a href="/!efGh">测试资源二 720p</a>'
                        '<a href="/!ijKl">测试资源三 4K</a>'
                        '</body></html>'
                    ))
                if url.startswith("https://slug.test/!"):
                    return FetchResult(True, url=url, text=(
                        '<html><body><input id="magnet" value="magnet:?xt=urn:btih:'
                        + "e" * 40 + '&dn=demo"></body></html>'
                    ))
                return FetchResult(False, url=url, status=404, error="not found")

        tmp = tempfile.TemporaryDirectory()
        try:
            NavCrawler(Storage(tmp.name))
            found = probe_candidate("https://slug.test", FakeFetcher(), "测试源", set())
            self.assertEqual(found.status, "added", found.reason)
            self.assertTrue(found.site.follow_detail)
            self.assertIn("/!", found.site.parse.regex_item)
            self.assertTrue(found.site.search_url.startswith("https://slug.test/search?q={keyword}"))
        finally:
            tmp.cleanup()

    def test_probe_candidate_reports_antibot_and_js_shell(self):
        import tempfile
        from core.fetcher import FetchResult
        from core.nav_crawler import NavCrawler, probe_candidate

        class CfFetcher:
            def fetch(self, url, **kw):
                return FetchResult(True, url=url, text=(
                    "<html><title>Just a moment...</title><body>Checking your browser "
                    "before accessing. cf-chl </body></html>"
                ))

        class ShellFetcher:
            def fetch(self, url, **kw):
                return FetchResult(True, url=url, text=(
                    '<html><head><title>磁力狐</title></head><body>'
                    '<script src="app.js"></script></body></html>'
                ))

        tmp = tempfile.TemporaryDirectory()
        try:
            NavCrawler(Storage(tmp.name))
            cf = probe_candidate("https://cf.test", CfFetcher(), "测试源", set())
            self.assertEqual(cf.status, "failed")
            self.assertIn("反爬", cf.reason)
            shell = probe_candidate("https://shell.test", ShellFetcher(), "测试源", set())
            self.assertEqual(shell.status, "failed")
            self.assertIn("脚本外壳", shell.reason)
        finally:
            tmp.cleanup()

    def test_candidate_scoring_and_junk_filter(self):
        from core.nav_crawler import _looks_like_search_candidate, _score_candidate, extract_links

        # notion.so / xiaokesoso 之类不能因为子串 "so" 拿到磁力站加分
        self.assertLess(
            _score_candidate("https://www.notion.so/product/ai", "直达", "AI 笔记"),
            _score_candidate("https://www.cilimao.test", "磁力猫", "磁力搜索"),
        )
        self.assertFalse(_looks_like_search_candidate("https://www.kuwo.cn", "直达", "酷我音乐"))
        self.assertFalse(_looks_like_search_candidate("https://www.iq.com", "直达", "爱奇艺"))
        self.assertTrue(_looks_like_search_candidate("https://www.cilimao.test", "磁力猫", "磁力搜索"))
        self.assertTrue(_looks_like_search_candidate("https://bt.iaaaaa.com", "Yiove", "磁力搜索"))

        html = (
            '<a href="https://publish.test/">磁力猫发布页</a>'
            '<a href="https://cili.info/">无极磁力</a>'
            '<a href="https://tools.test/aidedesign/bt2mag">在线BT转换工具</a>'
        )
        urls = [u for u, _, _ in extract_links(html, "https://nav.test/")]
        self.assertIn("https://cili.info", urls)
        self.assertNotIn("https://publish.test", urls)
        self.assertNotIn("https://tools.test/aidedesign/bt2mag", urls)

    def test_failure_reason_summary(self):
        from core.nav_crawler import _summarize_probe_failure

        self.assertIn("人机验证", _summarize_probe_failure(["Cloudflare 人机验证/拦截页", "页面无磁力结果"]))
        self.assertIn("403/429", _summarize_probe_failure(["HTTP 403", "HTTP 429"]))
        self.assertIn("JS", _summarize_probe_failure(["页面像是 JS 动态渲染，静态请求里没有磁力结果"]))
        self.assertIn("超时", _summarize_probe_failure(["请求超时", "请求超时"]))

    def test_crawl_end_to_end_adds_site(self):
        """导航页 → 自动探测目标站 → 写入 sites.json → 聚合搜索拿到结果。"""
        from http.server import BaseHTTPRequestHandler, HTTPServer

        from core.nav_crawler import NavConfig, NavCrawler, NavSource

        class NavHandler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                if self.path == "/nav.html":
                    port = self.server.server_port
                    body = f'<html><body><a href="http://localhost:{port}">本地测试站</a></body></html>'.encode("utf-8")
                else:
                    body = b"<html><title>Local Target</title></html>"
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self):
                size = int(self.headers.get("Content-Length", "0"))
                payload = self.rfile.read(size).decode("utf-8", "replace")
                # 真搜索接口才按关键词给结果：乱写关键词（探测复核用 zzqx9v7k）返回空，其它返回数据
                rows = []
                if "zzqx9v7k" not in payload:
                    rows = [
                        {"name_simple": "爬引测试资源 1080p", "infohash": "d" * 40, "size": "2048"}
                    ]
                body = json.dumps({
                    "data": {"infos": {"torrent": rows}}
                }, ensure_ascii=False).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        server = HTTPServer(("127.0.0.1", 0), NavHandler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        tmp = tempfile.TemporaryDirectory()
        try:
            storage = Storage(tmp.name)
            crawler = NavCrawler(storage)
            cfg = NavConfig(auto_update=False, auto_add=True)
            cfg.sources.append(NavSource(
                name="本地导航", url=f"http://127.0.0.1:{server.server_port}/nav.html",
                max_sites=5,
            ))
            crawler.save_config(cfg)
            report = crawler.crawl()
            self.assertEqual(report["candidates"], 1)
            self.assertEqual(report["added"], 1)
            sites = storage.load_sites()
            self.assertEqual(len(sites), 1)
            outcomes = SearchEngine(storage.load_settings()).search("爬引", sites)
            got = [r for oc in outcomes for r in oc.results]
            self.assertEqual(len(got), 1)
            self.assertIn("爬引测试资源", got[0].title)
            self.assertIn("magnet:?xt=urn:btih:" + "d" * 40, got[0].magnet)
        finally:
            server.shutdown()
            server.server_close()
            tmp.cleanup()


    def test_source_rules_include_exclude_and_block_hosts(self):
        from core.nav_crawler import NavSource, _host_blocked, extract_links

        html = (
            "<html><body>"
            '<div><a href="https://news.example.com">今日资讯</a></div>'
            '<div><a href="https://cilia.test">磁力搜索站</a></div>'
            '<div><a href="https://btsite.test">BT种子下载</a></div>'
            '<div><a href="https://movie.test">最新影视</a></div>'
            "</body></html>"
        )
        # 没设规则时按内置规则走：影视等杂站被跳过
        names = [x[1] for x in extract_links(html, "https://nav.test/")]
        self.assertIn("磁力搜索站", names)
        self.assertNotIn("最新影视", names)
        # include 是严格模式：只留规则命中的，不再看站名
        strict = extract_links(html, "https://nav.test/", include="磁力搜索|BT种子")
        self.assertEqual([x[1] for x in strict], ["磁力搜索站", "BT种子下载"])
        # exclude 命中的直接丢掉
        kept = [x[1] for x in extract_links(html, "https://nav.test/", exclude="BT种子")]
        self.assertIn("磁力搜索站", kept)
        self.assertNotIn("BT种子下载", kept)
        # 全局剔除名单按主机匹配，含子域名
        self.assertTrue(_host_blocked("https://m.pushbt.top/x", ["m.pushbt.top"]))
        self.assertTrue(_host_blocked("https://www.cilihezi.top/", ["cilihezi.top"]))
        self.assertFalse(_host_blocked("https://cili.info/", ["cilihezi.top", "cili.uk"]))
        # 规则正则写错要在保存时报错，而不是悄悄失效
        with self.assertRaises(ValueError):
            NavSource.from_dict({"name": "x", "url": "https://x.test/", "include": "磁力["})
        src = NavSource.from_dict({
            "name": "x", "url": "https://x.test/", "include": "磁力", "exclude": "影视",
        })
        self.assertEqual(NavSource.from_dict(src.to_dict()).include, "磁力")
        self.assertEqual(NavSource.from_dict(src.to_dict()).exclude, "影视")

    def test_crawl_applies_rules_and_blocks_useless_hosts(self):
        from core.fetcher import FetchResult
        from core.nav_crawler import NavConfig, NavCrawler, NavSource

        class FakeFetcher:
            def __init__(self):
                self.probed: list[str] = []

            def fetch(self, url, **kw):
                if url == "https://nav.test/":
                    return FetchResult(True, url=url, text=(
                        "<html><body>"
                        '<div><a href="https://blocked.test/">磁力甲</a></div>'
                        '<div><a href="https://junk.test/">影视大全</a></div>'
                        '<div><a href="https://good.test/">某某入口</a></div>'
                        "</body></html>"
                    ))
                self.probed.append(url)
                return FetchResult(False, url=url, status=500, error="HTTP 500")

        tmp = tempfile.TemporaryDirectory()
        try:
            storage = Storage(tmp.name)
            fetcher = FakeFetcher()
            crawler = NavCrawler(storage, fetcher)
            cfg = NavConfig(auto_update=False, auto_add=True)
            cfg.block_hosts.append("blocked.test")
            cfg.sources.append(NavSource(
                name="本地导航", url="https://nav.test/",
                include="磁力甲|某某入口",  # 严格规则：只认这两个入口
            ))
            crawler.save_config(cfg)
            report = crawler.crawl()
            self.assertEqual(report["candidates"], 1)  # 剔除名单里的那条不进候选
            self.assertEqual(report["probed"], 1)
            self.assertTrue(all("good.test" in u for u in fetcher.probed))
            self.assertFalse(any("junk.test" in u or "blocked.test" in u for u in fetcher.probed))
        finally:
            tmp.cleanup()

    def test_probe_rejects_page_that_ignores_keyword(self):
        """不管搜什么都吐同一批结果的排行榜页，不能当成搜索站。"""
        from core.fetcher import FetchResult
        from core.nav_crawler import NavCrawler, probe_candidate

        class IgnoreFetcher:
            def fetch(self, url, **kw):
                if url in ("https://fake-search.test", "https://fake-search.test/"):
                    return FetchResult(True, url=url, text=(
                        '<html><title>排行榜</title><form action="/search" method="get">'
                        '<input name="q" type="text"></form></html>'
                    ))
                return FetchResult(True, url=url, text=(
                    '<html><body><a href="magnet:?xt=urn:btih:' + "a" * 40 + '">'
                    "热门大片 1080p</a></body></html>"
                ))

        tmp = tempfile.TemporaryDirectory()
        try:
            NavCrawler(Storage(tmp.name))
            found = probe_candidate("https://fake-search.test", IgnoreFetcher(), "测试源", set())
            self.assertEqual(found.status, "failed")
            self.assertIn("与关键词无关", found.reason)
        finally:
            tmp.cleanup()

    def test_migrates_old_nav_config_and_drops_retired_sources(self):
        from core.nav_crawler import NAV_CONFIG_VERSION, NavCrawler

        tmp = tempfile.TemporaryDirectory()
        try:
            storage = Storage(tmp.name)
            crawler = NavCrawler(storage)
            old = {
                "version": 1,
                "auto_add": False,
                "check_interval_minutes": 45,
                "sources": [
                    {"name": "张飞灯塔·磁力搜索索引",
                     "url": "https://zhangfeidezhu.com/lighthouse/search-index.json",
                     "enabled": False},
                    {"name": "磁力盒子导航", "url": "https://www.cilihezi.top/", "enabled": True},
                    {"name": "我自己加的", "url": "https://my-nav.test/", "enabled": True},
                ],
                "block_hosts": ["old.test"],
            }
            crawler.config_path.write_text(json.dumps(old, ensure_ascii=False), encoding="utf-8")
            cfg = crawler.load_config()
            urls = [s.url for s in cfg.sources]
            self.assertNotIn("https://www.cilihezi.top/", urls)  # 空壳导航源被去掉
            self.assertIn("https://my-nav.test/", urls)  # 用户自建源保留
            zhangfei = next(s for s in cfg.sources if "search-index.json" in s.url)
            self.assertEqual(zhangfei.include, "磁力搜索")  # 套用默认规则
            self.assertFalse(zhangfei.enabled)  # 启停状态保留
            self.assertIn("old.test", cfg.block_hosts)
            self.assertTrue(any("cilihezi.top" in h for h in cfg.block_hosts))
            self.assertFalse(cfg.auto_add)  # 其它开关保留
            saved = json.loads(crawler.config_path.read_text(encoding="utf-8"))
            self.assertEqual(saved["version"], NAV_CONFIG_VERSION)
        finally:
            tmp.cleanup()


class ResultCacheTests(unittest.TestCase):
    def test_save_load_and_clear(self):
        from core.models import MagnetResult
        from core.result_cache import ResultCache

        tmp = tempfile.TemporaryDirectory()
        try:
            cache = ResultCache(tmp.name)
            self.assertIsNone(cache.load())
            rows = [
                MagnetResult(f"资源 {i}", magnet="magnet:?xt=urn:btih:" + f"{i:040x}", site="测试站")
                for i in range(3)
            ]
            self.assertTrue(cache.save("汉服", rows, completed=False, pages=2))
            got = cache.load()
            self.assertEqual(got["keyword"], "汉服")
            self.assertEqual(got["pages"], 2)
            self.assertFalse(got["completed"])
            self.assertEqual([r.title for r in got["results"]], [r.title for r in rows])
            self.assertEqual(got["results"][2].infohash, rows[2].infohash)
            self.assertTrue(cache.save("汉服", rows, completed=True, pages=5))
            self.assertTrue(cache.load()["completed"])
            cache.clear()
            self.assertIsNone(cache.load())
        finally:
            tmp.cleanup()

    def test_disabled_cache_does_not_write(self):
        from core.result_cache import ResultCache

        tmp = tempfile.TemporaryDirectory()
        try:
            cache = ResultCache(tmp.name, enabled=False)
            self.assertFalse(cache.save("测试", []))
            self.assertFalse(cache.path.exists())
        finally:
            tmp.cleanup()


class ProxyAndFetcherFallbackTests(unittest.TestCase):
    def test_proxy_helpers(self):
        from core.proxy import normalize_proxy, parse_proxy

        self.assertEqual(normalize_proxy("127.0.0.1:7890"), "http://127.0.0.1:7890")
        self.assertEqual(normalize_proxy("http://127.0.0.1:7890"), "http://127.0.0.1:7890")
        self.assertEqual(normalize_proxy(""), "")
        self.assertEqual(parse_proxy("http://127.0.0.1:7890"), ("127.0.0.1", 7890))
        self.assertIsNone(parse_proxy(""))
        self.assertIsNone(parse_proxy("not a proxy"))

    def test_proxy_check_unreachable_and_cache(self):
        from unittest import mock

        from core import proxy as proxy_mod

        proxy_mod.clear_proxy_cache()
        try:
            ok, msg = proxy_mod.check_proxy("http://127.0.0.1:1", timeout=0.3)
            self.assertFalse(ok)
            self.assertIn("连不上代理", msg)
            self.assertFalse(proxy_mod.check_proxy("", timeout=0.3)[0])
            with mock.patch.object(proxy_mod, "check_proxy", return_value=(True, "代理可用")) as patched:
                self.assertEqual(proxy_mod.proxy_status("http://127.0.0.1:7890"), (True, "代理可用"))
                self.assertEqual(proxy_mod.proxy_status("http://127.0.0.1:7890"), (True, "代理可用"))
                self.assertEqual(patched.call_count, 1)  # 5 分钟内走缓存
                proxy_mod.proxy_status("http://127.0.0.1:7890", refresh=True)
                self.assertEqual(patched.call_count, 2)
        finally:
            proxy_mod.clear_proxy_cache()


class FetcherFallbackTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = HTTPServer(("127.0.0.1", 0), _Handler)
        cls.base = f"http://127.0.0.1:{cls.server.server_port}"
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def test_proxy_broken_falls_back_to_direct(self):
        from unittest import mock

        from core.proxy import clear_proxy_cache

        clear_proxy_cache()
        # 代理预检说可用，但实际连不上（端口 1），应自动改用直连拿到结果
        settings = AppSettings(proxy="http://127.0.0.1:1", proxy_fallback=True, timeout=2)
        fetcher = Fetcher(settings)
        with mock.patch("core.fetcher.proxy_status", return_value=(True, "代理可用")):
            self.assertEqual(fetcher._routes(), [(True, "代理"), (False, "直连")])
            res = fetcher.fetch(self.base + "/gbk", retries=0, verify=False)
        self.assertTrue(res.ok, res.error)
        self.assertIn("中文编码测试", res.text)

    def test_precheck_failed_uses_direct_only(self):
        from unittest import mock

        settings = AppSettings(proxy="http://127.0.0.1:1", proxy_fallback=True, timeout=2)
        fetcher = Fetcher(settings)
        with mock.patch("core.fetcher.proxy_status", return_value=(False, "连不上代理")):
            self.assertEqual(fetcher._routes(), [(False, "直连")])
            res = fetcher.fetch(self.base + "/", retries=0, verify=False)
        self.assertTrue(res.ok, res.error)

    def test_fallback_disabled_uses_proxy_only(self):
        settings = AppSettings(proxy="http://127.0.0.1:1", proxy_fallback=False, timeout=1)
        fetcher = Fetcher(settings)
        res = fetcher.fetch(self.base + "/", retries=0)
        self.assertFalse(res.ok)
        self.assertIn("代理", res.error)

    def test_settings_proxy_fallback_roundtrip(self):
        tmp = tempfile.TemporaryDirectory()
        try:
            storage = Storage(tmp.name)
            s = AppSettings(proxy="127.0.0.1:7890", proxy_fallback=False)
            storage.save_settings(s)
            loaded = storage.load_settings()
            self.assertEqual(loaded.proxy, "127.0.0.1:7890")
            self.assertFalse(loaded.proxy_fallback)
            self.assertTrue(AppSettings().proxy_fallback)
        finally:
            tmp.cleanup()


class PreviewTests(unittest.TestCase):
    def test_fetch_preview_parses_metadata(self):
        from unittest import mock

        from core.preview import fetch_preview

        class FakeResp:
            def raise_for_status(self):
                return None

            def json(self):
                return {
                    "error": "",
                    "type": "FOLDER",
                    "file_type": "folder",
                    "name": "演示资源 4K",
                    "size": 276445467,
                    "count": 3,
                    "screenshots": [
                        {"time": 0, "screenshot": "https://img.test/1.jpg"},
                        {"time": 0, "screenshot": "https://img.test/2.jpg"},
                    ],
                }

        magnet = "magnet:?xt=urn:btih:" + HASH1
        with mock.patch("core.preview.requests.get", return_value=FakeResp()) as get:
            info = fetch_preview(magnet, proxy="127.0.0.1:7890")
        self.assertTrue(info.ok)
        self.assertEqual(info.name, "演示资源 4K")
        self.assertEqual(info.type_text, "文件夹 / 合集")
        self.assertEqual(info.count, 3)
        self.assertEqual(len(info.screenshots), 2)
        self.assertIn("MB", info.size_text)
        kwargs = get.call_args.kwargs
        self.assertEqual(kwargs["params"]["url"], magnet)
        self.assertEqual(kwargs["proxies"]["https"], "http://127.0.0.1:7890")

    def test_fetch_preview_errors(self):
        from unittest import mock

        from core.preview import PreviewInfo, fetch_preview

        class ErrResp:
            def raise_for_status(self):
                return None

            def json(self):
                return {"error": "resource not found"}

        with mock.patch("core.preview.requests.get", return_value=ErrResp()):
            bad = fetch_preview("magnet:?xt=urn:btih:" + HASH1)
        self.assertFalse(bad.ok)
        self.assertEqual(bad.error, "resource not found")
        # 不是磁力链接
        self.assertFalse(fetch_preview("https://example.com/x").ok)
        # 网络超时
        import requests

        with mock.patch("core.preview.requests.get", side_effect=requests.exceptions.Timeout()):
            self.assertIn("超时", fetch_preview("magnet:?xt=urn:btih:" + HASH1).error)
        self.assertEqual(PreviewInfo(True, size_bytes=0).size_text, "")

    def test_download_image(self):
        from unittest import mock

        from core.preview import download_image

        class R:
            ok = True
            content = b"PNGDATA"

        with mock.patch("core.preview.requests.get", return_value=R()):
            self.assertEqual(download_image("https://img.test/1.jpg"), b"PNGDATA")
        with mock.patch("core.preview.requests.get", side_effect=RuntimeError("x")):
            self.assertEqual(download_image("https://img.test/1.jpg"), b"")
        self.assertEqual(download_image(""), b"")


class ExportTests(unittest.TestCase):
    def test_export_csv_and_json(self):
        import csv

        from core.export import CSV_HEADERS, export_csv, export_json
        from core.models import MagnetResult
        from core.ranking import ensure_scores

        rows = [
            MagnetResult(
                "流浪地球 2023 1080p.mkv",
                magnet="magnet:?xt=urn:btih:" + HASH1,
                size="4.2 GB",
                date="2026-12-01",
                site="磁力猫",
                detail_url="https://example.com/d/1",
                source_url="https://example.com/s?q=a",
            ),
            MagnetResult("无磁力预告.mp4", size="100 MB", date="", site="乙站"),
        ]
        ensure_scores(rows, "流浪地球")
        tmp = tempfile.TemporaryDirectory()
        try:
            csv_path = Path(tmp.name) / "out.csv"
            self.assertEqual(export_csv(csv_path, rows), 2)
            self.assertTrue(csv_path.read_bytes().startswith(b"\xef\xbb\xbf"))  # Excel 需要的 BOM
            with open(csv_path, encoding="utf-8-sig", newline="") as f:
                got = list(csv.reader(f))
            self.assertEqual(got[0], CSV_HEADERS)
            self.assertEqual(got[1][0], "流浪地球 2023 1080p.mkv")
            self.assertEqual(got[1][1], rows[0].magnet)
            self.assertEqual(got[1][2], "MKV")
            self.assertEqual(got[1][3], "4.2 GB")
            self.assertEqual(got[1][5], "磁力猫")
            self.assertEqual(got[1][7], "https://example.com/d/1")
            self.assertEqual(got[2][2], "MP4")

            json_path = Path(tmp.name) / "sub" / "out.json"
            self.assertEqual(export_json(json_path, rows, keyword="流浪地球"), 2)
            data = json.loads(json_path.read_text(encoding="utf-8"))
            self.assertEqual(data["keyword"], "流浪地球")
            self.assertEqual(data["count"], 2)
            self.assertEqual(data["results"][0]["format"], "MKV")
            self.assertEqual(data["results"][0]["site"], "磁力猫")
            self.assertIsNotNone(data["results"][0]["relevance"])
            self.assertEqual(data["results"][1]["magnet"], "")
        finally:
            tmp.cleanup()


class DedupeTests(unittest.TestCase):
    def _r(self, title, *, size="", site="甲站", infohash="", magnet=""):
        from core.models import MagnetResult

        return MagnetResult(
            title=title, magnet=magnet or (f"magnet:?xt=urn:btih:{infohash}" if infohash else ""),
            size=size, site=site,
        )

    def test_same_hash_merges_and_records_sources(self):
        from core.dedupe import ResultMerger

        m = ResultMerger()
        a = self._r("流浪地球 2019 1080p.mkv", size="20 GB", site="甲站", infohash="a" * 40)
        b = self._r("完全不同的标题", size="1 GB", site="乙站", infohash="a" * 40)
        self.assertIsNone(m.add(a))
        hit = m.add(b)
        self.assertIs(hit, a)
        self.assertEqual(a.extra["merged_count"], 2)
        self.assertEqual(a.extra["merged_sites"], ["甲站", "乙站"])

    def test_same_name_merges_ignoring_case_extension_and_punctuation(self):
        from core.dedupe import ResultMerger, normalize_title

        self.assertEqual(
            normalize_title("流浪地球.2019.1080p.mkv"),
            normalize_title("流浪地球 2019 1080P.mp4"),
        )
        m = ResultMerger()
        a = self._r("流浪地球.2019.1080p.mkv", size="20.0 GB", site="甲站", infohash="b" * 40)
        b = self._r("流浪地球 2019 1080P.mp4", size="8.0 GB", site="乙站", infohash="c" * 40)
        self.assertIsNone(m.add(a))
        self.assertIs(m.add(b), a)  # 同名合并，大小不同也合并
        self.assertEqual(a.extra["merged_titles"], ["流浪地球 2019 1080P.mp4"])

    def test_similar_name_and_close_size_fully_merges(self):
        from core.dedupe import ResultMerger

        m = ResultMerger()
        a = self._r("流浪地球2 4K HDR 国语中字.mkv", size="20.0 GB", site="甲站", infohash="d" * 40)
        b = self._r("流浪地球2 4K HDR 国语中字 修正版.mkv", size="20.3 GB", site="乙站", infohash="e" * 40)
        c = self._r("流浪地球2 4K HDR 国语中字 蓝光原盘.mkv", size="7.0 GB", site="丙站", infohash="f" * 40)
        self.assertIsNone(m.add(a))
        self.assertIs(m.add(b), a)  # 名字相近 + 大小相差 1.5%，合并
        self.assertIsNone(m.add(c))  # 名字相近但大小差太远，不合并
        self.assertEqual(a.extra["merged_count"], 2)
        self.assertEqual(a.extra["merged_sites"], ["甲站", "乙站"])

    def test_similar_name_but_different_size_stays_separate(self):
        from core.dedupe import ResultMerger

        m = ResultMerger()
        a = self._r("流浪地球2 4K HDR 国语中字.mkv", size="20.0 GB", site="甲站", infohash="1" * 40)
        b = self._r("流浪地球2 4K HDR 国语中字 修正版.mkv", size="8.0 GB", site="乙站", infohash="2" * 40)
        self.assertIsNone(m.add(a))
        self.assertIsNone(m.add(b))  # 名字像但大小差太远，算两个资源

    def test_short_names_do_not_fuzzy_merge(self):
        from core.dedupe import ResultMerger

        m = ResultMerger()
        a = self._r("流浪地球.mkv", size="20.0 GB", site="甲站", infohash="3" * 40)
        b = self._r("流浪地球2.mkv", size="20.1 GB", site="乙站", infohash="4" * 40)
        self.assertIsNone(m.add(a))
        self.assertIsNone(m.add(b))  # 续集名字短，不做模糊合并

    def test_unknown_sizes_only_merge_exact_names(self):
        from core.dedupe import ResultMerger

        m = ResultMerger()
        a = self._r("流浪地球2 4K HDR 国语中字版", size="", site="甲站", infohash="5" * 40)
        b = self._r("流浪地球2 4K HDR 国语中字版 修正", size="", site="乙站", infohash="6" * 40)
        c = self._r("三体 全集 1080p", size="", site="丙站", infohash="7" * 40)
        d = self._r("三体.全集.1080P.mkv", size="", site="丁站", infohash="8" * 40)
        self.assertIsNone(m.add(a))
        self.assertIsNone(m.add(b))  # 名字像但都没有大小，不确定是不是同一份，不合并
        self.assertIsNone(m.add(c))
        self.assertIs(m.add(d), c)  # 归一化后同名，照常合并

    def test_dedupe_results_uses_smart_rules(self):
        from core.engine import SiteSearchOutcome

        oc1 = SiteSearchOutcome("甲站", True, [self._r("流浪地球 2019 1080p.mkv", size="20.0 GB", infohash="9" * 40)])
        oc2 = SiteSearchOutcome("乙站", True, [self._r("流浪地球.2019.1080P.mp4", size="19.5 GB", infohash="0" * 40)])
        merged = dedupe_results([oc1, oc2])
        self.assertEqual(len(merged), 1)
        self.assertEqual(merged[0].extra["merged_count"], 2)


    def test_detail_info_clm_base64_and_wuji_table(self):
        from urllib.parse import quote

        from core.detail_info import fetch_detail_content, parse_detail_html
        from core.fetcher import FetchResult
        from core.models import MagnetResult

        ih = "b98b98ef9824819bdcf23937deefb7b7bcda97f1"
        inner = (
            '<div class="Information_content_container">'
            f'<h1 class="Information_title">流浪地球HD国语中字.mkv</h1>'
            f'<a class="Information_magnet" href="magnet:?xt=urn:btih:{ih.upper()}">magnet:?xt=urn:btih:{ih.upper()}</a>'
            '<div class="Information_info_wrapper"><div class="Information_l_content">'
            '文件数目：<b>2个文件</b><br/>文件大小：<b>1.07 GB</b><br/>收录时间：<b>2019-02-07</b><br/>访问次数：<b>24157</b>'
            '</div></div><div class="Information_files_wrapper"><ul class="File_list">'
            '<li><div class="File_list_info">流浪地球HD国语中字.mkv<div class="File_btn">1.05 GB</div></div></li>'
            '<li><div class="File_list_info">海报.jpg<div class="File_btn">289.14 KB</div></div></li>'
            '</ul></div></div>'
        )
        b64 = base64.b64encode(quote(inner, safe="").encode("utf-8")).decode()
        clm_html = f'<html><body><div id="s"></div><script>document.getElementById("s").innerHTML=decodeURIComponent(window.atob("{b64}"));</script></body></html>'
        c1 = parse_detail_html(clm_html, "https://clm.example/info/1")
        self.assertTrue(c1.from_site)
        self.assertEqual(c1.title, "流浪地球HD国语中字.mkv")
        self.assertEqual(len(c1.files), 2)
        self.assertEqual(c1.files[0].path, "流浪地球HD国语中字.mkv")
        self.assertEqual(c1.files[0].size_text, "1.05 GB")
        self.assertGreater(c1.files[1].size_bytes, 0)
        self.assertEqual(c1.infohash, ih)
        self.assertEqual(c1.date_text, "2019-02-07")
        self.assertEqual(c1.file_count, 2)

        # 无极 table.file-list：带链接的「相关资源」表不能被当成内部文件
        wuji_html = f'''<html><body>
        <dl><dt>种子特征码 :</dt><dd>{"d4383e06f4e8cb024a626be049206c738821f2aa"}</dd>
        <dt>大小 :</dt><dd>26.02 GB</dd><dt>发布日期 :</dt><dd>2026-09-25 12:54:59</dd></dl>
        <table class="table table-hover file-list"><thead><tr><th>文件 ( 2 )</th><th class="th-size">大小</th></tr></thead>
        <tbody><tr><td>目录/正片.mkv</td><td class="td-size">26 GB</td></tr>
        <tr><td>目录/宣传.mp4</td><td class="td-size">289.14 KB</td></tr></tbody></table>
        <h4>相关资源:</h4><table class="table file-list"><tbody>
        <tr><td><a href="/!other1">另一个资源</a></td><td class="td-size">1.5 GB</td></tr></tbody></table>
        </body></html>'''
        c2 = parse_detail_html(wuji_html, "https://cili.example/!abc")
        self.assertEqual(len(c2.files), 2)
        self.assertEqual(c2.files[0].path, "目录/正片.mkv")
        self.assertEqual(c2.infohash, "d4383e06f4e8cb024a626be049206c738821f2aa")
        self.assertEqual(c2.file_count, 2)

        class FakeFetcher:
            def __init__(self, ok=True):
                self.ok = ok
            def fetch(self, url, **kw):
                if not self.ok:
                    return FetchResult(ok=False, url=url, error="HTTP 403")
                return FetchResult(ok=True, url=url, final_url=url, status=200, text=clm_html)

        r = MagnetResult("原题名", detail_url="https://clm.example/info/1")
        out = fetch_detail_content(r, None, FakeFetcher(ok=True))
        self.assertEqual(len(out.files), 2)
        self.assertTrue(r.magnet.lower().startswith("magnet:"))
        # 第二次请求走缓存（即使站点挂了也能打开）
        out2 = fetch_detail_content(r, None, FakeFetcher(ok=False))
        self.assertEqual(len(out2.files), 2)

        # 无详情页的接口站结果：给出说明与文件总数，不报错
        r3 = MagnetResult("接口站资源", size="2 GB", extra={"file_count": 6})
        out3 = fetch_detail_content(r3, None, FakeFetcher(ok=False))
        self.assertFalse(out3.from_site)
        self.assertEqual(out3.file_count, 6)
        self.assertIn("文件总数", out3.note)


if __name__ == "__main__":
    unittest.main(verbosity=2)
