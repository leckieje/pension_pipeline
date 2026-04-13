"""
Import historical commitment data from the WSJ baseline CSV into the database,
and auto-populate fund_sources.csv with unique source URLs per LP.

Usage:
    python scripts/import_baseline.py
    python scripts/import_baseline.py --csv data/wsj_baseline.csv
"""

import argparse
import csv
import re
import sys
import uuid
from collections import defaultdict
from datetime import datetime
from pathlib import Path

# Allow running from project root
sys.path.insert(0, str(Path(__file__).parent.parent))

from db.database import Database
from config import settings


def parse_date(raw: str) -> str:
    """Normalise various date formats to ISO (YYYY-MM-DD) or return raw."""
    raw = raw.strip()
    for fmt in ("%m/%d/%Y", "%Y-%m-%d", "%m/%Y", "%Y"):
        try:
            return datetime.strptime(raw, fmt).strftime("%Y-%m-%d")
        except ValueError:
            continue
    return raw


def extract_link(raw: str) -> str:
    """Pull the bare URL out of an <a href='...'> string or return as-is."""
    match = re.search(r"href=['\"]([^'\"]+)['\"]", raw)
    if match:
        return match.group(1).strip()
    return raw.strip()


def import_baseline(csv_path: Path, db: Database) -> tuple[int, int]:
    """
    Insert rows from the baseline CSV into baseline_records.
    Skips rows where fund_name is empty.
    Returns (imported, skipped).
    """
    imported = skipped = 0
    now = datetime.utcnow().isoformat()
    source_file = csv_path.name

    with open(csv_path, newline="", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        with db._get_conn() as conn:
            for row in reader:
                fund_name = row.get("Fund", "").strip()
                if not fund_name:
                    skipped += 1
                    continue

                link_raw = row.get("Link", "").strip()
                source_url = extract_link(link_raw) if link_raw else ""

                conn.execute(
                    """INSERT OR IGNORE INTO baseline_records (
                        record_id, pension_fund_name, manager, fund_name,
                        commitment_amount_raw, fund_target_raw,
                        commitment_date, source_url, source_file, imported_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        str(uuid.uuid4()),
                        row.get("Limited Partner", "").strip(),
                        row.get("Manager", "").strip(),
                        fund_name,
                        row.get("Commitment (M)", "").strip(),
                        row.get("Fund Target (M)", "").strip(),
                        parse_date(row.get("Date", "")),
                        source_url,
                        source_file,
                        now,
                    ),
                )
                imported += 1

    return imported, skipped


def build_fund_sources(csv_path: Path) -> list[dict]:
    """
    Derive one fund_sources.csv entry per (LP, source URL) pair.
    Uses the most recent link for each LP where available.
    """
    # Collect all links per LP, keeping most recent date
    lp_links: dict[str, dict] = {}  # lp_name -> {url, date}

    with open(csv_path, newline="", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        for row in reader:
            lp = row.get("Limited Partner", "").strip()
            if not lp:
                continue
            link_raw = row.get("Link", "").strip()
            url = extract_link(link_raw) if link_raw else ""
            if not url:
                continue
            date_raw = parse_date(row.get("Date", ""))

            if lp not in lp_links or date_raw > lp_links[lp]["date"]:
                # Guess source type from URL
                source_type = "pdf" if url.lower().endswith(".pdf") else "auto"
                lp_links[lp] = {"url": url, "date": date_raw, "source_type": source_type}

    sources = [
        {
            "pension_fund_name": lp,
            "url": info["url"],
            "source_type": info["source_type"],
            "notes": f"Imported from WSJ baseline; most recent link as of {info['date']}",
        }
        for lp, info in sorted(lp_links.items())
    ]
    return sources


def write_fund_sources(sources: list[dict], out_path: Path, overwrite: bool = False):
    existing_lps = set()
    if out_path.exists() and not overwrite:
        with open(out_path, newline="", encoding="utf-8") as f:
            reader = csv.DictReader(f)
            for row in reader:
                existing_lps.add(row.get("pension_fund_name", "").strip())

    new_sources = [s for s in sources if s["pension_fund_name"] not in existing_lps]
    if not new_sources:
        print(f"  No new sources to add (all {len(sources)} LPs already in fund_sources.csv)")
        return 0

    mode = "w" if overwrite or not out_path.exists() else "a"
    with open(out_path, mode, newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(
            f, fieldnames=["pension_fund_name", "url", "source_type", "notes"]
        )
        if mode == "w":
            writer.writeheader()
        writer.writerows(new_sources)

    return len(new_sources)


def main():
    parser = argparse.ArgumentParser(description="Import WSJ baseline CSV into database")
    parser.add_argument(
        "--csv",
        default=str(settings.BASE_DIR / "data" / "wsj_baseline.csv"),
        help="Path to the WSJ baseline CSV file",
    )
    parser.add_argument(
        "--overwrite-sources",
        action="store_true",
        help="Overwrite fund_sources.csv instead of appending",
    )
    parser.add_argument(
        "--skip-sources",
        action="store_true",
        help="Don't update fund_sources.csv, only import baseline records",
    )
    args = parser.parse_args()

    csv_path = Path(args.csv)
    if not csv_path.exists():
        print(f"Error: CSV not found at {csv_path}")
        sys.exit(1)

    db = Database()

    print(f"Importing baseline records from: {csv_path.name}")
    imported, skipped = import_baseline(csv_path, db)
    print(f"  Imported: {imported:,} records")
    print(f"  Skipped:  {skipped} (empty fund name)")

    if not args.skip_sources:
        print(f"\nBuilding fund_sources.csv from baseline links...")
        sources = build_fund_sources(csv_path)
        print(f"  Unique LPs with source URLs: {len(sources)}")
        added = write_fund_sources(
            sources, settings.SOURCES_CSV, overwrite=args.overwrite_sources
        )
        print(f"  Added to fund_sources.csv: {added}")

    # Summary
    with db._get_conn() as conn:
        total = conn.execute("SELECT COUNT(*) FROM baseline_records").fetchone()[0]
        unique_lps = conn.execute(
            "SELECT COUNT(DISTINCT pension_fund_name) FROM baseline_records"
        ).fetchone()[0]
    print(f"\nBaseline database now contains:")
    print(f"  {total:,} commitment records")
    print(f"  {unique_lps} unique LPs")
    print(f"\nNext step: run the pipeline to start monitoring sources for new commitments.")
    print(f"  python -m cli.main run --limit 5")


if __name__ == "__main__":
    main()
