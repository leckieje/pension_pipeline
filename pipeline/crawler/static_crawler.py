import logging
import time
from dataclasses import dataclass, field
from datetime import datetime
from typing import Optional
from urllib.parse import urljoin, urlparse

import requests
from bs4 import BeautifulSoup

from config import settings

logger = logging.getLogger(__name__)

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (compatible; PensionFundResearchBot/1.0; "
        "+https://example.com/bot)"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.5",
}


@dataclass
class CrawlerResult:
    url: str
    content_type: str          # "html" | "pdf" | "unknown"
    raw_content: bytes
    html: Optional[str]
    discovered_pdf_urls: list = field(default_factory=list)
    fetched_at: datetime = field(default_factory=datetime.utcnow)
    http_status: int = 200
    error: Optional[str] = None

    @property
    def success(self) -> bool:
        return self.error is None and self.http_status == 200

    def table_count(self) -> int:
        if not self.html:
            return 0
        soup = BeautifulSoup(self.html, "lxml")
        return len(soup.find_all("table"))


def fetch(url: str, delay: float = settings.REQUEST_DELAY_SECONDS) -> CrawlerResult:
    """Fetch a URL. Returns a CrawlerResult with raw content and discovered PDF links."""
    time.sleep(delay)
    try:
        resp = requests.get(url, headers=HEADERS, timeout=30, allow_redirects=True)
        content_type = resp.headers.get("Content-Type", "").lower()

        if "pdf" in content_type or url.lower().endswith(".pdf"):
            return CrawlerResult(
                url=url,
                content_type="pdf",
                raw_content=resp.content,
                html=None,
                http_status=resp.status_code,
            )

        html = resp.text
        soup = BeautifulSoup(html, "lxml")
        pdf_urls = _discover_pdf_links(soup, url)

        return CrawlerResult(
            url=url,
            content_type="html",
            raw_content=resp.content,
            html=html,
            discovered_pdf_urls=pdf_urls,
            http_status=resp.status_code,
        )

    except requests.RequestException as e:
        logger.warning("Fetch failed for %s: %s", url, e)
        return CrawlerResult(
            url=url,
            content_type="unknown",
            raw_content=b"",
            html=None,
            http_status=0,
            error=str(e),
        )


def _discover_pdf_links(soup: BeautifulSoup, base_url: str) -> list[str]:
    """Find all PDF links on a page that may contain investment data."""
    pdf_urls = []
    keywords = {
        "annual", "report", "cafr", "investment", "portfolio",
        "private equity", "alternative", "comprehensive",
    }
    for a in soup.find_all("a", href=True):
        href = a["href"].lower()
        text = a.get_text(strip=True).lower()
        if href.endswith(".pdf") or "pdf" in href:
            # Prefer links whose text or URL suggests investment content
            combined = href + " " + text
            if any(kw in combined for kw in keywords):
                full_url = urljoin(base_url, a["href"])
                pdf_urls.append(full_url)
    return pdf_urls
