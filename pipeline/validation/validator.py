import re
import logging
from datetime import datetime
from typing import Optional

from config import settings
from pipeline.validation.models import RawRecord, ValidatedRecord

logger = logging.getLogger(__name__)

# Base confidence scores by extraction method
BASE_SCORES = {
    "html_exact": 0.90,
    "html_fuzzy": 0.75,
    "pdf_rule": 0.85,
    "pdf_text": 0.65,
    "ocr": 0.55,
    "llm": 0.70,
    "llm_verified": 0.85,
}

KNOWN_ASSET_CLASSES = settings.KNOWN_ASSET_CLASSES

CURRENT_YEAR = datetime.utcnow().year


def validate(raw: dict) -> ValidatedRecord:
    """
    Apply confidence scoring and validation rules to a raw extracted record.
    Returns a ValidatedRecord with confidence_score, review_flag, review_reason.
    """
    reasons = []
    method = raw.get("extraction_method", "html_fuzzy")
    score = BASE_SCORES.get(method, 0.65)

    fund_name = raw.get("fund_name") or ""
    manager = raw.get("manager") or ""
    commitment_raw = raw.get("commitment_amount_raw") or ""
    vintage_year = raw.get("vintage_year")
    as_of_date = raw.get("as_of_date") or ""
    asset_class = raw.get("asset_class") or ""

    # --- Fund name checks ---
    if not fund_name.strip():
        score *= 0.60
        reasons.append("fund_name_missing")
    elif len(fund_name.strip()) < 3:
        score *= 0.50
        reasons.append("fund_name_too_short")
    elif re.search(r"\b(total|subtotal|sub-total|grand total)\b", fund_name, re.I):
        score *= 0.40
        reasons.append("fund_name_looks_like_total")

    # --- Manager checks ---
    if not manager.strip():
        score *= 0.70
        reasons.append("manager_missing")

    # --- Commitment amount checks ---
    amount_usd = _parse_amount(commitment_raw)
    if commitment_raw and amount_usd is None:
        score *= 0.50
        reasons.append("commitment_amount_unparseable")
    elif amount_usd is not None:
        if amount_usd < 1.0:
            score *= 0.80
            reasons.append("commitment_amount_below_1m")
        elif amount_usd > 5000.0:
            score *= 0.80
            reasons.append("commitment_amount_above_5b")

    # --- Vintage year checks ---
    if vintage_year is None:
        score *= 0.85
        reasons.append("vintage_year_missing")
    elif vintage_year < 1990 or vintage_year > CURRENT_YEAR + 2:
        score *= 0.75
        reasons.append("vintage_year_out_of_range")

    # --- As-of date checks ---
    if not as_of_date.strip():
        score *= 0.90
        reasons.append("as_of_date_missing")

    # --- Asset class checks ---
    if not asset_class.strip():
        score *= 0.85
        reasons.append("asset_class_missing")
    elif asset_class.lower().strip() not in KNOWN_ASSET_CLASSES:
        score *= 0.85
        reasons.append("asset_class_unrecognized")

    score = round(max(0.0, min(1.0, score)), 4)
    review_flag = score < settings.CONFIDENCE_THRESHOLD

    return ValidatedRecord(
        pension_fund_name=raw.get("pension_fund_name", ""),
        manager=manager or None,
        fund_name=fund_name or None,
        asset_class=asset_class or None,
        commitment_amount_raw=commitment_raw or None,
        commitment_amount_usd_millions=amount_usd,
        vintage_year=vintage_year,
        as_of_date=as_of_date or None,
        source_url=raw.get("source_url", ""),
        confidence_score=score,
        review_flag=review_flag,
        review_reason=", ".join(reasons),
        extraction_method=method,
    )


def _parse_amount(raw: Optional[str]) -> Optional[float]:
    """
    Parse a commitment amount string to USD millions.
    Returns None if unparseable.

    Examples:
        "$250,000,000"  → 250.0
        "250M"          → 250.0
        "$1.5B"         → 1500.0
        "500,000"       → 0.5  (treated as raw dollars → millions)
        "250"           → 0.00025  (raw, no suffix — treated as thousands? flag)
    """
    if not raw:
        return None

    raw_clean = raw.strip().replace(",", "").replace("$", "").replace(" ", "").upper()

    # Match number with optional B/M/K suffix
    match = re.match(r"^([0-9]+(?:\.[0-9]+)?)([BMK]?)$", raw_clean)
    if not match:
        return None

    value = float(match.group(1))
    suffix = match.group(2)

    if suffix == "B":
        return value * 1000.0   # billions → millions
    elif suffix == "M":
        return value             # already millions
    elif suffix == "K":
        return value / 1000.0   # thousands → millions
    else:
        # No suffix: assume raw dollars if > 100,000; else treat as millions
        if value >= 100_000:
            return value / 1_000_000.0
        elif value >= 1:
            return value  # assume millions
        return None
