"""
Claude API extractor for pension fund commitment data.

Called only when rule-based extraction confidence < LLM_FALLBACK_THRESHOLD,
or when no records were found at all. Uses prompt caching on the system prompt
to minimise cost across repeated calls in a run.
"""

import json
import logging
import re
from dataclasses import dataclass, field
from typing import Optional

from config import settings

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# System prompt — long and stable, eligible for Anthropic prompt caching.
# Keep this unchanged between calls so the cache hit rate stays high.
# ---------------------------------------------------------------------------
SYSTEM_PROMPT = """\
You are a financial data extraction specialist. Your job is to extract \
individual private equity, venture capital, and private capital fund \
commitment records from pension fund disclosures (board meeting minutes, \
annual reports, semi-annual reports, CAFRs).

Return ONLY a JSON array. Each element must have exactly these keys:
  - "manager"               (string or null) — the GP / fund manager firm name
  - "fund_name"             (string or null) — the name of the fund being committed to
  - "asset_class"           (string or null) — one of: "Private Equity", "Venture Capital",
                             "Private Credit", "Real Assets", "Infrastructure",
                             "Hedge Fund", "Real Estate", "Natural Resources", "Other"
  - "commitment_amount"     (string or null) — preserve the EXACT original text,
                             e.g. "$250,000,000" or "up to $300M" or "€150M"
  - "vintage_year"          (integer or null) — the fund vintage year, if stated
  - "as_of_date"            (string or null) — the reporting / as-of date, ISO format preferred

Rules (follow these strictly):
1. Extract ONLY individual fund commitments — never totals, subtotals, or aggregate rows.
2. If a field is genuinely absent from the text, use null. Do NOT infer or guess.
3. Do NOT hallucinate fund names, manager names, or amounts.
4. Preserve commitment amounts exactly as written — do not convert currencies or units.
5. If the text contains NO fund commitment data, return an empty array: []
6. Do not include explanations, commentary, or markdown — output raw JSON only.
7. If you see "co-investment" in the fund name, include it as a separate record.
8. Fund names containing "Total", "Subtotal", or "Grand Total" must be excluded.
"""

# Chunk size limits (characters)
MAX_CHUNK_CHARS = 60_000
OVERLAP_CHARS = 2_000   # overlap between chunks to avoid boundary misses


@dataclass
class LLMExtractionResult:
    records: list[dict] = field(default_factory=list)
    chunks_sent: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    error: Optional[str] = None

    @property
    def success(self) -> bool:
        return self.error is None


def _make_client():
    """
    Return a client tuple (client, model_id, error). Four modes:

    1. Org Bedrock gateway (BEDROCK_API_KEY set):
       Bearer token directly to AWS Bedrock runtime. No boto3 needed.

    2. Custom endpoint (ANTHROPIC_BASE_URL set):
       Proxied Anthropic-compatible endpoint with ANTHROPIC_API_KEY.

    3. Standard Bedrock (USE_BEDROCK=true):
       AnthropicBedrock with boto3 AWS credentials.

    4. Direct Anthropic API (default):
       Standard ANTHROPIC_API_KEY.
    """
    try:
        import anthropic
    except ImportError:
        return None, None, "anthropic package not installed"

    # Mode 1: org Bedrock gateway via Bearer token
    if settings.BEDROCK_API_KEY:
        model_id = settings.BEDROCK_MODEL_ID
        client = _BedrockBearerClient(
            api_key=settings.BEDROCK_API_KEY,
            region=settings.BEDROCK_REGION,
            model_id=model_id,
        )
        return client, model_id, None

    # Mode 2: custom/proxied Anthropic-compatible endpoint
    if settings.ANTHROPIC_BASE_URL:
        if not settings.ANTHROPIC_API_KEY:
            return None, None, "ANTHROPIC_API_KEY required for custom endpoint"
        client = anthropic.Anthropic(
            api_key=settings.ANTHROPIC_API_KEY,
            base_url=settings.ANTHROPIC_BASE_URL,
        )
        return client, settings.CLAUDE_MODEL, None

    # Mode 3: standard AWS Bedrock via boto3
    if settings.USE_BEDROCK:
        try:
            import boto3
            session = boto3.Session(
                profile_name=settings.AWS_PROFILE,
                region_name=settings.AWS_REGION,
            )
            client = anthropic.AnthropicBedrock(
                aws_session=session,
                aws_region=settings.AWS_REGION,
            )
            return client, settings.BEDROCK_MODEL_ID, None
        except Exception as e:
            return None, None, f"Bedrock client error: {e}"

    # Mode 4: direct Anthropic API
    if not settings.ANTHROPIC_API_KEY:
        return None, None, "ANTHROPIC_API_KEY not set"
    return anthropic.Anthropic(api_key=settings.ANTHROPIC_API_KEY), settings.CLAUDE_MODEL, None


class _BedrockBearerClient:
    """
    Calls the AWS Bedrock Converse API using a Bearer token.
    Uses the same /converse endpoint as the AWS SDK ConverseCommand.
    """

    def __init__(self, api_key: str, region: str, model_id: str):
        self.api_key = api_key
        self.region = region
        self.model_id = model_id
        self.messages = self  # so call syntax matches anthropic SDK

    def create(self, model: str, max_tokens: int, system: list, messages: list, **kwargs):
        import json
        import urllib.request

        # Extract system prompt text (strip cache_control — not supported in Converse)
        system_text = " ".join(
            block["text"] for block in system if isinstance(block, dict)
        )

        # Convert anthropic SDK message format to Converse API format
        # anthropic: [{"role": "user", "content": "text"}]
        # converse:  [{"role": "user", "content": [{"text": "text"}]}]
        converse_messages = []
        for msg in messages:
            content = msg["content"]
            if isinstance(content, str):
                content = [{"text": content}]
            elif isinstance(content, list):
                content = [
                    {"text": block} if isinstance(block, str)
                    else {"text": block.get("text", "")}
                    for block in content
                ]
            converse_messages.append({"role": msg["role"], "content": content})

        url = (
            f"https://bedrock-runtime.{self.region}.amazonaws.com"
            f"/model/{model}/converse"
        )

        body = json.dumps({
            "modelId": model,
            "system": [{"text": system_text}],
            "messages": converse_messages,
            "inferenceConfig": {"maxTokens": max_tokens},
        }).encode()

        req = urllib.request.Request(
            url,
            data=body,
            headers={
                "Authorization": f"Bearer {self.api_key}",
                "Content-Type": "application/json",
            },
            method="POST",
        )

        with urllib.request.urlopen(req, timeout=120) as resp:
            result = json.loads(resp.read())

        return _BedrockResponse(result)


class _BedrockResponse:
    """Wraps the Bedrock Converse API response to match the anthropic SDK shape."""

    def __init__(self, data: dict):
        self._data = data
        text = ""
        try:
            content = data["output"]["message"]["content"]
            for block in content:
                if "text" in block:
                    text = block["text"]
                    break
        except (KeyError, IndexError):
            pass
        self.content = [type("Block", (), {"text": text})()]
        usage_data = data.get("usage", {})
        self.usage = type("Usage", (), {
            "input_tokens": usage_data.get("inputTokens", 0),
            "output_tokens": usage_data.get("outputTokens", 0),
            "cache_read_input_tokens": 0,
            "cache_creation_input_tokens": 0,
        })()


def extract(
    text: str,
    pension_fund_name: str,
    source_url: str,
    model: Optional[str] = None,
) -> LLMExtractionResult:
    """
    Send text to Claude and return structured fund commitment records.

    Args:
        text: Raw extracted text from PDF or HTML.
        pension_fund_name: Name of the pension fund (prepended to prompt).
        source_url: URL of the source document (for logging).
        model: Claude model ID override (defaults to settings.CLAUDE_MODEL).
    """
    client, default_model, err = _make_client()
    if err:
        return LLMExtractionResult(error=err)

    model = model or default_model
    result = LLMExtractionResult()

    chunks = _chunk_text(text)
    all_records: list[dict] = []

    for i, chunk in enumerate(chunks):
        logger.debug(
            "  Claude call %d/%d for %s (%d chars)",
            i + 1, len(chunks), source_url, len(chunk),
        )
        records, usage = _call_claude(client, model, pension_fund_name, chunk, source_url)

        result.chunks_sent += 1
        result.input_tokens += usage.get("input_tokens", 0)
        result.output_tokens += usage.get("output_tokens", 0)
        result.cache_read_tokens += usage.get("cache_read_input_tokens", 0)
        result.cache_write_tokens += usage.get("cache_creation_input_tokens", 0)

        all_records.extend(records)

    # De-duplicate by (fund_name, commitment_amount) across chunks
    seen = set()
    deduped = []
    for r in all_records:
        key = (
            (r.get("fund_name") or "").lower().strip(),
            (r.get("commitment_amount") or "").lower().strip(),
        )
        if key not in seen:
            seen.add(key)
            deduped.append(r)

    # Normalise keys to match our internal schema
    result.records = [_normalise_record(r, pension_fund_name, source_url) for r in deduped]
    return result


def _call_claude(
    client,
    model: str,
    pension_fund_name: str,
    text_chunk: str,
    source_url: str,
) -> tuple[list[dict], dict]:
    """
    Make a single Claude API call. Returns (records, usage_dict).
    System prompt is marked for caching.
    """
    try:
        response = client.messages.create(
            model=model,
            max_tokens=4096,
            system=[
                {
                    "type": "text",
                    "text": SYSTEM_PROMPT,
                    "cache_control": {"type": "ephemeral"},
                }
            ],
            messages=[
                {
                    "role": "user",
                    "content": (
                        f"Pension fund: {pension_fund_name}\n"
                        f"Source: {source_url}\n\n"
                        "---\n\n"
                        f"{text_chunk}"
                    ),
                }
            ],
        )

        raw_text = response.content[0].text.strip()
        usage = {
            "input_tokens": response.usage.input_tokens,
            "output_tokens": response.usage.output_tokens,
            "cache_read_input_tokens": getattr(response.usage, "cache_read_input_tokens", 0),
            "cache_creation_input_tokens": getattr(response.usage, "cache_creation_input_tokens", 0),
        }

        # Strip markdown fences if present
        raw_text = re.sub(r"^```(?:json)?\s*", "", raw_text)
        raw_text = re.sub(r"\s*```$", "", raw_text)

        # Strip prose preamble — find the first '[' and truncate before it
        bracket_idx = raw_text.find("[")
        if bracket_idx > 0:
            raw_text = raw_text[bracket_idx:]

        records = json.loads(raw_text)
        if not isinstance(records, list):
            logger.warning("Claude returned non-list JSON: %s", type(records))
            return [], usage

        return records, usage

    except json.JSONDecodeError as e:
        logger.warning("Claude JSON parse error: %s", e)
        return [], {}
    except Exception as e:
        logger.warning("Claude API error: %s", e)
        return [], {}


def _chunk_text(text: str) -> list[str]:
    """
    Split text into overlapping chunks that fit within Claude's context.
    Splits at paragraph/page boundaries where possible.
    """
    if len(text) <= MAX_CHUNK_CHARS:
        return [text]

    chunks = []
    # Try to split at page markers or double newlines
    separators = ["\n\n\n", "\n\n", "\n"]
    paragraphs = text.split("\n\n")

    current = []
    current_len = 0

    for para in paragraphs:
        if current_len + len(para) > MAX_CHUNK_CHARS and current:
            chunk_text = "\n\n".join(current)
            chunks.append(chunk_text)
            # Keep last ~OVERLAP_CHARS worth of content for continuity
            overlap_paras = []
            overlap_len = 0
            for p in reversed(current):
                if overlap_len + len(p) < OVERLAP_CHARS:
                    overlap_paras.insert(0, p)
                    overlap_len += len(p)
                else:
                    break
            current = overlap_paras
            current_len = overlap_len

        current.append(para)
        current_len += len(para)

    if current:
        chunks.append("\n\n".join(current))

    return chunks


def _normalise_record(raw: dict, pension_fund_name: str, source_url: str) -> dict:
    """Map Claude's output keys to our internal schema field names."""
    return {
        "pension_fund_name": pension_fund_name,
        "fund_name": raw.get("fund_name") or None,
        "manager": raw.get("manager") or None,
        "asset_class": raw.get("asset_class") or None,
        "commitment_amount_raw": raw.get("commitment_amount") or None,
        "vintage_year": raw.get("vintage_year") or None,
        "as_of_date": raw.get("as_of_date") or None,
        "source_url": source_url,
        "extraction_method": "llm",
        "raw_text_snippet": "",
    }
