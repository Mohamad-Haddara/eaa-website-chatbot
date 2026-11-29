"""Crawler settings, read from environment variables (same names in upper case)."""

from __future__ import annotations

import re
from urllib.parse import urlsplit

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

DEFAULT_EXCLUDE = (
    r"/(user|admin|search|node/\d+/(edit|delete))(/|$)"
    r"|\.(pdf|jpe?g|png|gif|svg|webp|zip|docx?|xlsx?|pptx?|mp4|mp3)$"
)


class CrawlerSettings(BaseSettings):
    """All crawler settings, with safe defaults."""

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    # --- What to crawl ---------------------------------------------------------------
    crawl_sites: str = ""  # comma-separated site roots: "https://www.site-a.org,https://site-b.org"
    sitemap_urls: str = ""  # optional; default = robots.txt "Sitemap:" lines, else <site>/sitemap.xml
    include_paths: str = ""  # optional regex; when set, only matching URL paths are crawled
    exclude_paths: str = DEFAULT_EXCLUDE  # regex of URL paths never crawled
    max_pages: int = Field(3000, ge=1)  # most pages crawled, counted after robots.txt and the path rules

    # --- How politely ----------------------------------------------------------------
    concurrency: int = Field(4, ge=1)  # downloads in progress at the same time
    request_delay_seconds: float = Field(0.5, ge=0)  # gap between two requests to one site, across all
    #   workers; a longer "Crawl-delay" in the site's robots.txt wins
    timeout_seconds: float = 20.0
    max_page_bytes: int = 5_000_000
    min_text_chars: int = 200  # pages with less main text (menus, empty listings) are skipped
    user_agent: str = "EAA-Website-Chatbot-Crawler/1.0"

    # --- Where the text goes -----------------------------------------------------------
    storage_account_url: str = ""  # https://<account>.blob.core.windows.net
    website_container: str = "website-pages"
    search_endpoint: str = ""  # https://<search>.search.windows.net
    website_indexer: str = "eaa-website-indexer"
    run_indexer: bool = True  # start the website indexer when something changed

    # --- How long ----------------------------------------------------------------------
    time_budget_seconds: float = Field(6000.0, gt=0)  # stop starting downloads after this long (those under
    #   way get up to 5 more minutes); keep it about 20 minutes under the job's replicaTimeout so the run
    #   ends cleanly, with its report (Bicep sets both)
    refetch_after_days: float = Field(14.0, gt=0)  # re-read every page at least this often, even when
    #   its sitemap <lastmod> says it hasn't changed

    # --- Safety ------------------------------------------------------------------------
    max_delete_fraction: float = 0.3  # never delete more than 30% of stored pages in one run
    delete_after_bad_crawls: int = Field(3, ge=1)  # a page that comes back empty, not HTML or blocked
    #   keeps its old file until this happens this many runs in a row (a 404 or 410 deletes at once)
    dry_run: bool = False  # fetch and extract only; no writes, no deletes, no indexer run

    @property
    def site_list(self) -> list[str]:
        """Return CRAWL_SITES as a list of origins. Example: ["https://www.example.org"]"""
        return [s.strip().rstrip("/") for s in self.crawl_sites.split(",") if s.strip()]

    @property
    def sitemap_list(self) -> list[str]:
        """Return SITEMAP_URLS as a list (empty when not set)."""
        return [s.strip() for s in self.sitemap_urls.split(",") if s.strip()]

    @property
    def allowed_hosts(self) -> set[str]:
        """Return the host names the crawler may fetch, taken from CRAWL_SITES."""
        return {(urlsplit(site).hostname or "").lower() for site in self.site_list}

    def path_allowed(self, url: str) -> bool:
        """Return True if the URL's path passes INCLUDE_PATHS and EXCLUDE_PATHS."""
        path = urlsplit(url).path or "/"
        if self.include_paths and not re.search(self.include_paths, path, re.IGNORECASE):
            return False
        return not (self.exclude_paths and re.search(self.exclude_paths, path, re.IGNORECASE))
