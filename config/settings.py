import os
from pathlib import Path
from dotenv import load_dotenv

load_dotenv()

BASE_DIR = Path(__file__).parent.parent

# API — direct Anthropic or Bedrock
ANTHROPIC_API_KEY: str = os.getenv("ANTHROPIC_API_KEY", "")
CLAUDE_MODEL: str = os.getenv("CLAUDE_MODEL", "claude-sonnet-4-6")

# Bedrock / custom endpoint settings
USE_BEDROCK: bool = os.getenv("USE_BEDROCK", "false").lower() == "true"
AWS_PROFILE: str = os.getenv("AWS_PROFILE", "default")
AWS_REGION: str = os.getenv("AWS_REGION", "us-east-1")
BEDROCK_MODEL_ID: str = os.getenv(
    "BEDROCK_MODEL_ID", "anthropic.claude-sonnet-4-5-20251001-v2:0"
)
# For org-proxied Bedrock: set this to your custom gateway URL
ANTHROPIC_BASE_URL: str = os.getenv("ANTHROPIC_BASE_URL", "")

# Org Bedrock gateway — Bearer token auth against AWS Bedrock runtime directly
# If BEDROCK_API_KEY is blank, auto-load from ~/.claude/settings.json
def _load_bedrock_token() -> str:
    explicit = os.getenv("BEDROCK_API_KEY", "")
    if explicit:
        return explicit
    try:
        import json
        from pathlib import Path
        settings_path = Path.home() / ".claude" / "settings.json"
        data = json.loads(settings_path.read_text())
        return data.get("env", {}).get("AWS_BEARER_TOKEN_BEDROCK", "")
    except Exception:
        return ""

def _load_bedrock_region() -> str:
    explicit = os.getenv("BEDROCK_REGION", "")
    if explicit:
        return explicit
    try:
        import json
        from pathlib import Path
        settings_path = Path.home() / ".claude" / "settings.json"
        data = json.loads(settings_path.read_text())
        return data.get("env", {}).get("AWS_REGION", "us-east-2")
    except Exception:
        return "us-east-2"

BEDROCK_API_KEY: str = _load_bedrock_token()
BEDROCK_REGION: str = _load_bedrock_region()

# Pipeline limits
MAX_PDF_PAGES: int = int(os.getenv("MAX_PDF_PAGES", "150"))
MAX_CONCURRENT_CRAWLS: int = int(os.getenv("MAX_CONCURRENT_CRAWLS", "3"))
REQUEST_DELAY_SECONDS: float = float(os.getenv("REQUEST_DELAY_SECONDS", "2.0"))

# Confidence thresholds
CONFIDENCE_THRESHOLD: float = float(os.getenv("CONFIDENCE_THRESHOLD", "0.75"))
LLM_FALLBACK_THRESHOLD: float = float(os.getenv("LLM_FALLBACK_THRESHOLD", "0.50"))

# Scheduling
SCHEDULE_MODE: str = os.getenv("SCHEDULE_MODE", "daily")
SCHEDULE_HOUR: int = int(os.getenv("SCHEDULE_HOUR", "2"))

# Paths
PDF_CACHE_DIR: Path = BASE_DIR / "data" / "pdf_cache"
OUTPUT_DIR: Path = BASE_DIR / "data" / "output"
RAW_EXTRACTS_DIR: Path = BASE_DIR / "data" / "raw_extracts"
DB_PATH: Path = BASE_DIR / "data" / "pipeline.db"
SOURCES_CSV: Path = BASE_DIR / "config" / "fund_sources.csv"
LOG_LEVEL: str = os.getenv("LOG_LEVEL", "INFO")

# Ensure directories exist
for _dir in (PDF_CACHE_DIR, OUTPUT_DIR, RAW_EXTRACTS_DIR, DB_PATH.parent):
    _dir.mkdir(parents=True, exist_ok=True)

# Known asset class values for validation
KNOWN_ASSET_CLASSES = {
    "pe", "private equity",
    "vc", "venture capital", "venture",
    "private credit", "private debt", "credit",
    "real assets", "real estate", "infrastructure",
    "hedge fund", "hedge funds",
    "natural resources",
    "other", "diversified",
}
