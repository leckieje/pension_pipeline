import sqlite3
import uuid
from datetime import datetime
from pathlib import Path
from typing import Optional

from config import settings


class Database:
    def __init__(self, db_path: Path = settings.DB_PATH):
        self.db_path = db_path
        self._init_db()

    def _get_conn(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        return conn

    def _init_db(self):
        schema = Path(__file__).parent / "schema.sql"
        with self._get_conn() as conn:
            conn.executescript(schema.read_text())

    # --- Source state ---

    def get_source_state(self, url: str) -> Optional[sqlite3.Row]:
        with self._get_conn() as conn:
            return conn.execute(
                "SELECT * FROM source_state WHERE url = ?", (url,)
            ).fetchone()

    def upsert_source_state(self, url: str, content_hash: str, changed: bool):
        now = datetime.utcnow().isoformat()
        with self._get_conn() as conn:
            existing = conn.execute(
                "SELECT check_count FROM source_state WHERE url = ?", (url,)
            ).fetchone()
            if existing is None:
                conn.execute(
                    """INSERT INTO source_state
                       (url, content_hash, last_checked, last_changed, check_count)
                       VALUES (?, ?, ?, ?, 1)""",
                    (url, content_hash, now, now),
                )
            else:
                conn.execute(
                    """UPDATE source_state
                       SET content_hash = ?,
                           last_checked = ?,
                           last_changed = CASE WHEN ? THEN ? ELSE last_changed END,
                           check_count = check_count + 1
                       WHERE url = ?""",
                    (content_hash, now, changed, now, url),
                )

    # --- Runs ---

    def start_run(self) -> str:
        run_id = str(uuid.uuid4())
        now = datetime.utcnow().isoformat()
        with self._get_conn() as conn:
            conn.execute(
                "INSERT INTO extraction_runs (run_id, started_at) VALUES (?, ?)",
                (run_id, now),
            )
        return run_id

    def finish_run(self, run_id: str, stats: dict, status: str = "success"):
        now = datetime.utcnow().isoformat()
        with self._get_conn() as conn:
            conn.execute(
                """UPDATE extraction_runs
                   SET completed_at = ?,
                       sources_checked = ?,
                       sources_skipped = ?,
                       sources_processed = ?,
                       rows_extracted = ?,
                       rows_flagged = ?,
                       claude_calls = ?,
                       status = ?
                   WHERE run_id = ?""",
                (
                    now,
                    stats.get("sources_checked", 0),
                    stats.get("sources_skipped", 0),
                    stats.get("sources_processed", 0),
                    stats.get("rows_extracted", 0),
                    stats.get("rows_flagged", 0),
                    stats.get("claude_calls", 0),
                    status,
                    run_id,
                ),
            )

    def get_last_run(self) -> Optional[sqlite3.Row]:
        with self._get_conn() as conn:
            return conn.execute(
                "SELECT * FROM extraction_runs ORDER BY started_at DESC LIMIT 1"
            ).fetchone()

    # --- Records ---

    def insert_record(self, run_id: str, record: dict):
        record_id = str(uuid.uuid4())
        now = datetime.utcnow().isoformat()
        with self._get_conn() as conn:
            conn.execute(
                """INSERT INTO extracted_records (
                    record_id, run_id, pension_fund_name, manager, fund_name,
                    asset_class, commitment_amount_raw, commitment_amount_usd_millions,
                    vintage_year, as_of_date, source_url, confidence_score,
                    review_flag, review_reason, extraction_method, extracted_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    record_id,
                    run_id,
                    record.get("pension_fund_name"),
                    record.get("manager"),
                    record.get("fund_name"),
                    record.get("asset_class"),
                    record.get("commitment_amount_raw"),
                    record.get("commitment_amount_usd_millions"),
                    record.get("vintage_year"),
                    record.get("as_of_date"),
                    record.get("source_url"),
                    record.get("confidence_score"),
                    1 if record.get("review_flag") else 0,
                    record.get("review_reason"),
                    record.get("extraction_method"),
                    now,
                ),
            )
        return record_id

    def get_records_for_run(self, run_id: str) -> list:
        with self._get_conn() as conn:
            return conn.execute(
                "SELECT * FROM extracted_records WHERE run_id = ? ORDER BY confidence_score ASC",
                (run_id,),
            ).fetchall()

    # --- Claude API cost logging ---

    def log_claude_call(
        self,
        run_id: str,
        source_url: str,
        model: str,
        input_tokens: int,
        output_tokens: int,
        cache_read_tokens: int = 0,
        cache_write_tokens: int = 0,
    ):
        now = datetime.utcnow().isoformat()
        with self._get_conn() as conn:
            conn.execute(
                """INSERT INTO claude_api_calls (
                    call_id, run_id, source_url, model,
                    input_tokens, output_tokens,
                    cache_read_tokens, cache_write_tokens, called_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    str(uuid.uuid4()),
                    run_id,
                    source_url,
                    model,
                    input_tokens,
                    output_tokens,
                    cache_read_tokens,
                    cache_write_tokens,
                    now,
                ),
            )

    def get_claude_cost_summary(self, run_id: str) -> dict:
        """Return token totals and estimated cost for a run."""
        with self._get_conn() as conn:
            row = conn.execute(
                """SELECT
                    COUNT(*) as calls,
                    SUM(input_tokens) as total_input,
                    SUM(output_tokens) as total_output,
                    SUM(cache_read_tokens) as total_cache_read,
                    SUM(cache_write_tokens) as total_cache_write
                FROM claude_api_calls WHERE run_id = ?""",
                (run_id,),
            ).fetchone()

        if not row or not row["calls"]:
            return {"calls": 0, "estimated_cost_usd": 0.0}

        # Sonnet 4.6 pricing (per million tokens, as of 2026):
        # Input: $3.00, Output: $15.00, Cache read: $0.30, Cache write: $3.75
        input_cost = (row["total_input"] or 0) / 1_000_000 * 3.00
        output_cost = (row["total_output"] or 0) / 1_000_000 * 15.00
        cache_read_cost = (row["total_cache_read"] or 0) / 1_000_000 * 0.30
        cache_write_cost = (row["total_cache_write"] or 0) / 1_000_000 * 3.75

        return {
            "calls": row["calls"],
            "total_input_tokens": row["total_input"] or 0,
            "total_output_tokens": row["total_output"] or 0,
            "total_cache_read_tokens": row["total_cache_read"] or 0,
            "total_cache_write_tokens": row["total_cache_write"] or 0,
            "estimated_cost_usd": round(
                input_cost + output_cost + cache_read_cost + cache_write_cost, 4
            ),
        }
