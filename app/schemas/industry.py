from __future__ import annotations

from datetime import datetime, timezone
from typing import Literal

from pydantic import BaseModel, Field


class IndustryCompanyRef(BaseModel):
    name: str
    short_name: str
    symbol: str
    nse: str
    tier: str
    aliases: list[str] = Field(default_factory=list)


# How a sector's companies report, which decides its metrics and checks:
#   general  - Ind AS companies (IT, pharma, FMCG, auto, energy, metals, ...)
#   lender   - NBFCs: Ind AS too, but interest cost is the cost of the
#              business, so margins are pre-tax rather than "operating"
#   bank     - RBI-format results: total income, pre-provision profit, NPAs
#   insurer  - IRDAI-format results: premium income, solvency
IndustryProfile = Literal["general", "lender", "bank", "insurer"]


class IndustryDefinition(BaseModel):
    id: str
    name: str
    short_name: str
    universe: str
    description: str
    currency: str
    profile: IndustryProfile = "general"
    benchmark_symbol: str | None = None
    companies: list[IndustryCompanyRef]
    # Generated from NSE's sector classification (app/industry/sectors.py),
    # not hand-picked in sample_data/industries.json.
    auto: bool = False


class IndustrySummary(BaseModel):
    id: str
    name: str
    short_name: str
    universe: str
    description: str
    company_count: int
    profile: IndustryProfile = "general"
    auto: bool = False


CheckStatus = Literal["verified", "mismatch", "unavailable"]


class CrossCheck(BaseModel):
    metric: str
    label: str
    reported: float | None = None
    recomputed: float | None = None
    difference_pct: float | None = None
    tolerance_pct: float
    status: CheckStatus
    detail: str
    informational: bool = False


class QuarterPoint(BaseModel):
    period_end: str
    revenue: float | None = None
    net_income: float | None = None
    operating_profit: float | None = None
    eps_diluted: float | None = None
    filed_at: str | None = None
    basis: str | None = None
    audited: str | None = None
    filing_url: str | None = None
    notes: list[str] = Field(default_factory=list)


class CompanyMetrics(BaseModel):
    name: str
    short_name: str
    symbol: str
    nse: str
    tier: str
    profile: IndustryProfile = "general"  # the metric set it is measured on
    available: bool = True
    error: str | None = None

    shares_outstanding: float | None = None
    revenue_ttm: float | None = None
    net_income_ttm: float | None = None
    eps_ttm: float | None = None
    revenue_growth_yoy: float | None = None
    earnings_growth_yoy: float | None = None
    operating_margin: float | None = None
    profit_margin: float | None = None
    revenue_share: float | None = None

    # Banks
    net_interest_income_ttm: float | None = None
    cost_to_income: float | None = None
    gross_npa_pct: float | None = None
    net_npa_pct: float | None = None
    # Insurers
    solvency_ratio: float | None = None
    expense_ratio: float | None = None

    latest_quarter: str | None = None
    # Exactly which periods the figures above cover (dates are quarter ends):
    # the four quarters summed into every *_ttm figure and the TTM margins,
    # newest first (empty when four consecutive quarters aren't stored), and
    # the quarter the *_growth_yoy figures compare the latest quarter with.
    ttm_quarters: list[str] = Field(default_factory=list)
    yoy_compared_with: str | None = None
    basis: str | None = None  # "Consolidated" or "Standalone", of the latest quarter
    quarters: list[QuarterPoint] = Field(default_factory=list)
    checks: list[CrossCheck] = Field(default_factory=list)
    verification_status: CheckStatus = "unavailable"


class MetricAggregate(BaseModel):
    metric: str
    median: float | None = None
    mean: float | None = None
    weighted_mean: float | None = None
    min: float | None = None
    max: float | None = None
    leader: str | None = None
    laggard: str | None = None
    count: int = 0


class Concentration(BaseModel):
    total_revenue: float | None = None
    hhi: float | None = None
    effective_companies: float | None = None
    top3_share: float | None = None
    largest: str | None = None
    largest_share: float | None = None


class Insight(BaseModel):
    kind: Literal["concentration", "growth", "profitability", "earnings", "quality", "data"]
    title: str
    detail: str


class IndustrySnapshot(BaseModel):
    industry: IndustrySummary
    mode: Literal["live", "demo"]
    currency: str
    fetched_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    fetch_seconds: float | None = None
    stale: bool = False
    refreshing: bool = False
    synced_at: datetime | None = None
    source: str = "Companies' reported quarterly results (consolidated), stored in the VeriFi database"
    companies: list[CompanyMetrics]
    aggregates: dict[str, MetricAggregate] = Field(default_factory=dict)
    concentration: Concentration = Field(default_factory=Concentration)
    insights: list[Insight] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
