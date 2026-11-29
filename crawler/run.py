from dataclasses import dataclass, field
from sitemap import RobotsRules, SitemapEntry, SitemapReader



# # --- one Whole run ------
# @dataclass
# class CrawlJob:
#     """
#     What the site spider needs for one run, and what it finds out (shared with crawler/spider.py).


#     How the fields are used in one run
#         1) run.py creates the job with the six inputs.
#         2) SiteSpider reads the sitemaps. (reader) counts the files and collects the pages they list.
#         3) When every sitemap is answered, _page_requests() fills entries with the allowed pages and planned with the URLs it sends for download, skipping unchanged pages. Then it sets pages_planned = True.
#         4) Each time a download finishes, its URL is added with handled.add(url).
#         5) After the crawl, run.py reads the results:
#             * If crashes isn't empty, the run fails and nothing is deleted.
#             * planned minus handled gives the pages the time budget didn't reach.
#             * entries shows which stored pages are still listed. Stored pages that aren't listed anymore are stale.

#     """

#     # settings: CrawlSettings # 
#     robots: dict[str, RobotsRules]  # host -> its robots.txt rules, check before page is chosen
#     sitemap_urls: list[str]     # where reading the sitemaps starts
#     #existing: dict[str, StoredPage] # the page files already stored in Blob: unchanged ones are skipped, stale one are deleted
#     #report: CrawlReport    # the counts for this run, printed at the end
#     #sync: PageSync     # saves each page to Blob as it arrives

#     # --- filled in by the SiteSpider during run (they start empty) ---
#     reader: SitemapReader = field(default_factory=SitemapReader)    # count the sitemap files, collect the pagesd they list
#     pages_planned: bool = False # True once every sitemap was read and the pages to download were chosen
#     entries: list[SitemapEntry] = field(default_factory=list) # pages listed, after filters and MAX_PAGES
#     planned: list[str] = field(default_factory=list)    # URLs sent for download
#     handled: set[str] = field(default_factory=set)      # URLs whose download finished, whatever the outcome
#     crashes: list[str] = field(default_factory=list)    # errors in our own code during the crawl (bugs)