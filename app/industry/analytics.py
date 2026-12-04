from __future__ import annotations

import math
from datetime import date
from statistics import mean, median
from typing import Any

from app.industry.nse import Filing
from app.schemas.industry import (
    CompanyMetrics,
    Concentration,
    CrossCheck,
    IndustryCompanyRef,
    Insight,
    MetricAggregate,
    QuarterPoint,
)

AGGREGATED_METRICS: dict[str, bool | None] = {
    "revenue_ttm": None,
    "net_income_ttm": None,
    "revenue_growth_yoy": True,
    "earnings_growth_yoy": True,
    "operating_margin": True,
    "profit_margin": True,
    "eps_ttm": None,
    "net_interest_income_ttm": None,
    "cost_to_income": False,
    "gross_npa_pct": False,
    "net_npa_pct": False,
    "solvency_ratio": True,
    "expense_ratio": False,
}
WEIGHTED_METRICS = {"revenue_growth_yoy", "earnings_growth_yoy", "operating_margin", "profit_margin", "cost_to_income"}

# What "operating margin" measures in each kind of sector.
OPERATING_LABEL = {
    "general": "operating margin",
    "lender": "pre-tax margin",
    "bank": "pre-provision operating margin",
    "insurer": "operating margin",
}
REVENUE_LABEL = {"general": "revenue", "lender": "revenue", "bank": "total income", "insurer": "net premium income"}


def _operating_profit(f: Filing, profile: str) -> float | None:
    if profile == "lender":
        # Interest is an NBFC's cost of goods, so it is not added back.
        return f.profit_before_exceptional_and_tax if f.profit_before_exceptional_and_tax is not None else f.profit_before_tax
    if profile == "insurer":
        return None  # no comparable operating line in the insurance format
    return f.operating_profit


def num(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        f = float(value)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def _days(a: str, b: str) -> int:
    return abs((date.fromisoformat(a) - date.fromisoformat(b)).days)


def trailing_four(filings: list[Filing], ending: str | None = None) -> list[Filing] | None:
    start = 0 if ending is None else next((i for i, f in enumerate(filings) if f.period_end == ending), None)
    if start is None:
        return None
    window = filings[start:start + 4]
    if len(window) < 4:
        return None
    for newer, older in zip(window, window[1:]):
        if not 80 <= _days(newer.period_end, older.period_end) <= 100:
            return None
    return window


def _sum(values: list[float | None]) -> float | None:
    return sum(values) if values and all(v is not None for v in values) else None


def _year_earlier(filings: list[Filing], period_end: str) -> Filing | None:
    return next((f for f in filings if f.period_end < period_end and 350 <= _days(period_end, f.period_end) <= 380), None)


def _growth(now: float | None, before: float | None) -> float | None:
    return now / before - 1 if now is not None and before is not None and before > 0 else None


def _check(metric: str, label: str, reported: float | None, recomputed: float | None, tolerance_pct: float,
           ok_text: str, bad_text: str, missing_text: str) -> CrossCheck:
    if reported is None or recomputed is None or recomputed == 0:
        return CrossCheck(metric=metric, label=label, reported=reported, recomputed=recomputed,
                          tolerance_pct=tolerance_pct, status="unavailable", detail=missing_text)
    diff = abs(reported - recomputed) / abs(recomputed) * 100
    ok = diff <= tolerance_pct
    return CrossCheck(
        metric=metric, label=label, reported=reported, recomputed=recomputed, difference_pct=round(diff, 3),
        tolerance_pct=tolerance_pct, status="verified" if ok else "mismatch",
        detail=(ok_text if ok else bad_text).replace("{diff}", f"{diff:.2f}"),
    )


def build_company_metrics(ref: IndustryCompanyRef, filings: list[Filing], profile: str = "general") -> CompanyMetrics:
    metrics = CompanyMetrics(name=ref.name, short_name=ref.short_name, symbol=ref.symbol, nse=ref.nse, tier=ref.tier, profile=profile)
    if not filings:
        metrics.available = False
        metrics.error = "No reported results stored for this company yet."
        return metrics

    latest = filings[0]
    metrics.latest_quarter = latest.period_end
    metrics.basis = "Consolidated" if latest.consolidated else "Standalone"
    metrics.shares_outstanding = latest.shares
    metrics.quarters = [
        QuarterPoint(
            period_end=f.period_end, revenue=f.revenue, net_income=f.net_income, operating_profit=_operating_profit(f, profile),
            eps_diluted=f.eps_diluted, filed_at=f.filed_at, audited=f.audited, basis="Consolidated" if f.consolidated else "Standalone", filing_url=f.url, notes=f.notes,
        )
        for f in reversed(filings)
    ]

    ttm = trailing_four(filings)
    if ttm:
        metrics.ttm_quarters = [f.period_end for f in ttm]
        metrics.revenue_ttm = _sum([f.revenue for f in ttm])
        metrics.net_income_ttm = _sum([f.net_income for f in ttm])
        op = _sum([_operating_profit(f, profile) for f in ttm])
        if op is not None and metrics.revenue_ttm:
            metrics.operating_margin = op / metrics.revenue_ttm
        if metrics.net_income_ttm is not None and metrics.revenue_ttm:
            metrics.profit_margin = metrics.net_income_ttm / metrics.revenue_ttm
        metrics.eps_ttm = _sum([f.eps_diluted for f in ttm])
        metrics.net_interest_income_ttm = _sum([f.net_interest_income for f in ttm])
        expended = _sum([f.interest_expended for f in ttm])
        ppop = _sum([f.operating_profit_reported for f in ttm])
        if metrics.revenue_ttm and expended is not None and ppop is not None:
            net_revenue = metrics.revenue_ttm - expended  # NII + other income
            if net_revenue > 0:
                metrics.cost_to_income = (net_revenue - ppop) / net_revenue
    # Point-in-time ratios: the latest quarter that reports them.
    metrics.gross_npa_pct = next((f.gross_npa_pct for f in filings if f.gross_npa_pct is not None), None)
    metrics.net_npa_pct = next((f.net_npa_pct for f in filings if f.net_npa_pct is not None), None)
    metrics.solvency_ratio = next((f.solvency_ratio for f in filings if f.solvency_ratio is not None), None)
    metrics.expense_ratio = latest.expense_ratio

    prior = _year_earlier(filings, latest.period_end)
    if prior:
        metrics.yoy_compared_with = prior.period_end
        metrics.revenue_growth_yoy = _growth(latest.revenue, prior.revenue)
        metrics.earnings_growth_yoy = _growth(latest.net_income, prior.net_income)

    fy = next((f for f in filings if f.annual_revenue is not None), None)
    fy_quarters = trailing_four(filings, fy.period_end) if fy else None
    fy_label = f"FY ending {fy.period_end}" if fy else "the latest fiscal year"
    missing_fy = "The four quarters of a full fiscal year aren't all available to reconcile yet."
    implied_shares = latest.net_income / latest.eps_basic if latest.net_income and latest.eps_basic else None
    prev_shares = filings[1].shares if len(filings) > 1 else None
    counts = [c for c in (latest.shares, prev_shares) if c]
    nearest = min(counts, key=lambda c: abs(c - implied_shares)) if implied_shares and counts else None
    if implied_shares and len(counts) == 2 and min(counts) <= implied_shares <= max(counts):
        nearest = implied_shares
    checks = [
        _check("revenue_ttm", "Quarterly filings add up to the annual report (revenue)",
               fy.annual_revenue if fy else None, _sum([f.revenue for f in fy_quarters]) if fy_quarters else None, 1.5,
               f"The four quarterly revenue figures for {fy_label} sum to the full-year figure in the annual results (within {{diff}}%).",
               f"The four quarterly revenue figures for {fy_label} differ from the full-year figure by {{diff}}% - more than a later restatement of an earlier quarter would explain.",
               missing_fy),
        _check("net_income_ttm", "Quarterly filings add up to the annual report (net profit)",
               fy.annual_net_income if fy else None, _sum([f.net_income for f in fy_quarters]) if fy_quarters else None, 1.5,
               f"The four quarterly net profit figures for {fy_label} sum to the full-year figure (within {{diff}}%).",
               f"The four quarterly net profit figures for {fy_label} differ from the full-year figure by {{diff}}%.",
               missing_fy),
        _check("eps", "Reported EPS is consistent with net profit and shares in issue",
               implied_shares, nearest, 3.0,
               "Net profit ÷ reported basic EPS gives a share count consistent with the shares in issue during the quarter (within {diff}%).",
               "Net profit ÷ reported basic EPS implies a share count {diff}% away from the shares in issue - usually treasury shares held by an employee trust.",
               "The filing doesn't report enough to recompute EPS."
               + (" Insurers' results don't state the face value of their shares." if latest.format == "insurer" else "")),
    ]
    if latest.format == "bank":
        parts = (latest.interest_earned + latest.other_income
                 if latest.interest_earned is not None and latest.other_income is not None else None)
        pre_tax = (latest.operating_profit_reported - latest.provisions + (latest.exceptional_items or 0.0)
                   if latest.operating_profit_reported is not None and latest.provisions is not None else None)
        q = latest.period_end
        checks += [
            _check("bank_income", "Total income = interest earned + other income",
                   latest.revenue, parts, 0.5,
                   f"For the quarter ending {q}, interest earned plus other income equals the reported total income (within {{diff}}%).",
                   f"For the quarter ending {q}, interest earned plus other income differs from the reported total income by {{diff}}%.",
                   "The filing doesn't report the components of total income."),
            _check("bank_pbt", "Profit before tax = operating profit - provisions + exceptional items",
                   latest.profit_before_tax, pre_tax, 0.5,
                   f"For the quarter ending {q}, operating profit before provisions, less provisions, plus exceptional items, equals the reported profit before tax (within {{diff}}%).",
                   f"For the quarter ending {q}, operating profit before provisions, less provisions, plus exceptional items, differs from the reported profit before tax by {{diff}}%.",
                   "The filing doesn't report operating profit, provisions and profit before tax together."),
        ]
    standalone = [f.period_end for f in filings if not f.consolidated]
    if standalone:
        checks.append(CrossCheck(
            metric="basis", label="Standalone results", tolerance_pct=0, status="unavailable", informational=True,
            detail=("This company files standalone results only (it has no subsidiaries to consolidate), so its "
                    "standalone figures are used." if len(standalone) == len(filings) else
                    f"Standalone results are used for the quarters ending {', '.join(standalone)}, which have no consolidated filing."),
        ))
    for f in filings:
        for note in f.notes:
            checks.append(CrossCheck(
                metric="filing_correction", label=f"Filing note - quarter ending {f.period_end}", tolerance_pct=0,
                status="unavailable", informational=True, detail=note,
            ))
    metrics.checks = checks
    statuses = {c.status for c in checks if not c.informational}
    metrics.verification_status = "mismatch" if "mismatch" in statuses else "verified" if "verified" in statuses else "unavailable"
    return metrics


def compute_revenue_share(companies: list[CompanyMetrics]) -> Concentration:
    with_rev = [c for c in companies if c.revenue_ttm]
    total = sum(c.revenue_ttm for c in with_rev)
    if not total:
        return Concentration()
    for c in with_rev:
        c.revenue_share = c.revenue_ttm / total
    shares = sorted((c.revenue_share for c in with_rev), reverse=True)
    hhi = sum(s * s for s in shares)
    largest = max(with_rev, key=lambda c: c.revenue_ttm)
    return Concentration(
        total_revenue=total,
        hhi=hhi,
        effective_companies=1 / hhi if hhi else None,
        top3_share=sum(shares[:3]),
        largest=largest.short_name,
        largest_share=largest.revenue_share,
    )


def compute_aggregates(companies: list[CompanyMetrics]) -> dict[str, MetricAggregate]:
    result: dict[str, MetricAggregate] = {}
    for metric, higher_is_better in AGGREGATED_METRICS.items():
        pts = [(c, getattr(c, metric)) for c in companies if c.available and getattr(c, metric) is not None]
        if not pts:
            result[metric] = MetricAggregate(metric=metric)
            continue
        values = [v for _, v in pts]
        weighted = None
        if metric in WEIGHTED_METRICS:
            wpts = [(c.revenue_ttm, v) for c, v in pts if c.revenue_ttm]
            wsum = sum(w for w, _ in wpts)
            weighted = sum(w * v for w, v in wpts) / wsum if wsum else None
        top = max(pts, key=lambda p: p[1])[0].short_name
        bottom = min(pts, key=lambda p: p[1])[0].short_name
        result[metric] = MetricAggregate(
            metric=metric, median=median(values), mean=mean(values), weighted_mean=weighted,
            min=min(values), max=max(values), count=len(values),
            leader=None if higher_is_better is None else (top if higher_is_better else bottom),
            laggard=None if higher_is_better is None else (bottom if higher_is_better else top),
        )
    return result


def _pct(v: float | None, digits: int = 1) -> str:
    return "n/a" if v is None else f"{v * 100:.{digits}f}%"


MAJOR_MIN, MAJOR_SHARE, SMALL_GROUP = 10, 0.8, 12


def _major(companies: list[CompanyMetrics]) -> list[CompanyMetrics]:
    """The largest companies that together earn 80% of the group's revenue
    (at least ten); the whole group when it's small."""
    if len(companies) <= SMALL_GROUP:
        return companies
    ranked = sorted((c for c in companies if c.revenue_ttm), key=lambda c: c.revenue_ttm, reverse=True)
    total = sum(c.revenue_ttm for c in ranked) or 1
    out, running = [], 0.0
    for c in ranked:
        if len(out) >= MAJOR_MIN and running / total >= MAJOR_SHARE:
            break
        out.append(c)
        running += c.revenue_ttm
    return out or companies


def _names(names: list[str], limit: int = 6) -> str:
    return ", ".join(names) if len(names) <= limit else ", ".join(names[:limit]) + f" and {len(names) - limit} more"


def build_insights(
    companies: list[CompanyMetrics],
    aggregates: dict[str, MetricAggregate],
    concentration: Concentration,
    profile: str = "general",
) -> list[Insight]:
    by_short = {c.short_name: c for c in companies}
    out: list[Insight] = []
    rev = REVENUE_LABEL.get(profile, "revenue")
    op_label = OPERATING_LABEL.get(profile, "operating margin")

    # In a big sector the extremes are tiny companies off a small base (a
    # micro-cap tripling revenue), so leaders are named among the companies
    # that earn most of the sector's revenue.
    major = _major(companies)
    among = f"Among the {len(major)} largest companies, " if len(major) < len(companies) else ""
    if among:
        aggregates = {**aggregates, **compute_aggregates(major)}
        by_short = {c.short_name: c for c in companies}

    if concentration.total_revenue:
        n = sum(1 for c in companies if c.revenue_ttm)
        out.append(Insight(
            kind="concentration",
            title=f"{concentration.largest} earns {_pct(concentration.largest_share, 0)} of the industry's {rev}",
            detail=(f"The three largest companies account for {_pct(concentration.top3_share, 0)} of combined {rev}. "
                    f"It is spread as if across {concentration.effective_companies:.1f} equal-sized companies, not {n}."),
        ))

    growth = aggregates.get("revenue_growth_yoy")
    if growth and growth.count >= 2:
        lead, lag = by_short[growth.leader], by_short[growth.laggard]
        out.append(Insight(
            kind="growth",
            title=f"{lead.short_name} is growing fastest at {_pct(lead.revenue_growth_yoy)} YoY",
            detail=((f"{among}median {rev} growth is {_pct(growth.median)}; " if among
                     else f"Median {rev} growth across the group is {_pct(growth.median)}; ")
                    + f"{lag.short_name} is slowest at {_pct(lag.revenue_growth_yoy)}."),
        ))

    margin = aggregates.get("operating_margin")
    if margin and margin.count >= 2:
        lead = by_short[margin.leader]
        out.append(Insight(
            kind="profitability",
            title=f"{lead.short_name} has the widest {op_label} ({_pct(lead.operating_margin)})",
            detail=((f"{among}the median is {_pct(margin.median)}" if among else f"Industry median is {_pct(margin.median)}")
                    + (f", or {_pct(margin.weighted_mean)} for the industry as a whole." if margin.weighted_mean is not None else ".")),
        ))

    both = [c for c in companies if c.revenue_growth_yoy is not None and c.earnings_growth_yoy is not None]
    if both:
        ahead = [c.short_name for c in both if c.earnings_growth_yoy > c.revenue_growth_yoy]
        out.append(Insight(
            kind="earnings",
            title=f"Profit grew faster than {rev} at {len(ahead)} of {len(both)} companies",
            detail=("Latest quarter vs. the same quarter a year earlier. "
                    + (f"Profit outpaced {rev} at {_names(ahead)} - margins widened." if ahead
                       else f"Nowhere did profit outpace {rev} - margins narrowed across the group.")),
        ))

    net = aggregates.get("profit_margin")
    if net and net.count >= 2:
        lead, lag = by_short[net.leader], by_short[net.laggard]
        out.append(Insight(
            kind="profitability",
            title=f"{lead.short_name} keeps {_pct(lead.profit_margin)} of {rev} as net profit",
            detail=(f"{among}the median net margin is {_pct(net.median)}" if among else f"The median net margin is {_pct(net.median)}")
                   + f"; {lag.short_name} is lowest at {_pct(lag.profit_margin)}.",
        ))

    out.extend(_sector_insights(major, aggregates, profile))

    verified = sum(1 for c in companies if c.verification_status == "verified")
    mismatched = [c.short_name for c in companies if c.verification_status == "mismatch"]
    out.append(Insight(
        kind="data",
        title=f"{verified} of {len(companies)} companies pass every consistency check",
        detail=("Quarterly filings were reconciled with each annual report, and reported EPS with net profit and shares in issue"
                + ("; each bank's income and profit lines with their own components. " if profile == "bank" else ". ")
                + (f"Review: {', '.join(mismatched)} - at least one figure disagrees beyond tolerance." if mismatched
                   else "No figure disagreed beyond tolerance.")),
    ))
    return out


def _sector_insights(companies: list[CompanyMetrics], aggregates: dict[str, MetricAggregate], profile: str) -> list[Insight]:
    by_short = {c.short_name: c for c in companies}
    out: list[Insight] = []
    if profile == "bank":
        cti = aggregates.get("cost_to_income")
        if cti and cti.count >= 2:
            lead, lag = by_short[cti.leader], by_short[cti.laggard]
            out.append(Insight(
                kind="profitability",
                title=f"{lead.short_name} runs leanest: {_pct(lead.cost_to_income)} of net revenue goes on costs",
                detail=(f"Cost-to-income (operating expenses / (net interest income + other income)) has a median of "
                        f"{_pct(cti.median)}; {lag.short_name} is highest at {_pct(lag.cost_to_income)}."),
            ))
        npa = [c for c in companies if c.gross_npa_pct is not None]
        if len(npa) >= 2:
            best, worst = min(npa, key=lambda c: c.gross_npa_pct), max(npa, key=lambda c: c.gross_npa_pct)
            out.append(Insight(
                kind="quality",
                title=f"{best.short_name} has the cleanest loan book: gross NPA {_pct(best.gross_npa_pct, 2)}",
                detail=f"{worst.short_name} reports the highest gross NPA at {_pct(worst.gross_npa_pct, 2)}. "
                       f"{len(companies) - len(npa)} of {len(companies)} banks don't state NPAs in their consolidated results.",
            ))
    if profile == "insurer":
        sol = [c for c in companies if c.solvency_ratio is not None]
        if len(sol) >= 2:
            low = min(sol, key=lambda c: c.solvency_ratio)
            high = max(sol, key=lambda c: c.solvency_ratio)
            out.append(Insight(
                kind="quality",
                title=f"Every insurer reporting solvency is above the 1.5x regulatory minimum" if low.solvency_ratio >= 1.5
                      else f"{low.short_name}'s solvency ratio ({low.solvency_ratio:.2f}x) is below the 1.5x regulatory minimum",
                detail=f"Solvency ranges from {low.solvency_ratio:.2f}x ({low.short_name}) to {high.solvency_ratio:.2f}x ({high.short_name}).",
            ))
    return out
