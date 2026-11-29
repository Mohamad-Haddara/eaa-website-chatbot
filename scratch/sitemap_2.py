"""A small Scrapy spider to watch, step by step, how sitemap crawling works.

It does what your project's RobotsSpider and SiteSpider do, in one file, and prints each step:
1. Read robots.txt: its rules, its Crawl-delay and its "Sitemap:" lines.
2. Read every sitemap file, following sitemap indexes down to the page lists.
3. Print the pages the sitemaps list (url + lastmod).
4. Download the first few pages robots.txt allows; print each page's title and main text.

Run it:
    python demo_site.py                               (terminal 1: a test site on your computer)
    python sitemap_spider.py http://127.0.0.1:8000    (terminal 2)

    python sitemap_spider.py https://www.educationaboveall.org --max-pages 3

The pages it downloads are also saved to pages.json, in the folder you run it from.
Needs Scrapy 2.13 or newer: pip install scrapy defusedxml trafilatura

A "SOCKS support in urllib3" warning at the start is harmless: trafilatura looks for an optional
proxy library. `pip install pysocks` makes it go away.
"""

from __future__ import annotations

import argparse
import gzip
import io
from collections.abc import AsyncIterator, Iterable, Iterator
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

import scrapy
import trafilatura
from defusedxml import ElementTree
from protego import Protego
from scrapy.crawler import CrawlerProcess
from scrapy.http import Response, TextResponse
from twisted.python.failure import Failure

USER_AGENT = "EAA-Sitemap-Test/1.0"  # str: the name robots.txt rules are matched against
MAX_SITEMAP_FILES = 50  # int: stop following sitemap indexes after this many files
MAX_SITEMAP_BYTES = 50 * 1024 * 1024  # int: 50 MB, the largest sitemap the sitemap standard allows
CHUNK_SIZE = 1024 * 1024  # int: unzip 1 MB at a time
SHOW_PAGES = 20  # int: how many of the listed pages to print


@dataclass
class SitemapEntry:
    """One page listed in a sitemap."""

    url: str  # the page address, from <loc>
    lastmod: str | None = None  # the date in <lastmod>, if the sitemap gives one


# --- reading sitemap files (the same jobs as in your crawler/sitemap.py) -------------------------


def _local(tag: str) -> str:
    """Return an XML tag name without its namespace.

    Example: _local("{http://www.sitemaps.org/schemas/sitemap/0.9}loc") -> "loc"
    """
    parts = tag.rsplit("}", 1)  # list[str]: ["{http://...", "loc"], or ["loc"] when there's no namespace
    return parts[-1]


def _gunzip_limited(data: bytes, limit: int) -> bytes:
    """Return gzip `data` decompressed, or raise ValueError if it grows past `limit` bytes."""
    out = bytearray()  # bytearray: the unzipped bytes so far; grows in place
    compressed = io.BytesIO(data)  # BytesIO: makes the bytes in memory behave like an open file

    try:
        with gzip.GzipFile(fileobj=compressed) as stream:  # GzipFile: unzips while you read from it
            while True:
                chunk = stream.read(CHUNK_SIZE)  # bytes: up to 1 MB of unzipped data

                if not chunk:
                    break  # b"" (empty): the whole file is unzipped

                out += chunk

                if len(out) > limit:
                    raise ValueError(f"sitemap is over {limit} bytes once unzipped")
    except EOFError as exc:
        raise ValueError(f"gzip file is cut off: {exc}") from exc

    return bytes(out)


def parse_sitemap_xml(data: bytes) -> tuple[list[SitemapEntry], list[str]]:
    """Parse one sitemap file; return (pages, child sitemap URLs).

    Same job as parse_sitemap() in your crawler/sitemap.py. A <urlset> lists pages, and a
    <sitemapindex> lists more sitemap files. Raises ValueError if it isn't a valid, safe sitemap.
    """
    if data[:2] == b"\x1f\x8b":  # the first two bytes of every gzip file
        data = _gunzip_limited(data, MAX_SITEMAP_BYTES)

    try:
        root = ElementTree.fromstring(data)  # Element: the root tag, <urlset> or <sitemapindex>
    except Exception as exc:  # bad XML, or defusedxml refusing an XML bomb
        raise ValueError(f"invalid sitemap XML: {exc}") from exc

    kind = _local(root.tag)  # str: "urlset" or "sitemapindex"
    if kind not in ("urlset", "sitemapindex"):
        raise ValueError(f"not a sitemap: the file starts with <{kind}>")

    pages: list[SitemapEntry] = []
    children: list[str] = []

    for item in root:  # Element: one <url> (in a urlset) or <sitemap> (in a sitemapindex)
        values: dict[str, str] = {}  # e.g. {"loc": "https://...", "lastmod": "2026-10-01"}
        for child in item:
            text = child.text  # str | None
            if text is None:
                text = ""
            values[_local(child.tag)] = text.strip()

        loc = values.get("loc", "")  # str: the address in <loc>
        if loc == "":
            continue  # no <loc>: nothing to use

        if kind == "sitemapindex":
            children.append(loc)
        else:
            lastmod = values.get("lastmod")  # str | None
            if lastmod == "":
                lastmod = None
            pages.append(SitemapEntry(url=loc, lastmod=lastmod))

    return pages, children


# --- the spider ---------------------------------------------------------------------------------


class SitemapTestSpider(scrapy.Spider):
    """Reads one site's robots.txt and sitemaps, then downloads a few of its pages."""

    name = "sitemap_test"

    # dict[str, Any]: Scrapy settings for this spider only
    custom_settings = {
        "USER_AGENT": USER_AGENT,
        "ROBOTSTXT_OBEY": False,  # robots.txt is read and checked below with Protego, like your RobotsRules
        "CONCURRENT_REQUESTS_PER_DOMAIN": 1,  # one request at a time, so the steps are easy to follow
        "SCHEDULER_MEMORY_QUEUE": "scrapy.squeues.FifoMemoryQueue",  # first yielded, first downloaded
        "DOWNLOAD_TIMEOUT": 20,
        "RETRY_TIMES": 1,
        "CLOSESPIDER_TIMEOUT": 300,  # stop after 5 minutes, whatever happens
        "TELNETCONSOLE_ENABLED": False,
        "LOG_LEVEL": "WARNING",  # hide Scrapy's own logs, so the prints are easy to read
    }

    def __init__(self, site: str, max_pages: int = 20, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.site = site.rstrip("/")  # str: e.g. "https://www.educationaboveall.org"
        self.host = urlsplit(self.site).netloc  # str: e.g. "www.educationaboveall.org"
        self.max_pages = max_pages  # int: how many pages to download after the sitemaps
        self.robots: Protego | None = None  # the parsed robots.txt; None = no robots.txt, so no rules
        self.pending = 0  # int: sitemap files requested and not answered yet
        self.sitemap_files: set[str] = set()  # sitemap files already requested
        self.entries: list[SitemapEntry] = []  # every page listed, without duplicates
        self.listed: set[str] = set()  # the urls in `entries`, to spot duplicates quickly
        self.errors: list[str] = []  # e.g. "https://x.org/sitemap.xml: HTTP 503"
        self.downloaded = 0  # int: pages downloaded

    # --- 1. robots.txt ----------------------------------------------------------------------------

    async def start(self) -> AsyncIterator[scrapy.Request]:
        """Yield the first request: the site's robots.txt."""
        print(f"\n1. robots.txt: {self.site}/robots.txt")
        yield scrapy.Request(
            f"{self.site}/robots.txt",
            callback=self.parse_robots,
            errback=self.robots_failed,
            meta={"handle_httpstatus_all": True},  # 404, 503... also go to parse_robots
            dont_filter=True,
        )

    def parse_robots(self, response: Response) -> Iterator[scrapy.Request]:
        """Read the rules and the "Sitemap:" lines; yield a request for each sitemap file."""
        sitemaps: list[str] = []

        if response.status == 200:
            if isinstance(response, TextResponse):
                text = response.text
            else:
                text = response.body.decode("utf-8", "replace")

            self.robots = Protego.parse(text)
            sitemaps = list(self.robots.sitemaps)  # list[str]: Protego gives an iterator
            crawl_delay = self.robots.crawl_delay(USER_AGENT)  # float | None
            delay = self.settings.getfloat("DOWNLOAD_DELAY")  # float: the seconds set with --delay
            print(f"   HTTP 200. Sitemap lines: {sitemaps}. Crawl-delay: {crawl_delay}")

            if crawl_delay is not None and crawl_delay > delay:
                # Scrapy reads Crawl-delay but never applies it (your project's RobotsSpider does)
                print(f"   This spider waits {delay} s. Run it again with --delay {crawl_delay}")
                return

        elif 400 <= response.status < 500 and response.status != 429:
            print(f"   HTTP {response.status}: there's no robots.txt, so everything is allowed")

        else:
            print(f"   HTTP {response.status}: robots.txt can't be read, so nothing is crawled")
            return

        if not sitemaps:
            sitemaps = [f"{self.site}/sitemap.xml"]
            print(f"   No Sitemap lines: trying {sitemaps[0]}")

        print("\n2. Sitemaps")
        yield from self._sitemap_requests(sitemaps)

    def robots_failed(self, failure: Failure) -> None:
        """robots.txt couldn't be downloaded at all (timeout, connection refused, unknown host)."""
        print(f"   Download failed: {failure.getErrorMessage()}. Nothing is crawled")

    # --- 2. sitemaps ------------------------------------------------------------------------------

    def _sitemap_requests(self, urls: Iterable[str]) -> Iterator[scrapy.Request]:
        """Yield a request for each sitemap file in `urls` that wasn't requested yet."""
        for url in urls:
            if url in self.sitemap_files:
                continue  # already requested: indexes can list a file twice

            if len(self.sitemap_files) >= MAX_SITEMAP_FILES:
                self.errors.append(f"{url}: not read, over {MAX_SITEMAP_FILES} sitemap files")
                continue

            self.sitemap_files.add(url)
            self.pending += 1
            yield scrapy.Request(
                url,
                callback=self.parse_sitemap,
                errback=self.sitemap_failed,
                meta={"handle_httpstatus_all": True, "download_maxsize": MAX_SITEMAP_BYTES},
                dont_filter=True,
            )

    def parse_sitemap(self, response: Response) -> Iterator[scrapy.Request]:
        """One sitemap file arrived: read it, then ask for its child sitemaps."""
        self.pending -= 1
        children = self.read_sitemap_file(response.url, response.status, response.body)  # list[str]
        yield from self._sitemap_requests(children)

        if self.pending == 0:
            yield from self._page_requests()  # every sitemap is answered: go on to the pages

    def sitemap_failed(self, failure: Failure) -> Iterator[scrapy.Request]:
        """A sitemap file couldn't be downloaded (timeout, refused, too large)."""
        self.pending -= 1
        url = failure.request.url  # str
        self.errors.append(f"{url}: {failure.getErrorMessage()}")
        print(f"   {url}: download failed ({failure.getErrorMessage()})")

        if self.pending == 0:
            yield from self._page_requests()

    def read_sitemap_file(self, url: str, status: int, body: bytes) -> list[str]:
        """Record one sitemap answer; return the child sitemap files to read next.

        Same job as SitemapReader.read() in your crawler/sitemap.py.
        """
        if status != 200:
            self.errors.append(f"{url}: HTTP {status}")
            print(f"   {url}: HTTP {status}, not read")
            return []

        try:
            pages, children = parse_sitemap_xml(body)
        except (ValueError, OSError) as exc:
            self.errors.append(f"{url}: {exc}")
            print(f"   {url}: {exc}")
            return []

        if children:
            print(f"   {url}: sitemap index with {len(children)} child sitemaps")
            return children

        added = 0  # int: pages not listed by an earlier sitemap
        for page in pages:
            if page.url in self.listed:
                continue  # already listed: keep one copy

            self.listed.add(page.url)
            self.entries.append(page)
            added += 1

        print(f"   {url}: {len(pages)} pages ({added} new)")
        return []

    # --- 3. the pages the sitemaps list -------------------------------------------------------------

    def _page_requests(self) -> Iterator[scrapy.Request]:
        """Print the listed pages; yield requests for the first ones robots.txt allows."""
        print(f"\n3. The sitemaps list {len(self.entries)} pages ({len(self.errors)} sitemap errors)")
        for entry in self.entries[:SHOW_PAGES]:
            print(f"   {entry.url}   lastmod: {entry.lastmod}")
        if len(self.entries) > SHOW_PAGES:
            print(f"   ... and {len(self.entries) - SHOW_PAGES} more")

        print(f"\n4. Downloading up to {self.max_pages} pages")
        chosen = 0  # int: page requests yielded so far
        for entry in self.entries:
            if chosen >= self.max_pages:
                break

            if urlsplit(entry.url).netloc != self.host:
                print(f"   skipped, on another site: {entry.url}")
                continue

            if not self._allowed(entry.url):
                print(f"   skipped, blocked by robots.txt: {entry.url}")
                continue

            chosen += 1
            yield scrapy.Request(
                entry.url,
                callback=self.parse_page,
                errback=self.page_failed,
                meta={"handle_httpstatus_all": True},  # a 404 also goes to parse_page
                dont_filter=True,
            )

    def _allowed(self, url: str) -> bool:
        """Return True if robots.txt lets this spider download `url`."""
        if self.robots is None:
            return True  # no robots.txt: everything is allowed
        else:
            return self.robots.can_fetch(url, USER_AGENT)

    # --- 4. download and extract --------------------------------------------------------------------

    def parse_page(self, response: Response) -> Iterator[dict[str, str | None]]:
        """Print the page's title and the start of its main text; yield the page as an item."""
        self.downloaded += 1
        content_type = response.headers.get(b"Content-Type", b"").decode("latin-1")  # str

        if response.status != 200:
            print(f"   HTTP {response.status}: {response.url}")
            return

        if not isinstance(response, TextResponse) or "html" not in content_type.lower():
            print(f"   not an HTML page ({content_type}): {response.url}")
            return

        title = response.css("title::text").get()  # str | None: the <title> text, found with a CSS selector
        lang = response.xpath("/html/@lang").get()  # str | None: e.g. "en" or "ar"
        text = trafilatura.extract(  # str | None: the main text, without menus and footers
            response.text,
            url=response.url,
            include_tables=True,
            favor_precision=True,
        )

        if text is None:
            print(f"   no main text found: {response.url}")
            return

        preview = text[:100].replace("\n", " ")  # str: the first 100 characters, on one line
        print(f"   {response.url}")
        print(f"      title: {title} | lang: {lang} | main text: {len(text)} characters")
        print(f"      {preview}...")
        yield {"url": response.url, "title": title, "lang": lang, "content": text}  # saved to pages.json

    def page_failed(self, failure: Failure) -> None:
        """A page couldn't be downloaded (timeout, connection refused...)."""
        print(f"   download failed: {failure.request.url} ({failure.getErrorMessage()})")

    def closed(self, reason: str) -> None:
        """Scrapy calls this when the crawl ends."""
        print(
            f"\nDone ({reason}): {len(self.sitemap_files)} sitemap files, {len(self.entries)} pages listed, "
            f"{len(self.errors)} sitemap errors, {self.downloaded} pages downloaded"
        )
        for error in self.errors:
            print(f"   sitemap error: {error}")


def main() -> None:
    """Read the command line and run the spider."""
    parser = argparse.ArgumentParser(description="Watch how sitemap crawling works on one site.")
    parser.add_argument("site", help="e.g. http://127.0.0.1:8000 or https://www.educationaboveall.org")
    parser.add_argument("--max-pages", type=int, default=5, help="pages to download after the sitemaps (default 5)")
    parser.add_argument("--delay", type=float, default=1.0, help="seconds between requests (default 1)")
    args = parser.parse_args()  # Namespace: args.site, args.max_pages, args.delay

    process = CrawlerProcess(
        settings={
            "LOG_LEVEL": "WARNING",
            "DOWNLOAD_DELAY": args.delay,  # Scrapy waits this long between two requests to the site
            # where the pages yielded by parse_page go: a JSON file you can open afterwards
            "FEEDS": {"pages.json": {"format": "json", "encoding": "utf8", "indent": 2, "mode": "overwrite"}},
        }
    )
    # these keyword arguments reach SitemapTestSpider.__init__
    process.crawl(SitemapTestSpider, site=args.site, max_pages=args.max_pages)
    process.start()  # blocks until the crawl is done


if __name__ == "__main__":
    main()