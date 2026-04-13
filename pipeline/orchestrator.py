import csv
import hashlib
import logging
from pathlib import Path
from typing import Optional

import pdfplumber

from config import settings
from db.database import Database
from pipeline.crawler.static_crawler import fetch, CrawlerResult
from pipeline.crawler.pdf_downloader import download as pdf_download
from pipeline.extractor.html_extractor import extract as html_extract
from pipeline.extractor.pdf_extractor import extract as pdf_extract, _extract_full_text
from pipeline.extractor.llm_extractor import extract as llm_extract
from pipeline.output.writer import write_run_output
from pipeline.validation.models import FundSource
from pipeline.validation.validator import validate

logger = logging.getLogger(__name__)


def load_sources(csv_path: Path = settings.SOURCES_CSV) -> list[FundSource]:
    sources = []
    with open(csv_path, newline="", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        for row in reader:
            name = row.get("pension_fund_name", "").strip()
            url = row.get("url", "").strip()
            if not name or not url:
                continue
            sources.append(
                FundSource(
                    pension_fund_name=name,
                    url=url,
                    source_type=row.get("source_type", "auto").strip() or "auto",
                    notes=row.get("notes", "").strip(),
                )
            )
    return sources


def run_pipeline(
    sources_csv: Optional[Path] = None,
    force_recheck: bool = False,
    limit: Optional[int] = None,
    dry_run: bool = False,
) -> dict:
    """Main pipeline entry point. Returns a stats dict summarising the run."""
    db = Database()
    sources = load_sources(sources_csv or settings.SOURCES_CSV)

    if limit:
        sources = sources[:limit]

    if not sources:
        logger.warning("No sources found in fund_sources.csv — nothing to do.")
        return {}

    run_id = db.start_run()
    logger.info("Starting run %s for %d sources", run_id, len(sources))

    stats = {
        "sources_checked": 0,
        "sources_skipped": 0,
        "sources_processed": 0,
        "rows_extracted": 0,
        "rows_flagged": 0,
        "claude_calls": 0,
    }
    all_records = []

    for source in sources:
        stats["sources_checked"] += 1
        logger.info("[%d/%d] %s", stats["sources_checked"], len(sources), source.url)

        if dry_run:
            logger.info("  DRY RUN — skipping fetch")
            continue

        records = _process_source(source, run_id, db, force_recheck, stats)
        all_records.extend(records)

    stats["rows_extracted"] = len(all_records)
    stats["rows_flagged"] = sum(1 for r in all_records if r.get("review_flag"))

    # Attach cost summary to stats for output writer
    cost = db.get_claude_cost_summary(run_id)
    stats["claude_calls"] = cost.get("calls", 0)
    stats["claude_cost_usd"] = cost.get("estimated_cost_usd", 0.0)

    if not dry_run and all_records:
        out_dir = write_run_output(all_records, run_id, stats)
        logger.info("Output written to %s", out_dir)
    elif not dry_run:
        logger.info("No records extracted this run.")

    db.finish_run(run_id, stats)
    _print_summary(stats, run_id)
    return stats


def _process_source(
    source: FundSource,
    run_id: str,
    db: Database,
    force_recheck: bool,
    stats: dict,
) -> list[dict]:
    """Fetch, extract, validate, and persist records for one source."""
    is_pdf_url = (
        source.source_type == "pdf"
        or source.url.lower().endswith(".pdf")
    )

    if is_pdf_url:
        return _process_pdf_source(source, run_id, db, force_recheck, stats)
    else:
        return _process_html_source(source, run_id, db, force_recheck, stats)


def _process_html_source(
    source: FundSource,
    run_id: str,
    db: Database,
    force_recheck: bool,
    stats: dict,
) -> list[dict]:
    result: CrawlerResult = fetch(source.url)
    if not result.success:
        logger.warning("  Fetch failed: %s", result.error)
        return []

    content_hash = hashlib.sha256(result.raw_content).hexdigest()
    if not _should_process(source.url, content_hash, db, force_recheck, stats):
        return []

    stats["sources_processed"] += 1
    raw_records = []

    if result.content_type == "html" and result.html:
        extraction = html_extract(result.html, source.url, source.pension_fund_name)
        logger.info(
            "  HTML: %d tables, %d relevant, %d records",
            extraction.table_count_found,
            extraction.table_count_relevant,
            len(extraction.records),
        )
        raw_records = extraction.records

        # Also process any PDFs discovered on the page
        if result.discovered_pdf_urls:
            logger.info("  Found %d PDF links on page", len(result.discovered_pdf_urls))
            for pdf_url in result.discovered_pdf_urls[:3]:
                pdf_records = _fetch_and_extract_pdf(
                    pdf_url, source.pension_fund_name, run_id, db, stats
                )
                raw_records.extend(pdf_records)

        # Claude fallback: if no records found from HTML, try LLM on page text
        if not raw_records and result.html:
            from bs4 import BeautifulSoup
            page_text = BeautifulSoup(result.html, "lxml").get_text(separator="\n")
            raw_records = _try_llm_fallback(
                page_text, source.pension_fund_name, source.url, run_id, db, stats
            )

    elif result.content_type == "pdf":
        return _process_pdf_source(source, run_id, db, force_recheck, stats)

    return _validate_and_persist(raw_records, run_id, db)


def _process_pdf_source(
    source: FundSource,
    run_id: str,
    db: Database,
    force_recheck: bool,
    stats: dict,
) -> list[dict]:
    dl = pdf_download(source.url)

    if dl.skipped:
        logger.info("  PDF unchanged (cache hit) — skipping")
        stats["sources_skipped"] += 1
        return []

    if not dl.success:
        logger.warning("  PDF download failed: %s", dl.error)
        return []

    content_hash = dl.content_hash or ""
    if not _should_process(source.url, content_hash, db, force_recheck, stats):
        return []

    stats["sources_processed"] += 1
    raw_records = _fetch_and_extract_pdf(
        source.url, source.pension_fund_name, run_id, db, stats,
        local_path=dl.local_path,
    )
    return _validate_and_persist(raw_records, run_id, db)


def _fetch_and_extract_pdf(
    url: str,
    pension_fund_name: str,
    run_id: str,
    db: Database,
    stats: dict,
    local_path=None,
) -> list[dict]:
    """Download (if needed), extract records from a PDF, with Claude fallback."""
    if local_path is None:
        dl = pdf_download(url)
        if not dl.success or dl.skipped:
            return []
        local_path = dl.local_path

    extraction = pdf_extract(local_path, url, pension_fund_name)

    if not extraction.success:
        logger.warning("  PDF extraction error: %s", extraction.error)
        return []

    logger.info(
        "  PDF: %d pages, %d tables, %d relevant, %d records [%s]",
        extraction.pages_processed,
        extraction.tables_found,
        extraction.tables_relevant,
        len(extraction.records),
        extraction.extraction_method,
    )

    # Check whether rule-based results warrant a Claude fallback
    if _needs_llm_fallback(extraction.records):
        logger.info("  Rule-based confidence low — invoking Claude fallback")
        try:
            with pdfplumber.open(local_path) as pdf:
                full_text = _extract_full_text(pdf, min(len(pdf.pages), settings.MAX_PDF_PAGES))
        except Exception as e:
            logger.warning("  Could not re-read PDF text for LLM: %s", e)
            return extraction.records

        llm_records = _try_llm_fallback(
            full_text, pension_fund_name, url, run_id, db, stats
        )
        if llm_records:
            return llm_records

    return extraction.records


def _needs_llm_fallback(records: list[dict]) -> bool:
    """
    Return True if rule-based results are absent or all below the LLM threshold.
    """
    if not records:
        return True
    # Pre-validate to check average confidence
    validated = [validate(r) for r in records]
    avg_confidence = sum(v.confidence_score for v in validated) / len(validated)
    return avg_confidence < settings.LLM_FALLBACK_THRESHOLD


def _try_llm_fallback(
    text: str,
    pension_fund_name: str,
    source_url: str,
    run_id: str,
    db: Database,
    stats: dict,
) -> list[dict]:
    """Invoke Claude and log token usage. Returns raw record dicts."""
    has_auth = (
        settings.ANTHROPIC_API_KEY
        or settings.BEDROCK_API_KEY
        or settings.USE_BEDROCK
        or settings.ANTHROPIC_BASE_URL
    )
    if not has_auth:
        logger.debug("  Skipping LLM fallback — no API credentials configured")
        return []

    llm_result = llm_extract(text, pension_fund_name, source_url)

    if not llm_result.success:
        logger.warning("  LLM extraction failed: %s", llm_result.error)
        return []

    # Log each chunk's usage as one DB record per source
    if llm_result.chunks_sent > 0:
        db.log_claude_call(
            run_id=run_id,
            source_url=source_url,
            model=settings.CLAUDE_MODEL,
            input_tokens=llm_result.input_tokens,
            output_tokens=llm_result.output_tokens,
            cache_read_tokens=llm_result.cache_read_tokens,
            cache_write_tokens=llm_result.cache_write_tokens,
        )
        stats["claude_calls"] = stats.get("claude_calls", 0) + llm_result.chunks_sent
        logger.info(
            "  LLM: %d chunks, %d records, %d input tokens, %d cache-read tokens",
            llm_result.chunks_sent,
            len(llm_result.records),
            llm_result.input_tokens,
            llm_result.cache_read_tokens,
        )

    return llm_result.records


def _should_process(
    url: str,
    content_hash: str,
    db: Database,
    force_recheck: bool,
    stats: dict,
) -> bool:
    """Check change detection. Returns True if we should extract; updates DB state."""
    stored = db.get_source_state(url)
    changed = stored is None or stored["content_hash"] != content_hash

    if not force_recheck and not changed:
        logger.info("  No change detected — skipping")
        stats["sources_skipped"] += 1
        db.upsert_source_state(url, content_hash, changed=False)
        return False

    db.upsert_source_state(url, content_hash, changed=True)
    return True


def _validate_and_persist(raw_records: list[dict], run_id: str, db: Database) -> list[dict]:
    validated = []
    for raw in raw_records:
        vr = validate(raw)
        record_dict = vr.to_dict()
        record_dict["run_id"] = run_id
        db.insert_record(run_id, record_dict)
        validated.append(record_dict)

    flagged = sum(1 for r in validated if r.get("review_flag"))
    if validated:
        logger.info("  Validated %d records (%d flagged)", len(validated), flagged)
    return validated


def _print_summary(stats: dict, run_id: str):
    print("\n--- Run Summary ---")
    print(f"Run ID:            {run_id}")
    print(f"Sources checked:   {stats['sources_checked']}")
    print(f"Sources skipped:   {stats['sources_skipped']}")
    print(f"Sources processed: {stats['sources_processed']}")
    print(f"Rows extracted:    {stats['rows_extracted']}")
    print(f"Rows flagged:      {stats['rows_flagged']}")
    print(f"Claude API calls:  {stats.get('claude_calls', 0)}")
    cost = stats.get("claude_cost_usd")
    if cost is not None:
        print(f"Est. API cost:     ${cost:.4f}")
    print("-------------------\n")
