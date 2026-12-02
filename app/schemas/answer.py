from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

from app.schemas.industry import CompanyMetrics


class ComparisonRow(BaseModel):
    metric: str
    label: str
    kind: Literal["inr", "pct", "pct_signed", "rupees"]
    values: dict[str, float | None]
    leader: str | None = None
    note: str | None = None


class PeriodFigures(BaseModel):
    found: bool
    label: str
    period_end: str
    revenue: float | None = None
    net_income: float | None = None
    operating_profit: float | None = None
    eps_diluted: float | None = None
    filing_url: str | None = None
    filed_at: str | None = None
    message: str | None = None


class DatabaseAnswer(BaseModel):
    answered: bool = True
    answered_from: Literal["database"] = "database"
    query: str
    intent: Literal["company", "comparison"]
    industry_id: str | None = None
    companies: list[CompanyMetrics]
    focus_metrics: list[str]
    period_label: str | None = None
    period_figures: dict[str, PeriodFigures] = Field(default_factory=dict)
    comparison: list[ComparisonRow] = Field(default_factory=list)
    summary: list[str] = Field(default_factory=list)
    coverage: str = ""
    wants_qualitative: bool = False
    qualitative_terms: list[str] = Field(default_factory=list)
    elapsed_ms: int = 0
    synced_at: str | None = None
    warnings: list[str] = Field(default_factory=list)


class CompanyOption(BaseModel):
    symbol: str
    name: str


class NotAnswered(BaseModel):
    answered: bool = False
    reason: str
    # ambiguous: a name several listed companies share (pick from `options`);
    # no_company: no NSE-listed company recognised; no_data: nothing filed.
    kind: Literal["ambiguous", "no_company", "no_data"] = "no_company"
    phrase: str | None = None
    options: list[CompanyOption] = Field(default_factory=list)
