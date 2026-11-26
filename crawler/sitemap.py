

"""robots.txt rules and sitemap files: what they say, and the rules for reading them.

Scrapy downloads them (crawler/spiders.py); this module decides what the answers mean.
Sitemaps are parsed with defusedxml, which refuses XML tricks such as entity expansion
("billion laughs"), because the crawler reads files from the network.
"""

from __future__ import annotations

import gzip
import io
import logging
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from defusedxml import ElementTree
from protego import Protego

log = logging.getLogger("crawler.sitemap")

MAX_SITEMAP_BYTES = 50_000_000  # the sitemap protocol's own limit (uncompressed)
MAX_SITEMAP_FILES = 200  # stops runaway sitemap-index loops
MAX_SITEMAP_ENTRIES = 100_000  # pages read from all sitemaps together, before any filtering
MAX_ROBOTS_CHARS = 500_000  # RFC 9309 asks crawlers to read at least 500 KiB of robots.txt
LASTMOD_MARGIN = timedelta(hours=1)  # allows for the website's clock being a little off
DATE_ONLY_MARGIN = timedelta(days=2)  # a bare date could mean any hour of that day, in any time zone


@dataclass(frozen=True)
class SitemapEntry:
    """One page listed in a sitemap."""

    url: str
    lastmod: str | None = None  # as written in the sitemap, e.g. "2026-10-02T08:00:00+00:00"


@dataclass
class SitemapReader:
    """Keeps count while the sitemaps are read: the files still to come, the pages found, the errors.

    The spider asks `want(url)` before fetching a sitemap, then reports each answer with
    `read()` or `failed()`. When `done`, `entries` holds every page listed, de-duplicated.
    """

    max_entries: int = MAX_SITEMAP_ENTRIES  # protects memory; MAX_PAGES is applied later, after filtering
    max_files: int = MAX_SITEMAP_FILES
    entries: list[SitemapEntry] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)  # e.g. "https://x.org/sitemap.xml: HTTP 503"
    truncated: bool = False  # more pages or sitemap files than the limits: the list is incomplete
    pending: int = 0  # sitemap files asked for and not answered yet
    _files: set[str] = field(default_factory=set)
    _pages: set[str] = field(default_factory=set)

    @property
    def done(self) -> bool:
        """Return True when every sitemap file asked for has been answered."""
        return self.pending == 0

    def want(self, url: str) -> bool:
        """Return True, and count it as pending, if sitemap file `url` should be fetched."""
        if url in self._files:
            return False
        if len(self._files) >= self.max_files:
            self.truncated = True  # REVIEW FIX: the files past this limit used to be ignored silently
            return False
        self._files.add(url)
        self.pending += 1
        return True

    def read(self, url: str, status: int, body: bytes) -> list[str]:
        """Record one sitemap answer; return the child sitemap files to fetch next."""
        self.pending -= 1
        if status != 200:
            self.errors.append(f"{url}: HTTP {status}")
            return []
        try:
            pages, children = parse_sitemap(body)
        except (ValueError, OSError) as exc:
            self.errors.append(f"{url}: {exc}")
            return []
        for page in pages:
            if page.url in self._pages:
                continue
            if len(self.entries) >= self.max_entries:
                self.truncated = True
                break
            self._pages.add(page.url)
            self.entries.append(page)
        return [child for child in children if self.want(child)]

    def failed(self, url: str, reason: str) -> None:
        """Record a sitemap file that couldn't be downloaded (timeout, refused, too large...)."""
        self.pending -= 1
        self.errors.append(f"{url}: {reason}")


def lastmod_time(value: str | None) -> float | None:
    """Return the latest moment a sitemap <lastmod> can mean, in Unix seconds; None if missing or unreadable.

    A margin is added so a page edited just before a crawl is never taken as already read:
    one hour for a full timestamp ("2026-10-01T08:00:00+03:00") and two days for a bare
    date ("2026-10-01"). A missing time zone is read as UTC.
    """
    text = (value or "").strip()
    if not text:
        return None
    try:
        moment = datetime.fromisoformat(text)  # Python 3.11+ reads "Z" too
    except ValueError:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    margin = DATE_ONLY_MARGIN if len(text) <= 10 else LASTMOD_MARGIN
    return (moment + margin).timestamp()


def _local(tag: str) -> str:
    """Return an XML tag name without its namespace. Example: "{http://...}loc" -> "loc"."""
    return tag.rsplit("}", 1)[-1]


def _gunzip_limited(data: bytes, limit: int) -> bytes:
    """Return gzip `data` decompressed, or raise ValueError if it grows past `limit` bytes.

    A tiny .gz file can expand to gigabytes (a "zip bomb"), so it is read in pieces.
    """
    out = bytearray()
    with gzip.GzipFile(fileobj=io.BytesIO(data)) as stream:
        while chunk := stream.read(1 << 20):
            out += chunk
            if len(out) > limit:
                raise ValueError(f"sitemap larger than {limit} bytes once decompressed")
    return bytes(out)


def parse_sitemap(data: bytes) -> tuple[list[SitemapEntry], list[str]]:
    """Parse one sitemap file; return (page entries, child sitemap URLs).

    Handles both a <urlset> (pages) and a <sitemapindex> (links to more sitemaps), and
    gzip-compressed files. Raises ValueError if the XML is invalid or unsafe.
    """
    if data[:2] == b"\x1f\x8b":
        data = _gunzip_limited(data, MAX_SITEMAP_BYTES)
    try:
        root = ElementTree.fromstring(data)
    except Exception as exc:  # ParseError and defusedxml's security errors
        raise ValueError(f"invalid sitemap XML: {exc}") from exc

    pages: list[SitemapEntry] = []
    children: list[str] = []
    kind = _local(root.tag)
    for item in root:
        values = {_local(child.tag): (child.text or "").strip() for child in item}
        loc = values.get("loc")
        if not loc:
            continue
        if kind == "sitemapindex":
            children.append(loc)
        elif kind == "urlset":
            pages.append(SitemapEntry(url=loc, lastmod=values.get("lastmod") or None))
    return pages, children


@dataclass
class RobotsRules:
    """A site's robots.txt, parsed with Protego (the parser Scrapy uses).

    Protego follows RFC 9309: "*" and "$" in paths, the group for our own user agent, and a
    decimal Crawl-delay. With `parser=None` there are no rules (everything is allowed),
    unless `unreadable` is set, which allows nothing.
    """

    parser: Protego | None = None
    unreadable: bool = False  # robots.txt couldn't be read: nothing is allowed this run

    def can_fetch(self, user_agent: str, url: str) -> bool:
        """Return True if `user_agent` may fetch `url`."""
        if self.unreadable:
            return False
        return self.parser is None or self.parser.can_fetch(url, user_agent)

    def crawl_delay(self, user_agent: str) -> float | None:
        """Return the Crawl-delay robots.txt sets for `user_agent`, in seconds, or None."""
        delay = self.parser.crawl_delay(user_agent) if self.parser is not None else None
        return float(delay) if delay is not None else None

    def site_maps(self) -> list[str]:
        """Return the addresses on robots.txt "Sitemap:" lines (an empty list if none)."""
        return list(self.parser.sitemaps) if self.parser is not None else []


def robots_from_response(status: int, text: str) -> RobotsRules:
    """Return the rules a robots.txt answer stands for, as the robots standard (RFC 9309) says.

    200: its rules. A missing robots.txt (404 and the other 4xx answers): no rules, everything
    allowed. A 429 or a 5xx: unreadable, nothing allowed this run. (A failed download, such as
    a timeout, is unreadable too; the spider handles that case.)
    """
    if status == 200:
        # REVIEW FIX: urllib.robotparser (Python 3.12) ignored rules with "*" or "$" and a decimal
        # Crawl-delay, so the crawler could fetch blocked pages, faster than the site asked.
        return RobotsRules(Protego.parse(text[:MAX_ROBOTS_CHARS]))
    if 400 <= status < 500 and status != 429:  # REVIEW FIX: 429 used to allow everything
        return RobotsRules()
    return RobotsRules(unreadable=True)
