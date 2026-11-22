"""
The Scrapy side of the crawler: downloading, politely.


Scrapy brings the downloading: one gap between requests per site (DOWNLOAD_SLOTS), a retry for timeout,
429s and 5xx, redirects, size and time limits, and a graceful stop when the time budget runs out 
(downloads still going STOP_GRACE_SECONDS later are dropped).

What the answers mean, and what to keep or delete, is crawler/run.py


- scrapy runspider spiders
- to see what HTML Scrapy actually downloaded: scrapy shell url (what scrapy sees)
response.css to select data or elements.

Spider - is a python class that defines how to crawl a website (or group of websites), follow links, and extract structured data from web pages

We have multiple spider:
1) Robots
"""

import asyncio

import scrapy
from scrapy.http import Response, TextResponse
from dataclasses import dataclass, field
from typing import Any
from collections.abc import AsyncIterator, Iterable, Iterator
import logging
from protego import Protego
from scrapy.crawler import AsyncCrawlerProcess




logger = logging.getLogger("crawler.spiders")

ERROR_STATUSES = list(range(400, 600))



# This is not data validation ~ data validation happens in config.py ~ Pydantic
# It holds website's robots.txt rules and crawler asks three questions before downloading
@dataclass
class RobotsRules:
    """
    A site's robots.txt, parsed with Protego (the parser Scrapy uses).

    With `parser=None` there is no rules (everything is allowed), and if 'unreadable' is set, which allows nothing.

    unreadable = True means the crawler couldn't read the site's robots.text - so it doesn't know the rules.    
    """

    parser: Protego | None = None
    unreadable: bool = False # robots.txt couldn't be read: nothing is allowed this run

    # Can crawler download this page
    def can_fetch(self, user_agent: str, url: str) -> bool:
        """
        Return True if `user_agent` can fetch the `url`, otherwise return False
        """

        if self.unreadable:
            # robots.txt couldn't be read: nothing is allowed
            return False

        elif self.parser is None or self.parser.can_fetch(url, user_agent):
            # no robots.txt, or robots.txt allows this page
            return True

        else:
            # robots.txt blocks this page
            return False 

    # How many seconds to wait between requests
    def crawl_delay(self, user_agent: str) -> float | None:
        """
        Return the Crawl-delay robot.txt sets for `user_agent`, in seconds, or None.
        If nothing is specified, return None.
        """
        if self.parser is None:
            # no robots.txt: no Crawl-delay 
            return None
        
        delay = self.parser.crawl_delay(user_agent)

        if delay is None:
            return None # robot.txt sets no Crawl-delay for us

        else:
            return float(delay)



    # Where are the sitemaps
    def site_maps(self) -> list[str]:
        """
        Return the addresses on robot.txt "Sitemap": lines (am empty list if none).
        """
        
        if self.parser is None:
            return [] # no robot.txt: no Sitemap lines

        else:
            # Containing links to sitemaps specified
            # list(): Protego gives an iterator, and an empty iterator still counts as True
            return list(self.parser.sitemaps)    


MAX_ROBOTS_CHARS = 500_000 # RFX 9309 asks crawlers to read at least 500 Kib of robots.txt

def robots_from_response(status: int, text: str) -> RobotsRules:
    """
    
    200: its rules.
    A missing robots.txt (404 and the other 4xx answers): no rules, everything allowed.
    A 429 or a 5xx unreadable: nothing allowed this run ( A failed download, such as a timeout, is unreadable too; the spider handles that case)
    """

    if status == 200:
        return RobotsRules(Protego.parse(text[:MAX_ROBOTS_CHARS]))

    # Missing robots
    if 400<=status<500 and status != 429: # 429 used to allow everything
        return RobotsRules()

    return RobotsRules(unreadable=True)

# --- robots.txt ------------------------------------------------------------------------------------------------------------------

class RobotsSpider(scrapy.Spider):
    """
    Reads each site's robots.txt into 'found' ({site: RobotsRules}).
    """
    # Identifies the Spider. Each spider in a project needs its own name
    name = "robots"
    
    def __int__(self, sites: list[str], found: dict[str, RobotsRules], **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.sites = sites  # list[str]: CRAWL_SITES addresses
        self.found = found  # dict[str, RobotsRules]: filled in as answers arrive
    
    #allowed_domains = ["educationaboveall.org"]
    #start_urls = ["https://www.educationaboveall.org"]
    # Usually list[str] ~ url
    #site: str = "https://www.educationaboveall.org/media-centre/news/crafting-futures-education-above-all-foundation-and-david-webb-partner-expand"



    # Making request
    # Must be asynchronous generator that yield requests for the spider to start crawling.
    async def start(self) -> AsyncIterator[scrapy.Spider]:
        """Yied one request for each site's robots.txt"""
        for site in self.sites:
            try:
                # Send the request ~ request takes url and fallback
                request = scrapy.Request(f"{site}/robots.txt", callback=self.parse_robots, # called with the answer
                                         cb_kwargs={"site": site}, meta={"handle_httpstatus_list": ERROR_STATUSES} # 404, 503 ... also go to parse_robots
                                         ,dont_filter=True)

            except ValueError as exc: # CRAWL_SITES holds something that isn't an address
                logger.warning(f"Not crawling {site}: {exc}")
                self.found[site] = RobotsRules(unreadable=True)
                continue

            # Yield out our scrapy request.
            yield request


    # Make request to the URL and handle handle for each response downloaded. It parses the response (HTML), extract scraped data as dicts
    # response object is when we get the response back from the website in HTML and send it to this method to parse it
    async def parse_robots(self, response:Response, site:str):
        """Turn the robot.txt answer into RobotsRules. robots.txt is plain text: no CSS selector """
        if isinstance(response, TextResponse):
            text = response.text
        else:
            text = response.body.decode("utf-8", "replace")

        self.found[site] = robots_from_response(response.status, text)

        if self.found[site].unreadable:
            logger.warning(f"robots.txt for {site} returned HTTP {response.status}; not crawling it")


        # # yield a dict - implement what information I want
        # yield {
        #     # go to site page with request (callback=self.parse_robots) and parse response with parse_robots method
            
        #     # Extract information
        #     # ::tile return just string without the entire of HTML tags
        #     "name": response.css("div.title-date-wrap h1 span::text").get(),
        #     "date": response.css(".publish-date time::text").get(),
        #     "url": response.url # we get the url of education above all

        # }
  




async def run_robots_spider() -> dict[str, RobotsRules]:
    """
    Returns {site: it is robots.txt rules} for every site in CRAWL_SITES
    """

    found: dict[str, RobotsRules] = {}



USER_AGENT = "EAA-Website-Chatbot-Crawler/1.0"  # robots.txt rules are per user agent: use the real crawler's

# full addresses, with https://, no "/" at the end
SITES = [
    "https://www.educationaboveall.org",    # Real site. Result: unreadable: False - Plus its sitemaps if it robots.txt list any
    #"http://127.0.0.1:8000",                # our own rules
    #"http://127.0.0.1:8001",                # no robots.txt (404) - everything allowed, delay None, sitemaps []
    #"https://no-such-site.example",         # site can't be reached - unreadable = True
    #"www.educationaboveall.org",            # not an address (no https://) - unreadable: True, plus a "Not crawling" warning
    ]


# The spider fills it {site: RobotsRules}
found: dict[str, RobotsRules] = {}

process = AsyncCrawlerProcess(settings={
    "USER_AGENT": USER_AGENT,
    "ROBOTSTXT_OBEY": False,
    "DOWNLOAD_TIMEOUT": 20,
    "RETRY_TIMES": 1,
    "DOWNLOAD_VERIFY_CERTIFICATES": True,
    "LOG_LEVEL": "WARNING"
})


process.crawl(RobotsSpider, sites = SITES, found = found)

process.start()# runs the crawl; returns when it ends



for site in SITES:
    if site in found:
        rules = found[site]

    else:
        rules = RobotsRules(unreadable=True) # no answer at all

    print(site)
    print("  unreadable:", rules.unreadable)  # bool
    print("  can fetch /about:", rules.can_fetch(USER_AGENT, f"{site}/about"))  # bool
    print("  can fetch /private/x:", rules.can_fetch(USER_AGENT, f"{site}/private/x"))  # bool
    print("  crawl delay:", rules.crawl_delay(USER_AGENT))  # float | None
    print("  sitemaps:", rules.site_maps())  # list[str]





# --- sitemaps, then pages ------------------------------------


@dataclass(frozen=True)
class SitemapEntry:
    """One page listed in a sitemap."""
    url: str
    lastmod: str | None = None # check how is written in the sitemap


@dataclass
class SitemapReader:
    max_entries: int = 100_000 # protects memory; MAX_PAGES is applied later, after filtering
    max_files: int = 200 #
    entries: list[SitemapEntry] = field(default_factory=list)
    errors: list[str] = field(default_factory=list) # e.g "https://x.org/sitemap.xml: HTTP 503"
    truncated: bool = False # more pages or sitemap files than the limits: the list is incomplete
    pending: int = 0    # sitemap files asked for and not answered yet
    _files: set[str] = field(default_factory=set)
    _pages: set[str] = field(default_factory=set)



@dataclass
class CrawlJob:
    """
    What the spider needs for one run, and what it finds out (shared with crawler/spiders.py)
    """
    #settings: CrawlerSettings
    robots: dict[str, RobotsRules] # host -> its robots.txt rules
    sitemap_urls: list[str] # where reading the sitemaps starts
    reader: SitemapReader = field(default_factory=SitemapReader) # the sitemap file read so far
    


class SiteSpider(scrapy.Spider):
    """Reads the sitemaps, then download the pages; yields one FetchResult per page."""

    name = "site"

    def __init__(self, job: CrawlJob, **kwargs) -> None:
        super().__init__()
        self.job = job



    async def start(self) -> AsyncIterator[scrapy.Request]:
        reader = self.job.reader

        for request in self._sitemap_requests([url for url in self.job.sitemap_urls if reader.want(url)]):
            yield request



    def _sitemap_requests(self, urls: Iterable[str]) -> Iterator[scrapy.Request]:
        """
        Yield a request for each sitemap file in `urls` (already counted by reader.want).
        """
        for url in urls:
            try:
                request = scrapy.Request(
                    url, 
                    callback= self.parse_sitemap,
                    priority= 1_000_000,
                    cb_kwargs={"sitemap", url},
                    dont_filter= True,
                    meta={"handle_httpstatus_list": ERROR_STATUSES},
                )

            except ValueError as exc:
                self.job.reader.failed(url, f"Not a valid address ({exc})")
                continue

            yield request