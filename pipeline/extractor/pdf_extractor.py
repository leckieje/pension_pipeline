import logging
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

import pdfplumber

from config import settings

logger = logging.getLogger(__name__)

# Keywords indicating a table is relevant to private capital commitments
RELEVANCE_KEYWORDS = {
    "fund", "manager", "commitment", "vintage", "private equity",
    "venture", "infrastructure", "private credit", "real assets",
    "gp", "capital committed", "alternative", "partnership",
    "buyout", "growth equity", "distressed", "mezzanine",
}

# Column header → schema field mappings (lowercase)
HEADER_MAPPINGS = {
    "fund_name": [
        "fund", "fund name", "investment", "investment name",
        "name", "fund/investment", "partnership", "fund or investment",
    ],
    "manager": [
        "manager", "gp", "general partner", "firm", "manager/gp",
        "investment manager", "sponsor", "general partners",
    ],
    "commitment_amount_raw": [
        "commitment", "committed", "amount", "committed amount",
        "total commitment", "capital committed", "total committed",
        "commitment amount", "amount committed",
    ],
    "vintage_year": [
        "vintage", "vintage year", "year", "inception", "fund year",
        "inception year",
    ],
    "asset_class": [
        "asset class", "strategy", "type", "category",
        "asset type", "investment type", "sub-asset class",
        "sub asset class", "strategy type",
    ],
    "as_of_date": [
        "as of", "date", "report date", "period", "as of date",
        "reporting date",
    ],
}

SKIP_FUND_NAMES = {
    "total", "subtotal", "sub-total", "grand total",
    "total investments", "total private equity", "total portfolio",
    "total committed", "total private markets", "total alternatives",
}


@dataclass
class PDFExtractionResult:
    records: list[dict] = field(default_factory=list)
    pages_processed: int = 0
    tables_found: int = 0
    tables_relevant: int = 0
    text_quality: float = 0.0
    extraction_method: str = "pdf_rule"
    error: Optional[str] = None

    @property
    def success(self) -> bool:
        return self.error is None


def extract(pdf_path: Path, source_url: str, pension_fund_name: str) -> PDFExtractionResult:
    """
    Extract fund commitment records from a PDF file using pdfplumber.
    Tries structured table extraction first; falls back to text parsing.
    """
    if not pdf_path.exists():
        return PDFExtractionResult(error=f"file_not_found: {pdf_path}")

    try:
        with pdfplumber.open(pdf_path) as pdf:
            page_count = len(pdf.pages)
            pages_to_process = min(page_count, settings.MAX_PDF_PAGES)
            logger.debug("PDF has %d pages, processing %d", page_count, pages_to_process)

            result = PDFExtractionResult(pages_processed=pages_to_process)

            # Pass 1: structured table extraction
            table_records = _extract_from_tables(
                pdf, pages_to_process, source_url, pension_fund_name, result
            )

            if table_records:
                result.records = table_records
                result.extraction_method = "pdf_rule"
                return result

            # Pass 2: text-based extraction (for PDFs with no structured tables)
            logger.debug("No structured tables found, trying text extraction")
            full_text = _extract_full_text(pdf, pages_to_process)
            result.text_quality = _assess_text_quality(full_text)

            if result.text_quality < 0.2:
                result.error = "low_text_quality"
                return result

            text_records = _extract_from_text(
                full_text, source_url, pension_fund_name
            )
            result.records = text_records
            result.extraction_method = "pdf_text"
            return result

    except Exception as e:
        logger.warning("PDF extraction failed for %s: %s", pdf_path, e)
        return PDFExtractionResult(error=str(e))


def _extract_from_tables(
    pdf,
    pages_to_process: int,
    source_url: str,
    pension_fund_name: str,
    result: PDFExtractionResult,
) -> list[dict]:
    """Try extracting structured tables from each page."""
    all_records = []

    table_settings = {
        "vertical_strategy": "lines",
        "horizontal_strategy": "lines",
        "snap_tolerance": 3,
        "join_tolerance": 3,
        "edge_min_length": 3,
    }
    table_settings_text = {
        "vertical_strategy": "text",
        "horizontal_strategy": "text",
        "snap_tolerance": 5,
        "join_tolerance": 5,
    }

    for page_num in range(pages_to_process):
        page = pdf.pages[page_num]

        # Try line-based table detection first, then text-based
        tables = page.extract_tables(table_settings)
        if not tables:
            tables = page.extract_tables(table_settings_text)
        if not tables:
            continue

        for table in tables:
            if not table or len(table) < 2:
                continue

            result.tables_found += 1
            # Skip tables where all data collapsed into one column (bad parse)
            if _table_is_collapsed(table):
                continue
            records = _parse_table(
                table, source_url, pension_fund_name, page_num + 1
            )
            if records:
                result.tables_relevant += 1
                all_records.extend(records)

    return all_records


def _parse_table(
    table: list[list],
    source_url: str,
    pension_fund_name: str,
    page_num: int,
) -> list[dict]:
    """Parse a raw pdfplumber table (list of rows) into records."""
    if not table:
        return []

    # Find header row — first row with text content
    header_row_idx = 0
    for i, row in enumerate(table[:5]):
        if row and any(cell for cell in row if cell and str(cell).strip()):
            header_row_idx = i
            break

    headers = [
        str(cell).strip().lower() if cell else ""
        for cell in table[header_row_idx]
    ]

    # Score relevance
    header_text = " ".join(headers)
    hits = sum(1 for kw in RELEVANCE_KEYWORDS if kw in header_text)
    if hits < 1:
        return []

    # Map headers to schema fields
    mapping, method = _map_headers(headers)
    # Require at minimum a fund name AND an amount column, both non-empty and distinct
    fn_col = mapping.get("fund_name", "")
    amt_col = mapping.get("commitment_amount_raw", "")
    if not fn_col or not amt_col or fn_col == amt_col:
        return []

    records = []
    for row in table[header_row_idx + 1:]:
        if not row or all(not cell for cell in row):
            continue

        fund_name = _get_cell(row, headers, mapping.get("fund_name"))
        if not fund_name:
            continue
        if fund_name.lower().strip() in SKIP_FUND_NAMES:
            continue
        if re.match(r"^\$?[\d,]+\.?\d*$", fund_name):
            continue  # Looks like a number, not a fund name

        record = {
            "pension_fund_name": pension_fund_name,
            "fund_name": fund_name,
            "manager": _get_cell(row, headers, mapping.get("manager")),
            "commitment_amount_raw": _get_cell(row, headers, mapping.get("commitment_amount_raw")),
            "vintage_year": _parse_year(_get_cell(row, headers, mapping.get("vintage_year"))),
            "asset_class": _get_cell(row, headers, mapping.get("asset_class")),
            "as_of_date": _get_cell(row, headers, mapping.get("as_of_date")),
            "source_url": source_url,
            "extraction_method": method,
            "raw_text_snippet": f"Page {page_num}: " + str(row)[:400],
        }
        records.append(record)

    return records


def _extract_full_text(pdf, pages_to_process: int) -> str:
    """Extract all text from a PDF, concatenated."""
    parts = []
    for page_num in range(pages_to_process):
        text = pdf.pages[page_num].extract_text()
        if text:
            parts.append(text)
    return "\n".join(parts)


def _assess_text_quality(text: str) -> float:
    """
    Heuristic quality score 0-1 for extracted PDF text.
    Low score means likely scanned / garbled.
    """
    if not text or len(text) < 100:
        return 0.0

    # Check ratio of printable characters
    printable = sum(1 for c in text if c.isprintable())
    ratio = printable / len(text)
    if ratio < 0.7:
        return 0.1

    # Check presence of financial indicators
    has_dollar = bool(re.search(r"\$[\d,]+", text))
    has_fund_words = any(kw in text.lower() for kw in ["fund", "commitment", "manager", "vintage"])
    has_numbers = bool(re.search(r"\d{4}", text))  # 4-digit years

    score = ratio * 0.5
    if has_dollar:
        score += 0.2
    if has_fund_words:
        score += 0.2
    if has_numbers:
        score += 0.1

    return min(score, 1.0)


def _extract_from_text(
    text: str, source_url: str, pension_fund_name: str
) -> list[dict]:
    """
    Fallback: attempt to extract commitment data from free text using regex.
    Handles two common patterns:
      1. Numbered list: "1 Fund Name  Strategy  Geography  $Amount"
      2. Amount on same line as fund name: "Fund Name  ...  $250M"
    """
    records = []

    # Pattern 1: numbered commitment rows like CalSTRS semi-annual reports
    # e.g. "1 CVC Strategic Opportunities III Long-Term Strategies Europe € 100"
    numbered_pattern = re.compile(
        r"^\s*(\d{1,3})\s+"                          # row number
        r"(.+?)\s+"                                   # fund name (greedy up to strategy)
        r"([\€\$£]\s*[\d,]+(?:\.\d+)?(?:\s*[MBK])?)" # amount with currency symbol
        r"\s*$",
        re.MULTILINE,
    )

    # Pattern 2: inline amount anywhere on a short line
    inline_pattern = re.compile(
        r"(up to\s+)?[\$£€]\s*[\d,]+(?:\.\d+)?(?:\s*[MBK])?\b|"
        r"\b[\d,]+(?:\.\d+)?\s*(?:million|billion)\b",
        re.IGNORECASE,
    )

    # Try Pattern 1 first (more precise)
    for m in numbered_pattern.finditer(text):
        raw_line = m.group(0).strip()
        fund_and_strategy = m.group(2).strip()
        amount_raw = m.group(3).strip()

        # Strategy keywords often appear right before the geography/amount
        strategy_keywords = [
            "buyout", "venture", "growth equity", "growth", "credit",
            "real assets", "infrastructure", "long-term strategies",
            "distressed", "secondaries", "co-investment", "mezzanine",
        ]
        asset_class = None
        fund_name = fund_and_strategy
        for kw in strategy_keywords:
            if kw.lower() in fund_and_strategy.lower():
                idx = fund_and_strategy.lower().rfind(kw.lower())
                # Asset class is the keyword; fund name is what precedes it
                candidate = fund_and_strategy[:idx].strip()
                if len(candidate) > 3:
                    fund_name = candidate
                    asset_class = kw.title()
                    break

        if not fund_name or len(fund_name) < 3:
            continue
        if fund_name.lower() in SKIP_FUND_NAMES:
            continue

        records.append({
            "pension_fund_name": pension_fund_name,
            "fund_name": fund_name,
            "manager": None,
            "commitment_amount_raw": amount_raw,
            "vintage_year": _parse_year(raw_line),
            "asset_class": asset_class,
            "as_of_date": None,
            "source_url": source_url,
            "extraction_method": "pdf_text",
            "raw_text_snippet": raw_line[:400],
        })

    if records:
        return records

    # Pattern 2: line-by-line scan for any line with a dollar amount
    lines = [l.strip() for l in text.splitlines() if l.strip()]
    for i, line in enumerate(lines):
        if not inline_pattern.search(line):
            continue
        if len(line) < 5 or len(line) > 300:
            continue

        low = line.lower()
        if any(skip in low for skip in SKIP_FUND_NAMES):
            continue

        amount_match = inline_pattern.search(line)
        amount_raw = amount_match.group(0).strip() if amount_match else None

        fund_name = None
        if amount_match and amount_match.start() > 5:
            fund_name = line[: amount_match.start()].strip().rstrip("–-:, ")
        if not fund_name and i > 0:
            fund_name = lines[i - 1]

        if not fund_name or len(fund_name) < 3:
            continue

        year = _parse_year(line)
        if not year and i > 0:
            year = _parse_year(lines[i - 1])

        records.append({
            "pension_fund_name": pension_fund_name,
            "fund_name": fund_name,
            "manager": None,
            "commitment_amount_raw": amount_raw,
            "vintage_year": year,
            "asset_class": None,
            "as_of_date": None,
            "source_url": source_url,
            "extraction_method": "pdf_text",
            "raw_text_snippet": line[:400],
        })

    return records


def _table_is_collapsed(table: list[list]) -> bool:
    """
    Return True if this table looks like pdfplumber failed to split columns —
    i.e., all meaningful data is crammed into a single cell per row.
    """
    if not table or len(table[0]) < 2:
        return True
    # Count rows where only 1 out of N columns has content
    single_cell_rows = 0
    for row in table[:10]:
        non_empty = sum(1 for c in row if c and str(c).strip())
        if non_empty <= 1:
            single_cell_rows += 1
    return single_cell_rows > len(table[:10]) * 0.7


def _map_headers(headers: list[str]) -> tuple[dict, str]:
    mapping = {}
    method = "pdf_rule"

    for field_name, candidates in HEADER_MAPPINGS.items():
        for col in headers:
            col_clean = col.strip().lower()
            if col_clean in candidates:
                mapping[field_name] = col
                break
        else:
            for col in headers:
                col_clean = col.strip().lower()
                for candidate in candidates:
                    if candidate in col_clean or col_clean in candidate:
                        mapping[field_name] = col
                        method = "pdf_text"
                        break
                if field_name in mapping:
                    break

    return mapping, method


def _get_cell(row: list, headers: list[str], col: Optional[str]) -> Optional[str]:
    if col is None:
        return None
    try:
        idx = headers.index(col)
        val = str(row[idx]).strip() if row[idx] is not None else ""
        if val.lower() in ("none", "nan", "", "-", "n/a"):
            return None
        return val
    except (ValueError, IndexError):
        return None


def _parse_year(val: Optional[str]) -> Optional[int]:
    if not val:
        return None
    match = re.search(r"\b(19|20)\d{2}\b", val)
    if match:
        return int(match.group())
    return None
