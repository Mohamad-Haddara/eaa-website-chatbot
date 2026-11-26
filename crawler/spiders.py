"""The Scrapy side of the crawler: downloading, politely.

Each run is two short Scrapy crawls on the same event loop (see crawler/reactor.py):
1. RobotsSpider reads every site's robots.txt.
2. SiteSpider reads the sitemaps, then downloads the pages crawler/run.py says are due, most
   important first. Each result goes to PageSyncPipeline, which saves it at once.

Scrapy brings the downloading: one gap between requests per site (DOWNLOAD_SLOTS), a retry
for timeouts, 429s and 5xx, redirects, size and time limits, and a graceful stop when the
time budget runs out (downloads still going STOP_GRACE_SECONDS later are dropped).
What the answers mean, and what to keep or delete, is crawler/run.py's.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import AsyncIterator, Iterable, Iterator
from typing import Any

import scrapy
from scrapy import signals
from scrapy.crawler import AsyncCrawlerRunner, Crawler
from scrapy.http import Response, TextResponse
from scrapy.spidermiddlewares.httperror import HttpError
from twisted.python.failure import Failure

from config import CrawlerSettings
from crawler.run import (
    CrawlJob,
    FetchResult,
    classify_answer,
    plan_fetches,
    read_page,
    retry_after_seconds,
    select_urls,
)
from sitemap import MAX_SITEMAP_BYTES, RobotsRules, lastmod_time, robots_from_response
from local_crawl import blob_name_for



log = logging.getLogger("crawler.spiders")

SITEMAP_PRIORITY = 1_000_000  # sitemaps go before pages, whose priorities count down from their number
STOP_GRACE_SECONDS = 300.0  # after the time budget, downloads under way get this long to finish, then are dropped
# The error answers our callbacks read themselves (404, 503...). Redirects (3xx) are left out on
# purpose: Scrapy follows a redirect only when its status isn't in this list
# (meta "handle_httpstatus_all" would stop every redirect, robots.txt ones included).
ERROR_STATUSES = list(range(400, 600))


def scrapy_settings(settings: CrawlerSettings, gaps: dict[str, float] | None = None, time_budget: float = 0.0) -> dict[str, Any]:
    """Return the Scrapy settings for a crawl. `gaps` is {host: seconds between requests}.

    Example: scrapy_settings(s, {"www.example.org": 10.0})["DOWNLOAD_SLOTS"]
             -> {"www.example.org": {"delay": 10.0, "concurrency": 4, "jitter": 0}}
    """
    slots = {host: {"delay": gap, "concurrency": settings.concurrency, "jitter": 0} for host, gap in (gaps or {}).items()}
    return {
        "USER_AGENT": settings.user_agent,
        "DEFAULT_REQUEST_HEADERS": {"Accept": "text/html,application/xhtml+xml"},
        "ROBOTSTXT_OBEY": False,  # RobotsSpider reads robots.txt itself, with the RFC 9309 rules for errors
        "CONCURRENT_REQUESTS": settings.concurrency * max(1, len(settings.site_list)),
        "CONCURRENT_REQUESTS_PER_DOMAIN": settings.concurrency,
        "DOWNLOAD_DELAY": settings.request_delay_seconds,
        "DOWNLOAD_DELAY_JITTER": 0,  # a Crawl-delay is a minimum: no random shortening
        # REVIEW FIX: each worker used to pause on its own, so 4 workers ran 4 times faster than the
        # site's Crawl-delay. A Scrapy download slot keeps one gap per site, however many run at once.
        "DOWNLOAD_SLOTS": slots,
        "DOWNLOAD_TIMEOUT": settings.timeout_seconds,
        "DOWNLOAD_MAXSIZE": settings.max_page_bytes,
        "DOWNLOAD_WARNSIZE": 0,
        # Scrapy doesn't check HTTPS certificates unless told to. Without the check, anyone on the
        # network path could put their own text into the search index.
        "DOWNLOAD_VERIFY_CERTIFICATES": True,
        # HTTP(S) only: a sitemap that lists file://, s3:// or ftp:// addresses gets an error, not a download.
        "DOWNLOAD_HANDLERS": {"file": None, "s3": None, "ftp": None, "data": None},
        "RETRY_TIMES": 1,  # one more try in the same run for timeouts, 429s and 5xx
        "RETRY_GIVE_UP_LOG_LEVEL": "INFO",  # the report counts failed pages, and crawler/run.py logs each one
        "METAREFRESH_ENABLED": False,  # pages are read as served; a <meta refresh> isn't followed
        "URLLENGTH_LIMIT": 0,  # the sitemaps decide which addresses exist (long Arabic ones included)
        "COOKIES_ENABLED": False,
        "TELNETCONSOLE_ENABLED": False,
        "REMOTE_CONTROL_ENABLED": False,  # Scrapy's control server: not wanted in a job
        # REVIEW FIX: the job's one-hour limit could kill a slow crawl midway. The crawler now stops
        # starting downloads after TIME_BUDGET_SECONDS and ends cleanly (0 = no limit).
        "CLOSESPIDER_TIMEOUT": time_budget,
        "DOWNLOADER_MIDDLEWARES": {"spiders.BackOffMiddleware": 555},  # sees answers before RetryMiddleware (550)
        "ITEM_PIPELINES": {"spiders.PageSyncPipeline": 300},
        "STATS_DUMP": False,
    }


async def _run(spider_cls: type[scrapy.Spider], settings: dict[str, Any], hard_stop: float = 0.0, **kwargs: Any) -> dict[str, Any]:
    """Run one Scrapy crawl to the end and return its stats (finish_reason, counters...).

    With `hard_stop`, downloads still under way that many seconds after the start are dropped,
    so the job always ends, with its report, well before the job's own timeout kills it.
    """
    runner = AsyncCrawlerRunner(settings)
    crawler = runner.create_crawler(spider_cls)
    stopping: list[asyncio.Future[None]] = []

    def stop_now() -> None:
        if crawler.engine is None or crawler.spider is None:
            return
        log.warning("downloads still running %.0f s after the time budget; dropping them", STOP_GRACE_SECONDS)
        # Scrapy drops them without calling their errbacks: they count as not downloaded, and keep their files.
        stopping.append(asyncio.ensure_future(crawler.engine.close_spider_async(reason="closespider_timeout", mode="fast")))

    timer = asyncio.get_running_loop().call_later(hard_stop, stop_now) if hard_stop else None
    try:
        await runner.crawl(crawler, **kwargs)
    finally:
        if timer is not None:
            timer.cancel()
        await asyncio.gather(*stopping, return_exceptions=True)
    return crawler.stats.get_stats() if crawler.stats else {}


def _http_status(failure: Failure) -> int | None:
    """Return the status of an answer Scrapy didn't pass to the callback (e.g. a 304), else None."""
    return failure.value.response.status if failure.check(HttpError) else None


# --- 1. robots.txt -------------------------------------------------------------------------------


class RobotsSpider(scrapy.Spider):
    """Reads each site's robots.txt into `found` ({site: RobotsRules})."""

    name = "robots"

    def __init__(self, sites: list[str], found: dict[str, RobotsRules], **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.sites = sites
        self.found = found

    async def start(self) -> AsyncIterator[scrapy.Request]:
        for site in self.sites:
            try:
                request = scrapy.Request(
                    f"{site}/robots.txt", callback=self.parse_robots, errback=self.robots_failed,
                    cb_kwargs={"site": site}, meta={"handle_httpstatus_list": ERROR_STATUSES}, dont_filter=True,
                )
            except ValueError as exc:  # CRAWL_SITES holds something that isn't an address
                log.warning("not crawling %r: %s", site, exc)
                self.found[site] = RobotsRules(unreadable=True)
                continue
            yield request

    def parse_robots(self, response: Response, site: str) -> None:
        text = response.text if isinstance(response, TextResponse) else response.body.decode("utf-8", "replace")
        self.found[site] = robots_from_response(response.status, text)
        if self.found[site].unreadable:
            log.warning("robots.txt for %s returned HTTP %d; not crawling it", site, response.status)

    def robots_failed(self, failure: Failure) -> None:
        site = failure.request.cb_kwargs["site"]
        if (status := _http_status(failure)) is not None:  # e.g. a redirect that couldn't be followed
            self.found[site] = robots_from_response(status, "")
        else:
            self.found[site] = RobotsRules(unreadable=True)
        if self.found[site].unreadable:
            log.warning("robots.txt unreachable for %s (%s); not crawling it", site, failure.getErrorMessage())


async def run_robots_spider(settings: CrawlerSettings) -> dict[str, RobotsRules]:
    """Return {site: its robots.txt rules} for every site in CRAWL_SITES."""
    found: dict[str, RobotsRules] = {}
    await _run(RobotsSpider, scrapy_settings(settings), sites=settings.site_list, found=found)
    return {site: found.get(site, RobotsRules(unreadable=True)) for site in settings.site_list}


# --- 2. sitemaps, then pages ---------------------------------------------------------------------


class SiteSpider(scrapy.Spider):
    """Reads the sitemaps, then downloads the pages that are due; yields one FetchResult per page."""

    name = "site"

    def __init__(self, job: CrawlJob, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.job = job

    async def start(self) -> AsyncIterator[scrapy.Request]:
        reader = self.job.reader
        for request in self._sitemap_requests([url for url in self.job.sitemap_urls if reader.want(url)]):
            yield request
        if reader.done:  # nothing to read (every site blocked, or no valid address): plan with what there is
            for request in self._page_requests():
                yield request

    def _sitemap_requests(self, urls: Iterable[str]) -> Iterator[scrapy.Request]:
        """Yield a request for each sitemap file in `urls` (already counted by reader.want)."""
        for url in urls:
            try:
                request = scrapy.Request(
                    url, callback=self.parse_sitemap, errback=self.sitemap_failed, priority=SITEMAP_PRIORITY,
                    cb_kwargs={"sitemap": url}, dont_filter=True,
                    meta={"handle_httpstatus_list": ERROR_STATUSES, "download_maxsize": MAX_SITEMAP_BYTES},
                )
            except ValueError as exc:  # e.g. a relative or garbled <loc> in a sitemap index
                self.job.reader.failed(url, f"not a valid address ({exc})")
                continue
            yield request

    def parse_sitemap(self, response: Response, sitemap: str) -> Iterator[scrapy.Request]:
        yield from self._sitemap_requests(self.job.reader.read(sitemap, response.status, response.body))
        if self.job.reader.done:
            yield from self._page_requests()

    def sitemap_failed(self, failure: Failure) -> Iterator[scrapy.Request]:
        sitemap = failure.request.cb_kwargs["sitemap"]
        status = _http_status(failure)
        self.job.reader.failed(sitemap, f"HTTP {status}" if status is not None else failure.getErrorMessage())
        if self.job.reader.done:
            yield from self._page_requests()

    def _page_requests(self) -> Iterator[scrapy.Request]:
        """Decide which listed pages are due (crawler/run.py); yield their requests, most important first."""
        job, report, settings = self.job, self.job.report, self.job.settings
        report.sitemap_pages, report.sitemap_errors = len(job.reader.entries), list(job.reader.errors)
        entries = select_urls(job.reader.entries, settings, job.robots)
        # REVIEW FIX: MAX_PAGES used to cut the raw sitemap list, before robots.txt and the path
        # rules, so pages that were filtered out anyway used up the limit.
        report.sitemap_truncated = job.reader.truncated or len(entries) > settings.max_pages
        job.entries = entries[: settings.max_pages]
        report.queued = len(job.entries)
        job.planned, report.skipped_unchanged = plan_fetches(job.entries, job.existing, time.time(), settings.refetch_after_days)
        job.sync.lastmods = {blob_name_for(e.url): lastmod_time(e.lastmod) for e in job.entries}
        job.pages_planned = True
        log.info(
            "downloading %d of %d listed pages (%d unchanged since the last read)",
            len(job.planned), report.queued, report.skipped_unchanged,
        )
        for rank, url in enumerate(job.planned):
            yield scrapy.Request(
                url, callback=self.parse_page, errback=self.page_failed, priority=len(job.planned) - rank,
                cb_kwargs={"url": url}, meta={"handle_httpstatus_list": ERROR_STATUSES}, dont_filter=True,
            )

    async def parse_page(self, response: Response, url: str) -> AsyncIterator[FetchResult]:
        fetched_at = time.time() - float(response.meta.get("download_latency", 0.0))
        content_type = response.headers.get(b"Content-Type", b"").decode("latin-1")
        status, detail = classify_answer(response.status, response.url, content_type, self.job.settings.allowed_hosts)
        if status is None and isinstance(response, TextResponse):
            result = await read_page(url, response.text, fetched_at, self.job.settings)
        else:
            result = FetchResult(url, status or "not_html", detail=detail or content_type, fetched_at=fetched_at)
        self.job.handled.add(url)
        yield result

    def page_failed(self, failure: Failure) -> Iterator[FetchResult]:
        """A download that failed (timeout, refused, too large) or an answer Scrapy didn't pass on (e.g. a 304)."""
        url = failure.request.cb_kwargs["url"]
        if (status := _http_status(failure)) is not None:
            response = failure.value.response
            content_type = response.headers.get(b"Content-Type", b"").decode("latin-1")
            outcome, detail = classify_answer(status, response.url, content_type, self.job.settings.allowed_hosts)
            result = FetchResult(url, outcome or "failed", detail=detail or f"HTTP {status}", fetched_at=time.time())
        else:
            result = FetchResult(url, "failed", detail=f"{failure.type.__name__}: {failure.getErrorMessage()}", fetched_at=time.time())
        self.job.handled.add(url)
        yield result


async def run_site_spider(job: CrawlJob, gaps: dict[str, float], time_budget: float) -> str:
    """Run SiteSpider for `job`; return why it stopped ("finished", or "closespider_timeout")."""
    stats = await _run(SiteSpider, scrapy_settings(job.settings, gaps, time_budget), hard_stop=time_budget + STOP_GRACE_SECONDS, job=job)
    if errors := sorted(key for key in stats if key.startswith("spider_exceptions/")):
        job.crashes.append("Scrapy reported " + ", ".join(errors))  # an exception in one of our callbacks
    return str(stats.get("finish_reason", ""))


# --- Scrapy components ---------------------------------------------------------------------------


class BackOffMiddleware:
    """After a 429 or 503, holds that site back for its Retry-After (5 minutes at most), then lets
    it go at its usual gap. Scrapy's RetryMiddleware then tries the page once more.

    Scrapy retries a 429 but doesn't wait for its Retry-After; this adds the wait.
    """

    def __init__(self, crawler: Crawler) -> None:
        self.crawler = crawler
        self.usual: dict[str, float] = {}  # slot key -> its gap before the first pause
        self.until: dict[str, float] = {}  # slot key -> when its current pause ends (loop time)
        self.timers: list[asyncio.TimerHandle] = []
        crawler.signals.connect(self.spider_closed, signal=signals.spider_closed)

    @classmethod
    def from_crawler(cls, crawler: Crawler) -> BackOffMiddleware:
        return cls(crawler)

    def process_response(self, request: scrapy.Request, response: Response) -> Response:
        if response.status in (429, 503):
            self.pause(request, retry_after_seconds(response.headers.get(b"Retry-After", b"").decode("latin-1")))
        return response

    def pause(self, request: scrapy.Request, seconds: float) -> None:
        """Make the next request to `request`'s site wait `seconds` from now (the gap AutoThrottle adjusts)."""
        downloader = self.crawler.engine.downloader if self.crawler.engine else None
        if downloader is None or seconds <= 0:
            return
        key = downloader.get_slot_key(request)
        slot = downloader.slots.get(key)
        if slot is None:
            return
        loop = asyncio.get_running_loop()
        self.usual.setdefault(key, slot.delay)
        self.until[key] = max(self.until.get(key, 0.0), loop.time() + seconds)
        slot.delay = max(slot.delay, seconds)
        slot.lastseen = max(slot.lastseen, time.monotonic())  # Scrapy counts the gap from the last request sent
        self.timers.append(loop.call_later(seconds, self._end_pause, key))

    def _end_pause(self, key: str) -> None:
        downloader = self.crawler.engine.downloader if self.crawler.engine else None
        if downloader is None or asyncio.get_running_loop().time() < self.until.get(key, 0.0):
            return  # a later pause is still running; its own timer ends it
        if (slot := downloader.slots.get(key)) is not None:
            slot.delay = self.usual.pop(key, slot.delay)

    def spider_closed(self) -> None:
        for timer in self.timers:
            timer.cancel()


class PageSyncPipeline:
    """Hands each FetchResult to the run's PageSync, which saves, marks or counts it (crawler/run.py)."""

    def __init__(self, crawler: Crawler) -> None:
        self.crawler = crawler

    @classmethod
    def from_crawler(cls, crawler: Crawler) -> PageSyncPipeline:
        return cls(crawler)

    async def process_item(self, item: FetchResult) -> FetchResult:
        job: CrawlJob = self.crawler.spider.job
        try:
            await job.sync.handle(item)
        except Exception as exc:
            log.exception("handling %s failed", item.url)
            job.crashes.append(f"{type(exc).__name__}: {exc}")
        return item
