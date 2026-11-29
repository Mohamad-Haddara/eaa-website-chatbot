"""Main-text extraction: keeps the article text of a page and drops menus, footers and cookie bars."""

from __future__ import annotations

import re
from dataclasses import dataclass

import trafilatura

_HTML_LANG = re.compile(r"<html[^>]*\blang=[\"']?([A-Za-z]{2,3})", re.IGNORECASE)
_TITLE = re.compile(r"<title[^>]*>(.*?)</title>", re.IGNORECASE | re.DOTALL)
_NUMERIC_REF = re.compile(r"&#(?:[xX]([0-9a-fA-F]{1,8})|([0-9]{1,10}));?")


def _xml_char(code: int) -> bool:
    """Return True if `code` is a character XML allows (trafilatura works on an XML tree)."""
    return code in (0x9, 0xA, 0xD) or 0x20 <= code <= 0xD7FF or 0xE000 <= code <= 0xFFFD or 0x10000 <= code <= 0x10FFFF


def drop_invalid_references(html: str) -> str:
    """Return `html` with character references to non-XML characters (&#x1;, &#xFFFF;...) made spaces.

    One such reference, often pasted in by a text editor, makes trafilatura return nothing
    for the whole page, which would look like an empty page.
    """

    def replace(match: re.Match[str]) -> str:
        code = int(match.group(1), 16) if match.group(1) else int(match.group(2))
        return match.group(0) if _xml_char(code) else " "

    return _NUMERIC_REF.sub(replace, html)


@dataclass(frozen=True)
class Page:
    """The text kept from one web page."""

    url: str
    title: str
    text: str
    lang: str | None  # from <html lang="...">, e.g. "en" or "ar"; None if the page doesn't say


def page_language(html: str) -> str | None:
    """Return the two- or three-letter code in <html lang="...">, lower-cased, or None."""
    match = _HTML_LANG.search(html[:5000])
    return match.group(1).lower() if match else None


def extract_page(html: str, url: str, min_chars: int = 200) -> Page | None:
    """Return the page's title and main text, or None if it has less than `min_chars` of text.

    trafilatura removes boilerplate (navigation, footer, sidebars) and keeps headings,
    paragraphs, lists and tables as plain text.

    The same HTML always gives the same text. `deduplicate` must stay False: when it is on,
    trafilatura remembers text across pages and drops a paragraph once it has seen it a few
    times, so a page's text would depend on which pages were crawled before it. Pages would
    then look "changed" from night to night and be re-embedded for nothing.
    """
    html = drop_invalid_references(html)  # REVIEW FIX: one &#x1; used to make the page look empty
    text = trafilatura.extract(
        html,
        url=url,
        output_format="txt",
        include_comments=False,
        include_tables=True,
        include_links=False,
        include_images=False,
        favor_precision=True,
        deduplicate=False,
    )
    if not text or len(text.strip()) < min_chars:
        return None
    metadata = trafilatura.extract_metadata(html, default_url=url)
    title = (metadata.title if metadata and metadata.title else "") or ""
    if not title and (match := _TITLE.search(html)):
        title = re.sub(r"\s+", " ", match.group(1)).strip()
    return Page(url=url, title=(title or url)[:300], text=text.strip(), lang=page_language(html))