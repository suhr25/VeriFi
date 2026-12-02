from __future__ import annotations

import time
from datetime import date

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.answer.intent import Intent, PeriodRequest
from app.datastore import store, sync
from app.industry import analytics
from app.industry.nse import Filing
from app.industry.companies import profile_for
from app.industry.universe import find_universe_company, industry_for_company, nse_industry_for_company
from app.schemas.answer import CompanyOption, ComparisonRow, DatabaseAnswer, NotAnswered, PeriodFigures
from app.schemas.industry import CompanyMetrics
from app.storage.models import CompanyORM

ROWS: dict[str, tuple[str, str, bool | None]] = {
    "revenue_ttm": ("Revenue (last 12 months)", "inr", None),
    "revenue_growth_yoy": ("Revenue growth (YoY, latest quarter)", "pct_signed", True),
    "net_income_ttm": ("Net profit (last 12 months)", "inr", None),
    "earnings_growth_yoy": ("Profit growth (YoY, latest quarter)", "pct_signed", True),
    "operating_margin": ("Operating margin", "pct", True),
    "profit_margin": ("Net margin", "pct", True),
    "eps_ttm": ("EPS (last 12 months, diluted)", "rupees", None),
    "revenue_share": ("Share of industry revenue", "pct", None),
}


def _row_labels(industry, profile: str | None = None) -> dict[str, tuple[str, str, bool | None]]:
    """ROWS in the companies' own terms (total income for banks, and so on).
    `industry` is their shared sector, if any; `profile` their shared metric set."""
    profile = profile or (industry.profile if industry else None)
    if profile is None or (industry is None and profile == "general"):
        return ROWS
    rev = analytics.REVENUE_LABEL.get(profile, "revenue")
    op = analytics.OPERATING_LABEL.get(profile, "operating margin")
    rows = dict(ROWS)
    rows["revenue_ttm"] = (f"{rev[0].upper()}{rev[1:]} (last 12 months)", "inr", None)
    rows["revenue_growth_yoy"] = (f"{rev[0].upper()}{rev[1:]} growth (YoY, latest quarter)", "pct_signed", True)
    rows["operating_margin"] = (op[0].upper() + op[1:], "pct", True)
    if industry is not None:
        rows["revenue_share"] = (f"Share of {industry.universe} {rev}", "pct", None)
    if profile == "insurer":
        rows.pop("operating_margin")
    return rows


def _indian_group(n: int) -> str:
    s = str(abs(n))
    if len(s) <= 3:
        return s
    head, tail = s[:-3], s[-3:]
    parts = []
    while len(head) > 2:
        parts.insert(0, head[-2:])
        head = head[:-2]
    if head:
        parts.insert(0, head)
    return ",".join(parts) + "," + tail


def inr(v: float | None) -> str:
    if v is None:
        return "n/a"
    if abs(v) >= 1e12:
        return f"₹{v / 1e12:.2f} L Cr"
    return f"₹{_indian_group(round(v / 1e7))} Cr"


def pct(v: float | None, signed: bool = False) -> str:
    if v is None:
        return "n/a"
    return f"{'+' if signed and v > 0 else ''}{v * 100:.1f}%"


def _d(iso: str) -> str:
    return date.fromisoformat(iso[:10]).strftime("%d %b %Y").lstrip("0")


def _period_figures(filings: list[Filing], req: PeriodRequest, coverage: str) -> PeriodFigures:
    end = req.period_end.isoformat()
    if req.kind == "quarter":
        f = next((f for f in filings if f.period_end == end), None)
        if f:
            return PeriodFigures(found=True, label=req.label, period_end=end, revenue=f.revenue, net_income=f.net_income,
                                 operating_profit=f.operating_profit, eps_diluted=f.eps_diluted, filing_url=f.url, filed_at=f.filed_at)
    else:
        f = next((f for f in filings if f.period_end == end and f.annual_revenue is not None), None)
        if f:
            return PeriodFigures(found=True, label=req.label, period_end=end, revenue=f.annual_revenue,
                                 net_income=f.annual_net_income, filing_url=f.url, filed_at=f.filed_at)
    return PeriodFigures(found=False, label=req.label, period_end=end,
                         message=f"{req.label} isn't in the database. Stored results cover {coverage}.")


def _rows(companies: list[CompanyMetrics], metrics: list[str], labels: dict | None = None) -> list[ComparisonRow]:
    rows = []
    labels = labels or ROWS
    for key in metrics:
        if key not in labels:
            continue
        label, kind, better = labels[key]
        values = {c.nse: getattr(c, key) for c in companies}
        present = {k: v for k, v in values.items() if v is not None}
        leader = None
        if better is not None and len(present) >= 2:
            leader = (max if better else min)(present, key=present.get)
        rows.append(ComparisonRow(metric=key, label=label, kind=kind, values=values, leader=leader))
    return rows


def _company_summary(c: CompanyMetrics) -> list[tuple[str, str]]:
    out = []
    if c.revenue_ttm is not None:
        s = f"{c.short_name} earned {inr(c.revenue_ttm)} in revenue over the last four reported quarters"
        if c.revenue_growth_yoy is not None:
            s += f"; the latest quarter (ended {_d(c.latest_quarter)}) was {pct(c.revenue_growth_yoy, True)} on the same quarter a year earlier"
        out.append(("revenue", s + "."))
    if c.operating_margin is not None or c.profit_margin is not None:
        bits = []
        if c.operating_margin is not None:
            bits.append(f"operating margin was {pct(c.operating_margin)}")
        if c.profit_margin is not None:
            bits.append(f"{'its ' if bits else ''}net margin {'was ' if not bits else ''}{pct(c.profit_margin)}")
        out.append(("margin", f"{c.short_name}'s {' and '.join(bits)} over the last four quarters."))
    if c.net_income_ttm is not None:
        s = f"{c.short_name}'s net profit over the last four reported quarters was {inr(c.net_income_ttm)}"
        if c.earnings_growth_yoy is not None:
            s += f"; the latest quarter's profit was {pct(c.earnings_growth_yoy, True)} on a year earlier"
        out.append(("profit", s + "."))
    if c.eps_ttm is not None:
        out.append(("eps", f"Diluted EPS over the last four quarters: ₹{c.eps_ttm:.2f}."))
    return out


def _comparison_summary(cs: list[CompanyMetrics]) -> list[tuple[str, str]]:
    many = len(cs) > 2
    out = []
    by_rev = sorted([c for c in cs if c.revenue_ttm], key=lambda c: c.revenue_ttm, reverse=True)
    if len(by_rev) >= 2:
        a, b = by_rev[0], by_rev[-1]
        out.append(("revenue", f"{a.short_name} is the {'largest' if many else 'larger'} business: {inr(a.revenue_ttm)} of revenue over the last 12 months, "
                               f"{a.revenue_ttm / b.revenue_ttm:.1f}× {b.short_name}'s {inr(b.revenue_ttm)}."))
    grow = sorted([c for c in cs if c.revenue_growth_yoy is not None], key=lambda c: c.revenue_growth_yoy, reverse=True)
    if len(grow) >= 2:
        out.append(("growth", f"{grow[0].short_name} is growing {'fastest' if many else 'faster'}: revenue "
                              + ", ".join(f"{c.short_name} {pct(c.revenue_growth_yoy, True)}" for c in grow) + " YoY (latest quarter)."))
    marg = sorted([c for c in cs if c.operating_margin is not None], key=lambda c: c.operating_margin, reverse=True)
    if len(marg) >= 2:
        s = (f"{marg[0].short_name} is {'the most' if many else 'more'} profitable: operating margin "
             + ", ".join(f"{c.short_name} {pct(c.operating_margin)}" for c in marg))
        if all(c.profit_margin is not None for c in marg):
            s += "; net margin " + ", ".join(f"{c.short_name} {pct(c.profit_margin)}" for c in marg)
        out.append(("margin", s + "."))
    prof = sorted([c for c in cs if c.earnings_growth_yoy is not None], key=lambda c: c.earnings_growth_yoy, reverse=True)
    if len(prof) >= 2:
        out.append(("profit", "Profit growth (latest quarter, YoY): " + ", ".join(f"{c.short_name} {pct(c.earnings_growth_yoy, True)}" for c in prof) + "."))
    return out


TOPIC_OF = {"revenue_ttm": "revenue", "revenue_share": "revenue", "revenue_growth_yoy": "growth", "net_income_ttm": "profit",
            "earnings_growth_yoy": "profit", "operating_margin": "margin", "profit_margin": "margin", "eps_ttm": "eps"}


def _ordered(pairs: list[tuple[str, str]], intent: Intent) -> list[str]:
    if not intent.metrics_explicit:
        return [s for _, s in pairs]
    wanted = []
    for m in intent.metrics:
        t = TOPIC_OF.get(m)
        if t and t not in wanted:
            wanted.append(t)
    rank = {t: i for i, t in enumerate(wanted)}
    return [s for _, s in sorted(pairs, key=lambda p: rank.get(p[0], len(rank)))]


def _verification_line(cs: list[CompanyMetrics]) -> str:
    bad = [c.short_name for c in cs if c.verification_status == "mismatch"]
    if bad:
        return f"Check the flags on {', '.join(bad)}: at least one reported figure disagrees with the company's own annual report."
    who = "Both companies'" if len(cs) == 2 else ("All companies'" if len(cs) > 2 else f"{cs[0].short_name}'s")
    return f"{who} figures pass every consistency check against their own filings."


TIER_RANK = {"Large cap": 0, "Mid cap": 1, "Small cap": 2, "Micro cap": 3}


def _size_rank(symbol: str) -> int:
    """Larger companies first when a name fits several (Reliance Industries
    before Reliance Communications)."""
    ref = find_universe_company(symbol)
    return TIER_RANK.get(ref.tier, 4) if ref else 5


def answer(db: Session, intent: Intent) -> DatabaseAnswer | NotAnswered:
    started = time.perf_counter()
    if not intent.companies:
        if intent.ambiguous:
            phrase, options = intent.ambiguous[0]
            options = sorted(options, key=lambda o: _size_rank(o[0]))
            names = ", ".join(f"{name} ({sym})" for sym, name in options[:6])
            return NotAnswered(reason=f'"{phrase}" could be several NSE-listed companies: {names}. Name the one you mean.',
                               kind="ambiguous", phrase=phrase,
                               options=[CompanyOption(symbol=sym, name=name) for sym, name in options[:8]])
        return NotAnswered(reason="No NSE-listed company was named.")

    warnings = []
    # Any NSE-listed company: fetched the first time it's asked about. Sector
    # companies are kept fresh by their dashboards; others refresh when stale.
    missing, stale = sync.freshness(intent.companies)
    todo = missing + [r for r in stale if find_universe_company(r.nse) is None or industry_for_company(r.nse).auto]
    for ref in todo:  # keep each newly fetched company filed under its own sector
        home = industry_for_company(ref.nse)
        warnings += sync.refresh([ref], home.id if home else None)

    ids = [store.company_id_for(r.nse) for r in intent.companies]
    industry = industry_for_company(intent.companies[0].nse)
    peer_refs = [r for r in (industry.companies if industry else []) if r.nse not in {c.nse for c in intent.companies}]
    all_refs = [*intent.companies, *peer_refs]
    filings = store.load_filings_many(db, [store.company_id_for(r.nse) for r in all_refs], limit=12)
    metrics = {}
    for r in all_refs:
        fs = filings[store.company_id_for(r.nse)]
        metrics[r.nse] = analytics.build_company_metrics(r, fs, profile_for(r, fs))
    analytics.compute_revenue_share([m for m in metrics.values() if m.available])

    companies = [metrics[r.nse] for r in intent.companies]
    peers = [c for c in companies if c.available]
    if not peers:
        return NotAnswered(reason="No stored results for these companies yet.", kind="no_data")

    ends = sorted({f.period_end for cid in ids for f in filings[cid]})
    coverage = f"quarters ended {_d(ends[0])} to {_d(ends[-1])}" if ends else "no quarters yet"

    period_figures = {}
    if intent.period:
        for ref, cid in zip(intent.companies, ids):
            period_figures[ref.nse] = _period_figures(filings[cid], intent.period, coverage)

    summary = _ordered(_comparison_summary(peers) if len(peers) >= 2 else _company_summary(peers[0]), intent)
    if intent.period:
        lead = []
        for ref in intent.companies:
            pf = period_figures[ref.nse]
            if pf.found:
                bits = [f"revenue {inr(pf.revenue)}"] + ([f"net profit {inr(pf.net_income)}"] if pf.net_income is not None else [])
                lead.append(f"{ref.short_name}, {pf.label}: " + ", ".join(bits) + ".")
            else:
                lead.append(f"{ref.short_name}: {pf.message} The latest figures are shown instead.")
        summary = lead + summary
    summary.append(_verification_line(peers))

    synced = [s for s in db.scalars(select(CompanyORM.last_synced_at).where(CompanyORM.company_id.in_(ids))) if s]
    return DatabaseAnswer(
        query=intent.query,
        intent="comparison" if len(peers) >= 2 else "company",
        companies=companies,
        focus_metrics=intent.metrics,
        period_label=intent.period.label if intent.period else None,
        period_figures=period_figures,
        industry_id=(nse_industry_for_company(intent.companies[0].nse) or industry).id if industry else None,
        comparison=_rows(companies, list(ROWS), _row_labels(
            industry if all(industry_for_company(r.nse) is industry for r in intent.companies) else None,
            profiles.pop() if len(profiles := {metrics[r.nse].profile for r in intent.companies}) == 1 else None)),
        summary=summary,
        coverage=coverage,
        wants_qualitative=intent.wants_qualitative,
        qualitative_terms=intent.qualitative_terms,
        elapsed_ms=round((time.perf_counter() - started) * 1000),
        synced_at=min(synced).isoformat() if synced else None,
        warnings=warnings,
    )
