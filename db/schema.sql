CREATE TABLE IF NOT EXISTS source_state (
    url TEXT PRIMARY KEY,
    content_hash TEXT NOT NULL,
    last_checked TIMESTAMP NOT NULL,
    last_changed TIMESTAMP,
    check_count INTEGER DEFAULT 0
);

CREATE TABLE IF NOT EXISTS extraction_runs (
    run_id TEXT PRIMARY KEY,
    started_at TIMESTAMP NOT NULL,
    completed_at TIMESTAMP,
    sources_checked INTEGER DEFAULT 0,
    sources_skipped INTEGER DEFAULT 0,
    sources_processed INTEGER DEFAULT 0,
    rows_extracted INTEGER DEFAULT 0,
    rows_flagged INTEGER DEFAULT 0,
    claude_calls INTEGER DEFAULT 0,
    status TEXT DEFAULT 'running'
);

CREATE TABLE IF NOT EXISTS extracted_records (
    record_id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL,
    pension_fund_name TEXT,
    manager TEXT,
    fund_name TEXT,
    asset_class TEXT,
    commitment_amount_raw TEXT,
    commitment_amount_usd_millions REAL,
    vintage_year INTEGER,
    as_of_date TEXT,
    source_url TEXT,
    confidence_score REAL,
    review_flag INTEGER DEFAULT 0,
    review_reason TEXT,
    extraction_method TEXT,
    extracted_at TIMESTAMP NOT NULL,
    FOREIGN KEY (run_id) REFERENCES extraction_runs(run_id)
);

CREATE INDEX IF NOT EXISTS idx_records_run ON extracted_records(run_id);
CREATE INDEX IF NOT EXISTS idx_records_review ON extracted_records(review_flag);
CREATE INDEX IF NOT EXISTS idx_source_state_url ON source_state(url);

-- Historical baseline records imported from external sources (e.g. WSJ CSV)
CREATE TABLE IF NOT EXISTS baseline_records (
    record_id TEXT PRIMARY KEY,
    pension_fund_name TEXT,
    manager TEXT,
    fund_name TEXT,
    commitment_amount_raw TEXT,
    fund_target_raw TEXT,
    commitment_date TEXT,
    source_url TEXT,
    source_file TEXT,   -- which file this was imported from
    imported_at TIMESTAMP NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_baseline_lp ON baseline_records(pension_fund_name);
CREATE INDEX IF NOT EXISTS idx_baseline_fund ON baseline_records(fund_name);
CREATE INDEX IF NOT EXISTS idx_baseline_manager ON baseline_records(manager);

-- Per-call Claude API usage log for cost tracking
CREATE TABLE IF NOT EXISTS claude_api_calls (
    call_id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL,
    source_url TEXT,
    model TEXT,
    input_tokens INTEGER DEFAULT 0,
    output_tokens INTEGER DEFAULT 0,
    cache_read_tokens INTEGER DEFAULT 0,
    cache_write_tokens INTEGER DEFAULT 0,
    called_at TIMESTAMP NOT NULL,
    FOREIGN KEY (run_id) REFERENCES extraction_runs(run_id)
);

CREATE INDEX IF NOT EXISTS idx_claude_run ON claude_api_calls(run_id);
