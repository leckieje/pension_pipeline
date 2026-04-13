import hashlib
import json
import logging
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Optional

import requests

from config import settings

logger = logging.getLogger(__name__)

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (compatible; PensionFundResearchBot/1.0; "
        "+https://example.com/bot)"
    ),
}

# Sidecar metadata file extension — stores ETag, Last-Modified, URL
META_EXT = ".meta.json"


@dataclass
class DownloadResult:
    url: str
    local_path: Optional[Path]
    content_hash: Optional[str]
    from_cache: bool = False
    skipped: bool = False   # True if HTTP headers indicate no change
    error: Optional[str] = None

    @property
    def success(self) -> bool:
        return self.error is None and self.local_path is not None


def download(url: str, delay: float = settings.REQUEST_DELAY_SECONDS) -> DownloadResult:
    """
    Download a PDF to the local cache directory.

    - If the file already exists and HTTP headers (ETag/Last-Modified) are
      unchanged, returns immediately with skipped=True.
    - If the file exists but headers changed (or no headers), re-downloads.
    - Returns a DownloadResult with the local path and SHA-256 hash.
    """
    cache_path = _cache_path_for(url)
    meta_path = cache_path.with_suffix("").with_suffix("").parent / (cache_path.stem + META_EXT)

    # Load existing metadata if present
    existing_meta = _load_meta(meta_path)

    time.sleep(delay)
    try:
        # Build conditional request headers if we have prior metadata
        req_headers = dict(HEADERS)
        if existing_meta:
            if existing_meta.get("etag"):
                req_headers["If-None-Match"] = existing_meta["etag"]
            elif existing_meta.get("last_modified"):
                req_headers["If-Modified-Since"] = existing_meta["last_modified"]

        resp = requests.get(url, headers=req_headers, timeout=60, stream=True)

        if resp.status_code == 304:
            # Server confirmed: not modified
            logger.debug("PDF not modified (304): %s", url)
            return DownloadResult(
                url=url,
                local_path=cache_path if cache_path.exists() else None,
                content_hash=existing_meta.get("content_hash"),
                from_cache=True,
                skipped=True,
            )

        if resp.status_code != 200:
            return DownloadResult(
                url=url,
                local_path=None,
                content_hash=None,
                error=f"HTTP {resp.status_code}",
            )

        content_type = resp.headers.get("Content-Type", "").lower()
        if "pdf" not in content_type and not url.lower().endswith(".pdf"):
            # Not a PDF — caller should handle as HTML
            return DownloadResult(
                url=url,
                local_path=None,
                content_hash=None,
                error=f"not_pdf: content-type={content_type}",
            )

        # Stream to disk
        content = resp.content
        content_hash = hashlib.sha256(content).hexdigest()

        # Skip write if content hash unchanged (same bytes, different headers)
        if (
            cache_path.exists()
            and existing_meta
            and existing_meta.get("content_hash") == content_hash
        ):
            logger.debug("PDF content unchanged (hash match): %s", url)
            return DownloadResult(
                url=url,
                local_path=cache_path,
                content_hash=content_hash,
                from_cache=True,
                skipped=True,
            )

        cache_path.parent.mkdir(parents=True, exist_ok=True)
        cache_path.write_bytes(content)

        # Save metadata sidecar
        _save_meta(
            meta_path,
            {
                "url": url,
                "content_hash": content_hash,
                "etag": resp.headers.get("ETag", ""),
                "last_modified": resp.headers.get("Last-Modified", ""),
                "downloaded_at": datetime.utcnow().isoformat(),
            },
        )

        logger.info("Downloaded PDF (%d KB): %s", len(content) // 1024, url)
        return DownloadResult(
            url=url,
            local_path=cache_path,
            content_hash=content_hash,
            from_cache=False,
        )

    except requests.RequestException as e:
        logger.warning("PDF download failed for %s: %s", url, e)
        return DownloadResult(url=url, local_path=None, content_hash=None, error=str(e))


def _cache_path_for(url: str) -> Path:
    """Derive a stable local filename from the URL hash."""
    url_hash = hashlib.sha256(url.encode()).hexdigest()[:24]
    return settings.PDF_CACHE_DIR / f"{url_hash}.pdf"


def _load_meta(meta_path: Path) -> Optional[dict]:
    try:
        return json.loads(meta_path.read_text())
    except (FileNotFoundError, json.JSONDecodeError):
        return None


def _save_meta(meta_path: Path, data: dict):
    meta_path.parent.mkdir(parents=True, exist_ok=True)
    meta_path.write_text(json.dumps(data, indent=2))
