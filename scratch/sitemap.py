"""
A small scrapy spider to learn step by step, how sitemap crawling works.

Build:
    - RobotsSpider
    - SiteSpider

I should print each step.

1. Read robots.txt: it is rules, it is Crawl-delay and it is sitemap lines

2. Read every sitemap file, following sitemap indexes down to the page lists

3. Print the pages the sitemaps list (url + lastmod)

4. Download the first few pages robots.txt allows; print each page title and main text.


The pages it downloads are saved to pages.json in the folder I run it from.

Packages:
    - gzip
    - defusedxml
    - trafilatura
    - scrapy



children -> holds the addresses of the child sitemap files listed in a sitemap index.
A sitemap index is a "sitemap of sitemaps": it doesn't list pages, it lists other sitemap files. Think of a tree: the index is the parent, and the files it lists are its children.


Why the sitemap code uses body:

    * A gzip file is not text. For sitemap-news.xml.gz, Scrapy gives us a plain Response,
    and response.text raises AttributeError. body works for every answer. 
    
    * It still arrives compressed. Scrapy un-gzips the body only when the server sends a Content-Encoding: gzip header.
    A .xml.gz file is gzip as a file, so it arrives still compressed. Thats why prase_sitemap_xml checks the first
    two bytes for b'\x1f\x8b'

    

sitemap:
    - It lists the pages of one site, not other sites. Every address in a sitemap is on the same site as the sitemap itself.
    - There are 2 kinds of sitemap: 
            * A <urlset> lists pages.
            * A <sitemapindex> lists other sitemap files, the children ~ Which I read first to reach the pages
    - Note: It is not a permission list. It shows the pages the site wants found, but robots.txt still decides what I may download.
    

    Each page entry gives its address and the date (optionally) the date it last changed:
    <url>
        <loc>https://www.example.org/about</loc>            -> the page to download
        <lastmod>2026-10-01</lastmod>


io.BytesIO(data): GzipFile reads from a file, but data is bytes in memory. BytesIO wraps the bytes so the look like a file






# It turns one sitemap file into 2 lists: the pages, and the child sitemaps
def parse_sitemap(data: bytes):
    
    Parse one sitemap file; return (page entries, child sitemap URLs).

    Handles both a <urlset> (pages) and <sitemapindex> (links to more sitemaps), and gzip-compressed files.
    Raises ValueError if the XML is invalid or unsafe.

    Data is bytes because a sitemap can be gzip_compressed(sitemap.xml.gz). That's binary data, and turning it into text would break it.
    
    


read function in Sitemap Reader 
- url(str): which sitemap file this answer belongs to.
- status(int): the HTTP code. Anyhting other than 200 is recorded in errors.
- body(bytes): the file exactly as the server sent it (Scrapy response.body)



# Iterable: Anything I can loop over, like list, tuple, str, dict or set. When I need to loop more than once
# Iterator or generator: The object does the looping. when items arrive one at a time, or there are too many to hold in memory, and one pass is enough.
def _sitemap_requests(self, urls: Iterable[str]) -> Iterator[scrapy.Request]:


_sitemap_requests
            - urls are sitemap files (e.g. https://site/sitemap.xml), not sites or pages
            - Each yield gives on scrapy.Request: an order to "download this sitemap file then call parse_sitemap. It is not the page list.
            - It goes to Scrapy. start() passes each request on, and Scrapy downloads it.


            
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
        Yied one request for each site's robots.txt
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
       Turn the robots.txt answer into RobotsRules. robots.txt is plain text: no CSS selector 
        if isinstance(response, TextResponse):
            text = response.text
            body = response.body
            print("="*100)
            print(body)
            print("="*100)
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
  
return bytes(out)   # bytes: what parse_sitemap passes to the XML parser
"""


from dataclasses import dataclass
import scrapy
from typing import Any
from protego import Protego
from collections.abc import AsyncIterator, Iterator, Iterable
from urllib.parse import urlsplit
import gzip

import trafilatura

import io
import os
from scrapy.http import Response, TextResponse
from scrapy.crawler import CrawlerProcess

# ElementTree for: parsing, navigating, modifying, and creating XML data.
# It represents an XML document as a hierarchy of nested object, making it easy to read and write XML using python
from defusedxml import ElementTree # Represents the entire XML document as a tree structure and handles file input/output

# User agent is the name our crawler sends with every request, in an HTTP header. It tells the website who is asking
# GET /about HTTP/1.1
# Host: wwww.educationaboveall.org
# User-Agent: EAA-Sitemap-Test/1.0
USER_AGENT = "EAA-Sitemap-Test/1.0" # The name robots.txt rules are matched against


# One page listed in a sitemap - Each SitemapEntry holds one page from a sitemap
# url ~ string - from <loc>, the page to download - url decides which page gets download, and also blob name it is saved under blob_name_url(url)
# lastmod ~ string - from <lastmod> or None when the sitemap has no date for that page - let crawler skip pages that haven't changed.
@dataclass
class SitemapEntry:
    """One page listed in sitemap."""
    url: str                # pag
    lastmod: str | None

CHUNK_SIZE = 1024 * 1024  # int: unzip 1 MB at a time
MAX_SITEMAP_FILES = 50  # int: stop following sitemap indexes after this many files
MAX_SITEMAP_BYTES = 50 * 1024 * 1024  # int: 50 MB, the largest sitemap the sitemap standard allows
SHOW_PAGES = 20 # How many of the listed pages to print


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
    """
    - The function returns a tuple of 2 lists
    - Parse one sitemap file; return (pages, child sitemap URLs)

    Same job as parse_sitemap() in our crawler/sitemap.py.

    A <urlset> list of pages
    A <sitemapindex> lists more sitemap files.

    Raises ValueError if it isn't a valid, safe sitemap.  

    """

    if data[:2] == b"\x1f\x8b":     # the first two bytes of every gzip file

        data = _gunzip_limited(data, MAX_SITEMAP_BYTES)
        print(f"Gun unzip data: {data}")


    try:
        root = ElementTree.fromstring(data) # Element: the root tag, <urlset> or <sitemapindex>

    # bad XML, or defusedxml an XML bomb
    except Exception as exc:
        raise ValueError(f"Invalid sitemap XML: {exc}") from exc

    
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



# --- Spider --------------------------------------------------------------------

class SitemapTestSpider(scrapy.Spider):
    """
    Reads one site robots.txt and sitemaps, then downloads a few of its pages.
    """

    name = "sitemap_test"

    custom_settings = {
        "USER_AGENT": USER_AGENT,
        "ROBOTSTXT_OBEY": False, # robots.txt is read and checked below with Protego, like our RobotsRules
        "CONCURRENT_REQUESTS_PER_DOMAIN": 1, # one request at a time,
        
    }


    def __init__(self, site: str, max_pages: int = 5, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.site = site.rstrip("/")    # https://www.educationaboveall.org
        self.max_pages = max_pages  # How many pages to download after the sitemaps
        self.robots: Protego | None = None  # the parsed robots.txt, None = no robots.txt, so no rules
        self.downloaded = 0 # pages downloaded
        self.sitemap_files: set[str] = set()    # sitemap files already requested
        self.pending = 0  # int: sitemap files requested and not answered yet
        self.errors: list[str] = [] # e.g. "https://x.org/sitemap.xml: HTTP 503"
        self.listed: set[str] = set()  # the urls in `entries`, to spot duplicates quickly
        self.entries: list[SitemapEntry] = []  # every page listed, without duplicates
        self.host = urlsplit(self.site).netloc  # str: e.g. "www.educationaboveall.org"
        self.downloaded = 0  # int: pages downloaded



    # start does not send the request, Scrapy does
    async def start(self) -> AsyncIterator[scrapy.Request]:
        """
        Yield the first request: the site robots.txt

        Only creates a Request object and yields it to Scrapy.

        Scrapy downloads it, then calls parse_robots(response) with the answer.

        So the request goes to Scrapy, not to parse_robots. callback = self.parse_robots just
        tells Scrapy which method to call when the answer arrives.
        """
        print(f"\n1.robots.txt: {self.site}/robots.txt")

        request = scrapy.Request(
            url=f"{self.site}/robots.txt",
            callback= self.parse_robots,
            meta={"handle_httpstatus_all": True},  # 404, 503... also go to parse_robots
            dont_filter=True,
        )
        


        yield request


    #--- 1. Robots.txt ------------------------------------------------------

    # Only reads robots.text
    def parse_robots(self, response: Response) -> Iterator[scrapy.Request]:
        """
        Read the rules and the sitemap lines; yield a request for each sitemap file.

        Response is an object that represent an HTTP response and fed to the Spiders for processing

        """

        sitemaps: list[str] = []

        if response.status == 200:
            if isinstance(response, TextResponse):
                # text is robots.txt file as one string
                text = response.text
                print("*"*100)
                print(f"If the instance is TextResponse: {text}")
                print("*"*100)

            else:
                text = response.body
                print("-"*100)
                print(f"else: {text}")
                print("-"*100)

            # Protego reads its lines and return a Protego object' which holds the rules in a form I can ask questions.
            # We can fetch the url with user agent
            self.robots = Protego.parse(text) # Protego: the parsed rules
            

            # sitemaps is the part of Protego class. While Protego.parse(text) read robots.txt line by line, it adds the address from each Sitemap: line to a private list.
            sitemaps = list(self.robots.sitemaps)   # list tunrs that iterator into a real list
            # list[str]: e.g. ["https://example.org/sitemap.xml"], or [] if none
            print(f"Sitemaps: {sitemaps}")
            

            crawl_delay = self.robots.crawl_delay(USER_AGENT)

            print(f"    HTTP 200. Sitemap lines: {sitemaps}. Crawl-delay: {crawl_delay}")


            if crawl_delay is not None:
                return

        elif 400 <= crawl_delay < 500 and response.status!= 429:

            print(f"   HTTP {response.status}: there's no robots.txt, so everything is allowed")

        else:
            print(f"   HTTP {response.status}: robots.txt can't be read, so nothing is crawled")

            return

        if not sitemaps:
            sitemaps = [f"{self.site}/sitemap.xml"]
            print(f"    No Sitemap lines: trying: {sitemaps[0]}")


        print("\n2.Sitemaps")
        for request in self._sitemap_requests(sitemaps):
            yield request





    # --- 2. sitemaps ------------------------------------------------------------------------------------

    # This method similar to start(): this method doesn't send
    # It creates one Request for each sitemap file and yields it to Scrapy.
    # Scrapy sends it, then calls parse_sitemap(response) with the answer
    def _sitemap_requests(self, urls: Iterable) -> Iterator[scrapy.Request]:
        """
        Yield a request for each sitemap file in 'urls' taht wasn't requested yet.

        Note:
            - It is every sitemap file in urls, not only /sitemap.xml


        What the request options do:
            - callback = self.parse_sitemap: Scrapy calls with the downloaded file
            - errback = self.sitemap_failed: Scrapy calls this instead if the downloaded fails
            - "handle_httpstatus_all": True: 404 and 503 answers also go to parse_sitemap. Without it, Scrapy silently drops them.
            - "download_maxsize": Scrapy cancels a download bigger than MAX_SITEMAP_BYTES, and then sitemap_failed runs.
            - dont_filter=True: Scrapy won't drop the request as a duplicate. The method already removes duplicates itself with self.sitemap_files.
        """

        for url in urls:
            if url in self.sitemap_files:
                continue    #  # already requested: indexes can list a file twice

            self.sitemap_files.add(url)

            # Pending: It counts the sitemap files that have bee requested but haven't been answered yet.
            # +1 in _sitemap_requests, each time a sitemap request is yielded 
            # -1 in parse_sitemap when the answer arrives or in sitemap_failed when the download fails
            self.pending+=1

            request = scrapy.Request(
                url= url,
                callback= self.parse_sitemap,
                dont_filter=True,
            )

            yield request



    def parse_sitemap(self, response: Response) -> Iterator[scrapy.Request]:
        """
        One sitemap file arrived: read it, then ask for its child sitemaps.
        """
        # The answer is arrived ~ no more pending
        self.pending -= 1

        print(f"Response url: {response.url}")
        print(f"Response status: {response.status}")
        
        print(f"Response body: {response.body[:100]}")  # response.body is always bytes: the content as the server sent.
        # bytes: b'<?xml version="1.0" encoding="UTF-8"?' 
        
        # the same content but decoded to text
        print(f"Response text: {response.text[:500]}")

        print(f"body: {response.body[:2]}")

        children = self.read_sitemap_file(response.url, response.status, response.body) # list[str]
        print(f"Children: {children}")

        for request in self._sitemap_requests(children):
            yield request


        



    def read_sitemap_file(self, url: str, status: int, body: bytes) -> list[str]:
        """
        Record one sitemap answer; return the child sitemap files to read next.

        Same job as SitemapReader.read() in our crawler/sitemap.py
        """

        if status != 200:
            self.errors.append(f"{url}: HTTP {status}")
            print(f"    {url}: HTTP {status}, not read")

            return []


        try:
            # unpack the tuple ~ tuple: (list[SitemapEntry], list[str])
            pages, children = parse_sitemap_xml(body)
            print(f"Page: {pages[:200]}")
            print(f"Children: {children}")

        except (ValueError, OSError) as exc:
            self.errors.append(f"{url}: {exc}")
            return []



        if children:
            print(f"   {url}: sitemap index with {len(children)} child sitemaps")
            return children

            
        added = 0 # pages not listed by an earlier sitemap
        for page in pages:
            if page.url in self.listed:
                continue # already listed: keep one copy

            self.listed.add(page.url)
            self.entries.append(page)
            added+=1




        print(f"    {url}: {len(pages)} pages ({added}) news")
        return []





    # --- 3. The pages the sitemaps list -------------------------------------------
    
    def _page_requests(self) -> Iterator[scrapy.Request]:
        """
        Print the listed pages; yield requests for the first ones robots.txt allows.
        
        """

        print(f"\n3. The sitemaps list {len(self.entries)} pages ({len(self.errors)}) sitemap errors")

        for entry in self.entries[:self.SHOW_PAGES]:
            print(f"    {entry.url}     lastmod: {entry.lastmod}")


        if len(self.entries) > SHOW_PAGES:
            print(f"   ... and {len(self.entries) - SHOW_PAGES} more")


        print(f"\n4.    Downloading up to {self.max_pages}")
        chosen = 0 # page requests yielded so far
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
        """
        Return True if robots.txt lets this spider download 'url'.
        """

        if self.robots is None:
           return True # no robots.txt; everything is allowed

        else:
            return self.robots.can_fetch(url, USER_AGENT) 


    # --- 4. download and extract ---------------------------------------

    def parse_page(self, response: Response) -> Iterator[dict[str, str | None]]:
        """
        Print the page's title and the start of its main text; yield the page as an item.
        """         
        self.downloaded +=1
        content_type = response.headers.get(b"Content-Type", b"").decode("latin-1") #str
        print(f"Content-Type: {content_type}")


        if response.status != 200:
            print(f"    HTTP {response.status}: {response.url}")
            return


        if not isinstance(response, TextResponse) or "html" not in content_type.lower():
            print(f"   not an HTML page ({content_type}): {response.url}")
            return

        title = response.css("title::text").get()   #str | None: the <title> text, found with a CSS selector
        print(title)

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



def main():
    process = CrawlerProcess(settings={"LOGLEVEL":"WARNING", "DOWNLOAD_DELAY": 1.0,  "FEEDS": {"pages.json": {"format": "json", "encoding": "utf8", "indent": 2, "mode": "overwrite"}},})
    process.crawl(SitemapTestSpider, site = "https://www.educationaboveall.org" )
    process.start()


if __name__ == "__main__":
    main()