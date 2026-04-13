import logging
import re
from dataclasses import dataclass, field
from typing import Optional

import pandas as pd
from bs4 import BeautifulSoup

logger = logging.getLogger(__name__)

# Keywords that suggest a table column maps to a schema field
HEADER_MAPPINGS = {
    "fund_name": [
        "fund", "fund name", "investment", "investment name",
        "name", "fund/investment", "partnership",
    ],
    "manager": [
        "manager", "gp", "general partner", "firm", "manager/gp",
        "investment manager", "sponsor",
    ],
    "commitment_amount_raw": [
        "commitment", "committed", "amount", "committed amount",
        "total commitment", "capital committed", "total committed",
    ],
    "vintage_year": [
        "vintage", "vintage year", "year", "inception", "fund year",
    ],
    "asset_class": [
        "asset class", "strategy", "type", "category",
        "asset type", "investment type", "sub-asset class",
    ],
    "as_of_date": [
        "as of", "date", "report date", "period", "as of date",
    ],
}

RELEVANCE_KEYWORDS = {
    "fund", "manager", "commitment", "vintage", "private equity",
    "venture", "infrastructure", "private credit", "real assets",
    "gp", "capital committed", "alternative",
}

SKIP_FUND_NAMES = {
    "total", "subtotal", "sub-total", "grand total", "total investments",
    "total private equity", "total portfolio", "total committed",
}


@dataclass
class ExtractionResult:
    records: list[dict] = field(default_factory=list)
    table_count_found: int = 0
    table_count_relevant: int = 0
    extraction_method: str = "html_exact"
    error: Optional[str] = None


def extract(html: str, source_url: str, pension_fund_name: str) -> ExtractionResult:
    """Extract fund commitment records from HTML tables."""
    soup = BeautifulSoup(html, "lxml")
    tables = soup.find_all("table")
    result = ExtractionResult(table_count_found=len(tables))

    if not tables:
        result.error = "no_tables_found"
        return result

    all_records = []
    for table in tables:
        df = _table_to_dataframe(table)
        if df is None or df.empty:
            continue

        relevance = _score_table_relevance(df)
        if relevance < 0.2:
            continue

        result.table_count_relevant += 1
        mapping, method = _map_headers(df.columns.tolist())
        if not mapping:
            continue

        records = _extract_records(df, mapping, source_url, pension_fund_name, method)
        all_records.extend(records)

    result.records = all_records
    return result


def _table_to_dataframe(table) -> Optional[pd.DataFrame]:
    try:
        dfs = pd.read_html(str(table))
        if dfs:
            df = dfs[0]
            df.columns = [str(c).strip().lower() for c in df.columns]
            return df
    except Exception:
        pass
    return None


def _score_table_relevance(df: pd.DataFrame) -> float:
    """Return 0-1 relevance score based on column headers and cell content."""
    text = " ".join(str(c) for c in df.columns).lower()
    text += " " + " ".join(
        str(v).lower() for v in df.iloc[:, 0].dropna().head(10)
    )
    hits = sum(1 for kw in RELEVANCE_KEYWORDS if kw in text)
    return min(hits / 3.0, 1.0)


def _map_headers(headers: list[str]) -> tuple[dict, str]:
    """
    Map DataFrame column names to schema fields.
    Returns (mapping dict, method string).
    method is 'html_exact' for exact matches, 'html_fuzzy' for partial.
    """
    mapping = {}
    method = "html_exact"

    for field_name, candidates in HEADER_MAPPINGS.items():
        for col in headers:
            col_clean = col.strip().lower()
            if col_clean in candidates:
                mapping[field_name] = col
                break
        else:
            # Fuzzy: check if any candidate is a substring of the column
            for col in headers:
                col_clean = col.strip().lower()
                for candidate in candidates:
                    if candidate in col_clean or col_clean in candidate:
                        mapping[field_name] = col
                        method = "html_fuzzy"
                        break
                if field_name in mapping:
                    break

    return mapping, method


def _extract_records(
    df: pd.DataFrame,
    mapping: dict,
    source_url: str,
    pension_fund_name: str,
    method: str,
) -> list[dict]:
    records = []
    for _, row in df.iterrows():
        fund_name = _get_cell(row, mapping.get("fund_name"))
        if not fund_name:
            continue
        if fund_name.lower().strip() in SKIP_FUND_NAMES:
            continue

        record = {
            "pension_fund_name": pension_fund_name,
            "fund_name": fund_name,
            "manager": _get_cell(row, mapping.get("manager")),
            "commitment_amount_raw": _get_cell(row, mapping.get("commitment_amount_raw")),
            "vintage_year": _parse_year(_get_cell(row, mapping.get("vintage_year"))),
            "asset_class": _get_cell(row, mapping.get("asset_class")),
            "as_of_date": _get_cell(row, mapping.get("as_of_date")),
            "source_url": source_url,
            "extraction_method": method,
            "raw_text_snippet": str(row.to_dict())[:500],
        }
        records.append(record)
    return records


def _get_cell(row, col: Optional[str]) -> Optional[str]:
    if col is None:
        return None
    try:
        val = str(row[col]).strip()
        if val.lower() in ("nan", "none", "", "-", "n/a", "n/a"):
            return None
        return val
    except (KeyError, TypeError):
        return None


def _parse_year(val: Optional[str]) -> Optional[int]:
    if not val:
        return None
    match = re.search(r"\b(19|20)\d{2}\b", val)
    if match:
        return int(match.group())
    return None
