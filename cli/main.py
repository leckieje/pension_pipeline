import argparse
import logging
import subprocess
import sys
from pathlib import Path


def _setup_logging(level: str = "INFO"):
    logging.basicConfig(
        level=getattr(logging, level.upper(), logging.INFO),
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )


def cmd_run(args):
    from pipeline.orchestrator import run_pipeline
    run_pipeline(
        sources_csv=Path(args.sources) if args.sources else None,
        force_recheck=args.force_recheck,
        limit=args.limit,
        dry_run=args.dry_run,
    )


def cmd_status(args):
    from db.database import Database
    db = Database()
    run = db.get_last_run()
    if not run:
        print("No runs found.")
        return
    print("\n--- Last Run ---")
    for key in run.keys():
        print(f"  {key:<20} {run[key]}")
    print("----------------\n")


def cmd_review(args):
    import glob
    import os
    from config import settings

    pattern = str(settings.OUTPUT_DIR / "run_*" / "review_required.csv")
    files = sorted(glob.glob(pattern))
    if not files:
        print("No review files found. Run the pipeline first.")
        return

    latest = files[-1]
    print(f"Opening: {latest}")
    if sys.platform == "darwin":
        subprocess.run(["open", latest])
    elif sys.platform == "win32":
        subprocess.run(["start", latest], shell=True)
    else:
        subprocess.run(["xdg-open", latest])


def cmd_add_source(args):
    from config import settings
    import csv

    print("Add a new fund source")
    name = input("  Pension fund name: ").strip()
    url = input("  URL: ").strip()
    source_type = input("  Source type [auto/html/pdf/mixed] (default: auto): ").strip() or "auto"
    notes = input("  Notes (optional): ").strip()

    if not name or not url:
        print("Name and URL are required.")
        return

    with open(settings.SOURCES_CSV, "a", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow([name, url, source_type, notes])

    print(f"Added: {name} → {url}")


def cmd_schedule(args):
    from scheduler.scheduler import start
    start(mode=args.mode)


def cmd_test_source(args):
    import hashlib
    from pipeline.crawler.static_crawler import fetch
    from pipeline.crawler.pdf_downloader import download as pdf_download
    from pipeline.extractor.html_extractor import extract as html_extract
    from pipeline.extractor.pdf_extractor import extract as pdf_extract
    from pipeline.validation.validator import validate

    url = args.url
    is_pdf = url.lower().endswith(".pdf")
    print(f"\nTesting: {url}\n")

    if is_pdf:
        print("Detected PDF source — downloading...")
        dl = pdf_download(url, delay=0)
        if not dl.success:
            print(f"Download failed: {dl.error}")
            return
        print(f"Local path:    {dl.local_path}")
        print(f"Content hash:  {dl.content_hash[:16]}...")
        print(f"From cache:    {dl.from_cache}")

        extraction = pdf_extract(dl.local_path, url, "TEST_FUND")
        print(f"\nPages processed: {extraction.pages_processed}")
        print(f"Tables found:    {extraction.tables_found}")
        print(f"Tables relevant: {extraction.tables_relevant}")
        print(f"Text quality:    {extraction.text_quality:.2f}")
        print(f"Method:          {extraction.extraction_method}")
        print(f"Records found:   {len(extraction.records)}")
        if extraction.error:
            print(f"Error:           {extraction.error}")
        _print_records(extraction.records, validate)
        return

    result = fetch(url, delay=0)
    if not result.success:
        print(f"Fetch failed: {result.error}")
        return

    content_hash = hashlib.sha256(result.raw_content).hexdigest()
    print(f"Content type:  {result.content_type}")
    print(f"HTTP status:   {result.http_status}")
    print(f"Content hash:  {content_hash[:16]}...")
    print(f"Content size:  {len(result.raw_content)} bytes")

    if result.content_type == "html" and result.html:
        print(f"Tables found:  {result.table_count()}")
        print(f"PDF links:     {len(result.discovered_pdf_urls)}")
        if result.discovered_pdf_urls:
            for u in result.discovered_pdf_urls[:5]:
                print(f"  {u}")

        extraction = html_extract(result.html, url, "TEST_FUND")
        print(f"\nRelevant tables: {extraction.table_count_relevant}")
        print(f"Records found:   {len(extraction.records)}")
        _print_records(extraction.records, validate)

    elif result.content_type == "pdf":
        # Redirect to PDF path
        print("Page resolved to PDF — re-testing as PDF...")
        from pipeline.crawler.pdf_downloader import download as pdf_dl
        dl = pdf_dl(url, delay=0)
        if dl.success:
            extraction = pdf_extract(dl.local_path, url, "TEST_FUND")
            print(f"Records found: {len(extraction.records)}")
            _print_records(extraction.records, validate)


def _print_records(records, validate_fn):
    for i, raw in enumerate(records[:10], 1):
        vr = validate_fn(raw)
        flag = "REVIEW" if vr.review_flag else "OK"
        print(f"\n  [{i}] [{flag}] score={vr.confidence_score}")
        print(f"       fund:        {vr.fund_name}")
        print(f"       manager:     {vr.manager}")
        print(f"       amount:      {vr.commitment_amount_raw}")
        print(f"       usd_mm:      {vr.commitment_amount_usd_millions}")
        print(f"       vintage:     {vr.vintage_year}")
        print(f"       asset class: {vr.asset_class}")
        if vr.review_reason:
            print(f"       reasons:     {vr.review_reason}")


def main():
    from config import settings
    _setup_logging(settings.LOG_LEVEL)

    parser = argparse.ArgumentParser(
        prog="pension-pipeline",
        description="Pension fund private capital data extraction pipeline",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    # run
    p_run = subparsers.add_parser("run", help="Run the pipeline now")
    p_run.add_argument("--sources", help="Path to fund_sources.csv override")
    p_run.add_argument("--force-recheck", action="store_true", help="Ignore change detection")
    p_run.add_argument("--limit", type=int, help="Only process first N sources")
    p_run.add_argument("--dry-run", action="store_true", help="Show what would run without fetching")
    p_run.set_defaults(func=cmd_run)

    # status
    p_status = subparsers.add_parser("status", help="Show last run summary")
    p_status.set_defaults(func=cmd_status)

    # review
    p_review = subparsers.add_parser("review", help="Open latest review_required.csv")
    p_review.set_defaults(func=cmd_review)

    # add-source
    p_add = subparsers.add_parser("add-source", help="Add a new fund source interactively")
    p_add.set_defaults(func=cmd_add_source)

    # schedule
    p_sched = subparsers.add_parser("schedule", help="Start the recurring scheduler (blocks)")
    p_sched.add_argument(
        "--mode",
        choices=["daily", "weekly"],
        default="daily",
        help="Run daily (default) or weekly on Mondays",
    )
    p_sched.set_defaults(func=cmd_schedule)

    # test-source
    p_test = subparsers.add_parser("test-source", help="Test extraction for a single URL")
    p_test.add_argument("url", help="URL to test")
    p_test.set_defaults(func=cmd_test_source)

    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
