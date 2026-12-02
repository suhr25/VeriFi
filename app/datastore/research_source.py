from __future__ import annotations

from datetime import date

from app.datastore import store
from app.industry import analytics
from app.schemas import CompanyEntity, Source, SourceTier, SourceType
from app.storage.database import get_session


def _cr(v: float) -> str:
    return f"{v / 1e7:,.2f} crore rupees"


def _listed_ref(company: CompanyEntity):
    """The NSE-listed company a research plan names: by ticker ("RELIANCE.NS"),
    then by name, then by a single unambiguous mention of the name."""
    from app.industry.companies import ref_for, resolve

    ticker = (company.ticker or "").upper().removesuffix(".NS").removesuffix(".BO")
    ref = (ref_for(ticker) if ticker else None) or ref_for(company.name)
    if ref is None and company.name:
        found = resolve(company.name)
        if len(found.companies) == 1 and not found.ambiguous:
            ref = found.companies[0]
    return ref


def database_financials(company: CompanyEntity) -> Source | None:
    """Stored quarterly results of any NSE-listed company as a primary source.
    Each sentence is also kept as a ready-made fact in metadata["facts"], so the
    claims come straight from the filings without an LLM extraction call."""
    from app.industry.companies import profile_for

    ref = _listed_ref(company)
    if ref is None:
        return None
    db = get_session()
    try:
        filings = store.load_filings(db, store.company_id_for(ref.nse))
    finally:
        db.close()
    if not filings:
        return None

    m = analytics.build_company_metrics(ref, filings, profile_for(ref, filings))
    latest = date.fromisoformat(filings[0].period_end).strftime("%d %B %Y")
    lines = [f"{ref.name} - consolidated financial results as reported by the company in its quarterly filings (INR)."]
    facts: list[dict] = []

    def add(sentence: str, metric: str, value: float, unit: str, period: str) -> None:
        lines.append(sentence)
        facts.append({"sentence": sentence, "metric": metric, "value": f"{value:.1f}" if unit == "%" else f"{value:.2f}", "unit": unit, "period": period})

    ttm = f"four quarters ended {latest}"
    if m.revenue_ttm is not None:
        add(f"{ref.name} revenue from operations for the {ttm} was {_cr(m.revenue_ttm)}.", "revenue", m.revenue_ttm / 1e7, "crore rupees", f"TTM ended {latest}")
    if m.net_income_ttm is not None:
        add(f"{ref.name} net profit attributable to shareholders for the {ttm} was {_cr(m.net_income_ttm)}.", "net_income",
            m.net_income_ttm / 1e7, "crore rupees", f"TTM ended {latest}")
    if m.operating_margin is not None:
        add(f"{ref.name} operating margin for the {ttm} was {m.operating_margin * 100:.1f}%.", "operating_margin",
            m.operating_margin * 100, "%", f"TTM ended {latest}")
    if m.profit_margin is not None:
        add(f"{ref.name} net profit margin for the {ttm} was {m.profit_margin * 100:.1f}%.", "net_margin",
            m.profit_margin * 100, "%", f"TTM ended {latest}")
    if m.revenue_growth_yoy is not None:
        add(f"{ref.name} revenue for the quarter ended {latest} grew {m.revenue_growth_yoy * 100:.1f}% year on year.", "revenue_growth",
            m.revenue_growth_yoy * 100, "%", f"quarter ended {latest}")
    if m.earnings_growth_yoy is not None:
        add(f"{ref.name} net profit for the quarter ended {latest} changed {m.earnings_growth_yoy * 100:+.1f}% year on year.", "net_income_growth",
            m.earnings_growth_yoy * 100, "%", f"quarter ended {latest}")
    for f in filings[:4]:
        end = date.fromisoformat(f.period_end).strftime("%d %B %Y")
        if f.revenue is not None:
            add(f"{ref.name} revenue from operations for the quarter ended {end} was {_cr(f.revenue)}.", "revenue",
                f.revenue / 1e7, "crore rupees", f"quarter ended {end}")
        if f.net_income is not None:
            add(f"{ref.name} net profit for the quarter ended {end} was {_cr(f.net_income)}.", "net_income",
                f.net_income / 1e7, "crore rupees", f"quarter ended {end}")

    return Source(
        title=f"{ref.name} - reported quarterly results (VeriFi database)",
        url=filings[0].url or None,
        source_type=SourceType.SEC_FILING,
        source_tier=SourceTier.PRIMARY_FILING,
        publisher="Company filings, stored in the VeriFi database",
        document_text="\n".join(lines),
        metadata={"company_name": ref.name, "from_database": True, "filings": [f.url for f in filings[:4]], "facts": facts},
    )
