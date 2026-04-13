import logging
from datetime import datetime
from pathlib import Path

import pandas as pd

from config import settings

logger = logging.getLogger(__name__)

COLUMNS = [
    "pension_fund_name",
    "manager",
    "fund_name",
    "asset_class",
    "commitment_amount_raw",
    "commitment_amount_usd_millions",
    "vintage_year",
    "as_of_date",
    "source_url",
    "confidence_score",
    "review_flag",
    "review_reason",
    "extraction_method",
    "extracted_at",
]


def write_run_output(records: list[dict], run_id: str, stats: dict) -> Path:
    """
    Write CSV, Excel, and summary for a completed run.
    Returns the output directory path.
    """
    timestamp = datetime.utcnow().strftime("%Y-%m-%d_%H-%M")
    out_dir = settings.OUTPUT_DIR / f"run_{timestamp}"
    out_dir.mkdir(parents=True, exist_ok=True)

    df = _build_dataframe(records)

    # Write CSVs
    all_csv = out_dir / "all_records.csv"
    df.to_csv(all_csv, index=False)
    logger.info("Wrote %d records to %s", len(df), all_csv)

    review_df = df[df["review_flag"] == True].sort_values("confidence_score")
    review_csv = out_dir / "review_required.csv"
    review_df.to_csv(review_csv, index=False)
    logger.info("Wrote %d review-flagged records to %s", len(review_df), review_csv)

    # Write Excel with two tabs
    _write_excel(df, review_df, out_dir / "all_records.xlsx")

    # Write summary
    _write_summary(stats, run_id, timestamp, len(df), len(review_df), out_dir)

    return out_dir


def _build_dataframe(records: list[dict]) -> pd.DataFrame:
    if not records:
        return pd.DataFrame(columns=COLUMNS)
    df = pd.DataFrame(records)
    for col in COLUMNS:
        if col not in df.columns:
            df[col] = None
    return df[COLUMNS]


def _write_excel(df: pd.DataFrame, review_df: pd.DataFrame, path: Path):
    try:
        with pd.ExcelWriter(path, engine="openpyxl") as writer:
            df.to_excel(writer, sheet_name="All Records", index=False)
            review_df.to_excel(writer, sheet_name="Needs Review", index=False)

            # Conditional formatting: red fill for review_flag == True on All Records sheet
            from openpyxl.styles import PatternFill
            from openpyxl.formatting.rule import CellIsRule

            ws = writer.sheets["All Records"]
            red_fill = PatternFill(start_color="FFCCCC", end_color="FFCCCC", fill_type="solid")
            review_col_idx = COLUMNS.index("review_flag") + 1  # 1-based
            col_letter = ws.cell(row=1, column=review_col_idx).column_letter
            last_row = len(df) + 1
            ws.conditional_formatting.add(
                f"{col_letter}2:{col_letter}{last_row}",
                CellIsRule(operator="equal", formula=["TRUE"], fill=red_fill),
            )
        logger.info("Wrote Excel to %s", path)
    except Exception as e:
        logger.warning("Excel write failed (CSV output still available): %s", e)


def _write_summary(
    stats: dict,
    run_id: str,
    timestamp: str,
    total_rows: int,
    flagged_rows: int,
    out_dir: Path,
):
    pct_flagged = (flagged_rows / total_rows * 100) if total_rows else 0
    cost = stats.get("claude_cost_usd")
    cost_str = f"${cost:.4f}" if cost is not None else "n/a"
    lines = [
        f"Run ID:             {run_id}",
        f"Timestamp:          {timestamp} UTC",
        f"Sources checked:    {stats.get('sources_checked', 0)}",
        f"Sources skipped:    {stats.get('sources_skipped', 0)}  (no change detected)",
        f"Sources processed:  {stats.get('sources_processed', 0)}",
        f"Rows extracted:     {total_rows}",
        f"Rows flagged:       {flagged_rows}  ({pct_flagged:.1f}%)",
        f"Claude API calls:   {stats.get('claude_calls', 0)}",
        f"Est. API cost:      {cost_str}",
        f"Output:             {out_dir}",
    ]
    summary_path = out_dir / "run_summary.txt"
    summary_path.write_text("\n".join(lines) + "\n")
    logger.info("Run summary written to %s", summary_path)
