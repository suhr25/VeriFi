"""Verified-fact lookup over VeriFi's filing store (app/datastore).

Reads FinancialFactORM rows - the values parsed from each company's NSE XBRL
filing at ingestion - with the document they came from, so every number a
claim check uses carries its filing, filing date, audit status and revision.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.datastore import store
from app.industry.universe import find_universe_company, list_industries, get_industry
from app.schemas.industry import IndustryCompanyRef
from app.storage.models import DocumentORM, FinancialFactORM

METRICS: dict[str, dict] = {
    "revenue": {"label": "Revenue from operations", "short": "revenue", "store": "revenue", "unit": "INR", "annual": True},
    "net_profit": {"label": "Net profit attributable to owners of the parent", "short": "net profit", "store": "net_income",
                   "unit": "INR", "annual": True},
    "profit_before_tax": {"label": "Profit before tax", "short": "profit before tax", "store": "profit_before_tax",
                          "unit": "INR", "annual": False},
    "eps_diluted": {"label": "Diluted earnings per share", "short": "diluted EPS", "store": "eps_diluted",
                    "unit": "INR_per_share", "annual": False},
    "eps_basic": {"label": "Basic earnings per share", "short": "basic EPS", "store": "eps_basic",
                  "unit": "INR_per_share", "annual": False},
}


@dataclass
class Fact:
    symbol: str
    metric: str
    period_type: str
    period_start: date | None
    period_end: date
    value: Decimal
    unit: str
    consolidated: bool
    document_id: str
    source_url: str | None
    filed_at: datetime | None
    audited: str | None
    revision: str | None
    status: str
    note: str | None
    origin: str

    def ref(self) -> dict:
        d = asdict(self)
        d["value"] = str(self.value)
        for k in ("period_start", "period_end", "filed_at"):
            d[k] = d[k].isoformat() if d[k] else None
        return d


def universe() -> list[IndustryCompanyRef]:
    out: list[IndustryCompanyRef] = []
    for summary in list_industries():
        industry = get_industry(summary.id)
        if industry:
            out.extend(industry.companies)
    return out


def company(symbol: str | None) -> IndustryCompanyRef | None:
    """A company VeriFi tracks on its sector dashboards, else any NSE-listed
    company, by symbol or name. Filings for the latter are fetched on demand."""
    if not symbol:
        return None
    from app.industry.companies import ref_for

    return ref_for(symbol)


class FactBook:
    """All stored facts for one company, latest filing winning per period."""

    def __init__(self, db: Session, symbol: str):
        self.symbol = symbol
        self.facts: dict[tuple[str, str, date], Fact] = {}
        cid = store.company_id_for(symbol)
        rows = db.execute(
            select(FinancialFactORM, DocumentORM)
            .join(DocumentORM, DocumentORM.document_id == FinancialFactORM.document_id)
            .where(FinancialFactORM.company_id == cid, DocumentORM.status == "verified")
            .order_by(DocumentORM.filed_at.desc())
        ).all()
        for fact, doc in rows:
            key = (fact.metric, fact.period_type, fact.period_end)
            if key in self.facts:
                continue
            self.facts[key] = Fact(
                symbol=symbol, metric=fact.metric, period_type=fact.period_type, period_start=fact.period_start,
                period_end=fact.period_end, value=Decimal(fact.value), unit=fact.unit, consolidated=bool(fact.consolidated),
                document_id=doc.document_id, source_url=doc.source_url, filed_at=doc.filed_at, audited=doc.audited,
                revision=doc.revision, status=fact.verification_status, note=fact.note, origin=fact.origin,
            )

    def get(self, metric: str, period_type: str, period_end: date) -> Fact | None:
        store_metric = METRICS[metric]["store"] if metric in METRICS else metric
        return self.facts.get((store_metric, period_type, period_end))

    def periods(self, period_type: str = "quarter", metric: str = "revenue") -> list[date]:
        store_metric = METRICS[metric]["store"] if metric in METRICS else metric
        return sorted({k[2] for k in self.facts if k[0] == store_metric and k[1] == period_type}, reverse=True)

    def latest(self, period_type: str = "quarter") -> date | None:
        ps = self.periods(period_type)
        return ps[0] if ps else None
