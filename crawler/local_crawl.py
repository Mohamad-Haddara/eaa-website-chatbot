"""Test your spiders.py, sitemap.py, reactor.py, extract.py and config.py, with no run.py, no
storage.py and no Azure.

spiders.py imports from crawler/run.py and crawler/storage.py, which you haven't written yet. This
file puts small stand-ins in their place, for this test only (your files aren't changed):
- crawler.run:     CrawlJob, FetchResult, select_urls, plan_fetches, classify_answer, read_page,
                   retry_after_seconds, and LocalPageSync, which saves each page as a JSON file
- crawler.storage: blob_name_for

Everything else that runs is YOUR code: RobotsSpider, SiteSpider and the pipeline (spiders.py),
SitemapReader and RobotsRules (sitemap.py), extract_page (extract.py), ensure_reactor
(reactor.py) and CrawlerSettings (config.py).

Put this file in the project folder, next to crawler/ (not inside it), then run:
    python demo_site.py                                       (terminal 1: the demo site)
    python test_crawler_local.py                              (terminal 2: crawls the demo site)
    python test_crawler_local.py https://www.educationaboveall.org
The pages are saved as JSON files in local-pages/.
"""

from __future__ import annotations

import asyncio
import dataclasses
import hashlib
import json
import logging
import sys
import types
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urldefrag, urlsplit

from config import CrawlerSettings
from extract import Page, extract_page
from sitemap import RobotsRules, SitemapEntry, SitemapReader

OUT = Path("local-pages")  # Path: where the JSON files go
MAX_PAGES = 20  # int: keep test runs small on the real site
TIME_BUDGET = 600.0  # float: seconds before Scrapy stops starting new downloads


# --- stand-in for crawler/storage.py ---------------------------------------------------------------


def blob_name_for(url: str) -> str:
    """Return the file name for a page URL, with the same rule as the project's storage.py."""
    return hashlib.sha256(url.encode("utf-8")).hexdigest()[:40] + ".json"


# --- stand-ins for crawler/run.py ------------------------------------------------------------------


@dataclass
class FetchResult:
    """What happened to one page."""

    url: str
    status: str  # "ok", "too_short", "gone", "not_html", "blocked" or "failed"
    page: Page | None = None  # the extracted text, only when status is "ok"
    detail: str = ""  # the reason, e.g. "HTTP 404"
    fetched_at: float = 0.0  # Unix seconds when the download started


@dataclass
class CrawlReport:
    """The counts for this test run."""

    sitemap_pages: int = 0
    sitemap_errors: list[str] = field(default_factory=list)
    sitemap_truncated: bool = False
    queued: int = 0
    skipped_unchanged: int = 0
    saved: int = 0
    results: dict[str, int] = field(default_factory=dict)  # status -> how many pages got it


class LocalPageSync:
    """Stand-in for run.py's PageSync: saves each "ok" page as a JSON file in a local folder."""

    def __init__(self, folder: Path, report: CrawlReport) -> None:
        self.folder = folder  # Path: e.g. Path("local-pages")
        self.report = report  # CrawlReport
        self.lastmods: dict[str, float | None] = {}  # SiteSpider fills it: {file name: lastmod time}
        self.folder.mkdir(parents=True, exist_ok=True)

    async def handle(self, result: FetchResult) -> None:
        """Called by your PageSyncPipeline for every page result."""
        count = self.report.results.get(result.status, 0)
        self.report.results[result.status] = count + 1

        if result.status != "ok" or result.page is None:
            print(f"   {result.status:<10}{result.url}  ({result.detail})")
            return

        page = result.page  # Page: url, title, text, lang
        data = {  # the same keys the project writes to Blob Storage
            "url": page.url,
            "title": page.title,
            "content": page.text,
            "lang": page.lang,
            "crawled_at": datetime.now(UTC).isoformat(timespec="seconds"),
        }
        path = self.folder / blob_name_for(page.url)  # Path: one file per URL
        path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        self.report.saved += 1
        print(f"   saved     {page.url} -> {path.name} | {page.title} | lang: {page.lang} | {len(page.text)} chars")


@dataclass
class CrawlJob:
    """The same fields as the project's CrawlJob."""

    settings: CrawlerSettings
    robots: dict[str, RobotsRules]  # host -> its robots.txt rules
    sitemap_urls: list[str]  # where reading the sitemaps starts
    existing: dict[str, Any]  # the page files already stored: none in this test
    report: CrawlReport
    sync: LocalPageSync
    reader: SitemapReader = field(default_factory=SitemapReader)
    pages_planned: bool = False
    entries: list[SitemapEntry] = field(default_factory=list)
    planned: list[str] = field(default_factory=list)
    handled: set[str] = field(default_factory=set)
    crashes: list[str] = field(default_factory=list)


def select_urls(entries: list[SitemapEntry], settings: CrawlerSettings, robots: dict[str, RobotsRules]) -> list[SitemapEntry]:
    """Return the listed pages that are http(s), on an allowed host, allowed by robots.txt and the path rules."""
    kept: list[SitemapEntry] = []
    seen: set[str] = set()
    for entry in entries:
        url, _fragment = urldefrag(entry.url)  # str: the address without its #fragment
        parts = urlsplit(url)
        host = (parts.hostname or "").lower()  # str: e.g. "www.educationaboveall.org"
        rules = robots.get(host)  # RobotsRules | None

        if parts.scheme not in ("http", "https"):
            print(f"   skipped   {url}  (not http or https)")
        elif host not in settings.allowed_hosts:
            print(f"   skipped   {url}  (another site)")
        elif rules is None or not rules.can_fetch(settings.user_agent, url):
            print(f"   skipped   {url}  (blocked by robots.txt)")
        elif not settings.path_allowed(url):
            print(f"   skipped   {url}  (INCLUDE_PATHS / EXCLUDE_PATHS)")
        elif url in seen:
            continue  # listed twice
        else:
            seen.add(url)
            if url != entry.url:
                entry = dataclasses.replace(entry, url=url)
            kept.append(entry)
    return kept


def plan_fetches(
    entries: list[SitemapEntry], existing: dict[str, Any], now: float, refetch_after_days: float
) -> tuple[list[str], int]:
    """Return (URLs to download, number skipped as unchanged). Nothing is stored yet, so every page is due."""
    planned: list[str] = []
    for entry in entries:
        planned.append(entry.url)
    return planned, 0


def classify_answer(status: int, url: str, content_type: str, allowed_hosts: set[str]) -> tuple[str | None, str]:
    """Return (outcome, detail) for an HTTP answer; outcome None means "read the page"."""
    host = (urlsplit(url).hostname or "").lower()
    if host not in allowed_hosts:
        return "blocked", f"redirected to another site: {host}"
    elif status in (404, 410):
        return "gone", f"HTTP {status}"
    elif status >= 400:
        return "failed", f"HTTP {status}"
    elif "html" not in content_type.lower():
        return "not_html", content_type
    else:
        return None, ""


async def read_page(url: str, html: str, fetched_at: float, settings: CrawlerSettings) -> FetchResult:
    """Extract the page's main text with YOUR extract_page."""
    page = extract_page(html, url, settings.min_text_chars)  # Page | None
    if page is None:
        detail = f"less than {settings.min_text_chars} characters of main text"
        return FetchResult(url, "too_short", detail=detail, fetched_at=fetched_at)
    else:
        return FetchResult(url, "ok", page=page, fetched_at=fetched_at)


def retry_after_seconds(value: str) -> float:
    """Return how long a 429 or 503 asks us to wait, at most 5 minutes (30 s if it doesn't say)."""
    try:
        seconds = float(value)
    except ValueError:
        return 30.0
    if seconds < 0:
        return 0.0
    elif seconds > 300:
        return 300.0
    else:
        return seconds


def install_stand_ins() -> None:
    """Put the stand-ins where spiders.py looks for crawler.run and crawler.storage (this process only)."""
    run_module = types.ModuleType("crawler.run")
    for name in (
        "CrawlJob", "CrawlReport", "FetchResult", "LocalPageSync", "classify_answer",
        "plan_fetches", "read_page", "retry_after_seconds", "select_urls",
    ):
        setattr(run_module, name, globals()[name])
    storage_module = types.ModuleType("crawler.storage")
    storage_module.blob_name_for = blob_name_for  # type: ignore[attr-defined]
    sys.modules["crawler.run"] = run_module  # Python now finds these instead of your empty run.py
    sys.modules["crawler.storage"] = storage_module


# --- the test run ------------------------------------------------------------------------------------


async def main(site: str) -> None:
    """Run YOUR RobotsSpider, then YOUR SiteSpider, the same way run.py will."""
    install_stand_ins()
    from reactor import ensure_reactor  # YOUR reactor.py
    from spiders import run_robots_spider, run_site_spider  # YOUR spiders.py

    ensure_reactor()  # Scrapy's Twisted reactor joins this asyncio event loop
    settings = CrawlerSettings(_env_file=None, crawl_sites=site, max_pages=MAX_PAGES, concurrency=1)  # type: ignore[call-arg]

    print("1. RobotsSpider")
    found = await run_robots_spider(settings)  # dict[str, RobotsRules]: site -> its rules
    robots: dict[str, RobotsRules] = {}  # host -> rules, for the readable sites
    gaps: dict[str, float] = {}  # host -> seconds between two requests
    sitemap_urls: list[str] = []
    for site_url, rules in found.items():
        host = (urlsplit(site_url).hostname or "").lower()
        delay = rules.crawl_delay(settings.user_agent)  # float | None
        print(f"   {site_url}: unreadable={rules.unreadable}, crawl delay={delay}, sitemaps={rules.site_maps()}")
        if rules.unreadable:
            continue  # nothing is downloaded from this site this run

        robots[host] = rules
        if delay is not None and delay > settings.request_delay_seconds:
            gaps[host] = delay
        else:
            gaps[host] = settings.request_delay_seconds

        listed = rules.site_maps()  # list[str]
        if listed:
            sitemap_urls.extend(listed)
        else:
            sitemap_urls.append(f"{site_url}/sitemap.xml")

    print("2. SiteSpider: sitemaps, then pages")
    report = CrawlReport()
    job = CrawlJob(settings, robots, sitemap_urls, {}, report, LocalPageSync(OUT, report))
    reason = await run_site_spider(job, gaps, TIME_BUDGET)  # str: why Scrapy stopped

    print(f"\n3. Done ({reason})")
    print(f"   pages listed: {report.sitemap_pages}, sitemap errors: {report.sitemap_errors}, "
          f"truncated: {report.sitemap_truncated}")
    print(f"   pages queued: {report.queued}, results: {report.results}")
    print(f"   {report.saved} JSON files saved in {OUT}/")
    if job.crashes:
        print(f"   CRASHES in the code: {job.crashes}")


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="   %(message)s")  # show your spiders' log lines
    logging.getLogger("scrapy").setLevel(logging.WARNING)  # hide Scrapy's own messages
    logging.getLogger("twisted").setLevel(logging.WARNING)

    if len(sys.argv) > 1:
        SITE = sys.argv[1]  # str: the address typed after the file name
    else:
        SITE = "http://127.0.0.1:8000"  # no address given: the demo site

    from reactor import stop_reactor_threads

    try:
        asyncio.run(main(SITE.rstrip("/")))
    finally:
        stop_reactor_threads()  # without this, the script never exits