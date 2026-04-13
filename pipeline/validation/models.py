from datetime import datetime
from typing import Optional
from pydantic import BaseModel, field_validator


class FundSource(BaseModel):
    pension_fund_name: str
    url: str
    source_type: str = "auto"  # auto | html | pdf | mixed
    notes: str = ""


class RawRecord(BaseModel):
    pension_fund_name: str
    manager: Optional[str] = None
    fund_name: Optional[str] = None
    asset_class: Optional[str] = None
    commitment_amount_raw: Optional[str] = None
    vintage_year: Optional[int] = None
    as_of_date: Optional[str] = None
    source_url: str
    extraction_method: str  # html_exact | html_fuzzy | pdf_rule | pdf_text | ocr | llm
    raw_text_snippet: str = ""  # up to 500 chars of source context


class ValidatedRecord(BaseModel):
    pension_fund_name: str
    manager: Optional[str] = None
    fund_name: Optional[str] = None
    asset_class: Optional[str] = None
    commitment_amount_raw: Optional[str] = None
    commitment_amount_usd_millions: Optional[float] = None
    vintage_year: Optional[int] = None
    as_of_date: Optional[str] = None
    source_url: str
    confidence_score: float
    review_flag: bool
    review_reason: str
    extraction_method: str
    extracted_at: datetime = datetime.utcnow()

    def to_dict(self) -> dict:
        return {
            "pension_fund_name": self.pension_fund_name,
            "manager": self.manager,
            "fund_name": self.fund_name,
            "asset_class": self.asset_class,
            "commitment_amount_raw": self.commitment_amount_raw,
            "commitment_amount_usd_millions": self.commitment_amount_usd_millions,
            "vintage_year": self.vintage_year,
            "as_of_date": self.as_of_date,
            "source_url": self.source_url,
            "confidence_score": round(self.confidence_score, 4),
            "review_flag": self.review_flag,
            "review_reason": self.review_reason,
            "extraction_method": self.extraction_method,
            "extracted_at": self.extracted_at.isoformat(),
        }
