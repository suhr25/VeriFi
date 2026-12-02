"""Exchange filings client - the automated source of company financials.

Company financials come from the XBRL of each company's quarterly results as
filed with the exchange ("Integrated Filing - Financials", consolidated):
the audited/reviewed numbers the company published, not an aggregator's
re-keyed copy. Parsed filings are stored in the database (app/datastore);
this module only lists and parses them.

The exchange's JSON API needs a browser-like client with session cookies, so
a Chrome-impersonating curl_cffi session is warmed on the homepage first.
One session per thread - curl_cffi sessions aren't safe to share.
"""
from __future__ import annotations

import logging
import re
import threading
from urllib.parse import quote
from dataclasses import dataclass, field
from datetime import date, datetime

logger = logging.getLogger("financial_research_agent.industry.nse")

BASE = "https://www.nseindia.com"
FILINGS_URL = BASE + "/api/integrated-filing-results?index=equities&symbol={symbol}&type=Integrated%20Filing-%20Financials"

TIMEOUT = 20


class NSEError(RuntimeError):
    pass


_local = threading.local()


def _session():
    from curl_cffi import requests

    sess = getattr(_local, "session", None)
    if sess is None:
        sess = requests.Session(impersonate="chrome")
        sess.get(BASE + "/", timeout=TIMEOUT)  # sets the cookies the API requires
        _local.session = sess
    return sess


def _get(url: str, referer: str = BASE + "/"):
    for attempt in (1, 2):
        resp = _session().get(url, timeout=TIMEOUT, headers={"Referer": referer})
        if resp.status_code in (401, 403) and attempt == 1:
            _local.session = None  # cookies expired - re-warm once
            continue
        if resp.status_code != 200:
            raise NSEError(f"NSE returned HTTP {resp.status_code} for {url.split('?')[0]}")
        return resp
    raise NSEError(f"NSE refused {url.split('?')[0]}")


@dataclass
class Filing:
    symbol: str
    period_start: str
    period_end: str
    filed_at: str
    audited: str | None
    revision: str | None
    url: str
    revenue: float | None = None
    net_income: float | None = None
    profit_before_exceptional_and_tax: float | None = None
    profit_before_tax: float | None = None
    finance_costs: float | None = None
    other_income: float | None = None
    eps_basic: float | None = None
    eps_diluted: float | None = None
    paid_up_capital: float | None = None
    face_value: float | None = None
    annual_start: str | None = None
    annual_revenue: float | None = None
    annual_net_income: float | None = None
    # Banks and insurers file in their own formats. These are only set for
    # them (see parse_filing_xbrl); for everyone else they stay None.
    operating_profit_reported: float | None = None  # banks: operating profit before provisions
    interest_earned: float | None = None
    interest_expended: float | None = None
    provisions: float | None = None
    exceptional_items: float | None = None
    gross_npa_pct: float | None = None
    net_npa_pct: float | None = None
    solvency_ratio: float | None = None
    expense_ratio: float | None = None
    consolidated: bool = True
    notes: list[str] = field(default_factory=list)

    @property
    def format(self) -> str:
        """Which results format the filing used: 'bank', 'insurer' or 'indas'."""
        if self.interest_earned is not None:
            return "bank"
        if self.solvency_ratio is not None or self.expense_ratio is not None:
            return "insurer"
        return "indas"

    @property
    def net_interest_income(self) -> float | None:
        if self.interest_earned is None or self.interest_expended is None:
            return None
        return self.interest_earned - self.interest_expended

    @property
    def shares(self) -> float | None:
        if self.paid_up_capital and self.face_value:
            return self.paid_up_capital / self.face_value
        return None

    @property
    def operating_profit(self) -> float | None:
        if self.operating_profit_reported is not None:
            return self.operating_profit_reported
        base = self.profit_before_exceptional_and_tax if self.profit_before_exceptional_and_tax is not None else self.profit_before_tax
        if base is None or self.finance_costs is None or self.other_income is None:
            return None
        return base + self.finance_costs - self.other_income


_CONTEXT_RE = re.compile(r'<xbrli:context id="([^"]+)">(.*?)</xbrli:context>', re.S)


def _fact_values(xml: str, tag: str) -> list[tuple[str, str]]:
    out = []
    for attrs, value in re.findall(rf"<in-[a-z-]+:{tag}\b([^>]*)>([^<]*)<", xml):
        ctx = re.search(r'contextRef="([^"]+)"', attrs)
        if ctx:
            out.append((ctx.group(1), value.strip()))
    return out


def parse_filing_xbrl(xml: str, meta: dict) -> Filing:
    contexts: dict[str, tuple[str, str]] = {}
    for cid, body in _CONTEXT_RE.findall(xml):
        if "explicitMember" in body or "typedMember" in body:
            continue
        start = re.search(r"startDate>([^<]+)<", body)
        end = re.search(r"endDate>([^<]+)<", body)
        if start and end:
            contexts[cid] = (start.group(1).strip(), end.group(1).strip())

    period_end = datetime.strptime(meta["qe_Date"], "%d-%b-%Y").date().isoformat()

    def span(cid: str) -> int | None:
        if cid not in contexts:
            return None
        s, e = contexts[cid]
        if e != period_end:
            return None
        return (date.fromisoformat(e) - date.fromisoformat(s)).days

    def pick(tag: str, lo: int, hi: int) -> tuple[float | None, str | None]:
        for cid, raw in _fact_values(xml, tag):
            days = span(cid)
            if days is not None and lo <= days <= hi:
                try:
                    return float(raw), contexts[cid][0]
                except ValueError:
                    continue
        return None, None

    def quarter(*tags: str) -> float | None:
        for tag in tags:
            v, _ = pick(tag, 80, 100)
            if v is not None:
                return v
        return None

    def first(lo: int, hi: int, *tags: str) -> tuple[float | None, str | None]:
        for tag in tags:
            v, start = pick(tag, lo, hi)
            if v is not None:
                return v, start
        return None, None

    # The exchange's results formats: banks (RBI schedule), insurers (IRDAI)
    # and everyone else (Ind AS - including NBFCs). Detected from the tags.
    has = lambda tag: re.search(rf"<in-[a-z-]+:{tag}\b", xml) is not None  # noqa: E731
    # Ind AS is checked first: NBFC filings also tag InterestEarned.
    if has("RevenueFromOperations"):
        fmt = "indas"
    elif has("InterestEarned"):
        fmt = "bank"
    elif has("NetPremiumIncome") or has("GrossPremiumIncome") or has("NetPremiumWritten") or has("PremiumEarned") or has("InsuranceRevenue"):
        fmt = "insurer"  # life (IRDAI), general insurers ("GI") and Ind AS 117 insurers
    else:
        fmt = "indas"
    revenue_tags = {
        "bank": ("Income",),  # total income = interest earned + other income
        # Life insurers: net premium income. General insurers: net premium
        # written (premiums net of reinsurance) - the comparable top line.
        "insurer": ("NetPremiumIncome", "GrossPremiumIncome", "NetPremiumWritten", "PremiumEarned", "InsuranceRevenue"),
        "indas": ("RevenueFromOperations",),
    }[fmt]
    profit_tags = {  # (attributable to owners, total for the period, minority interest)
        "bank": ("ProfitLossAfterTaxesMinorityInterestAndShareOfProfitLossOfAssociates", "ProfitLossForThePeriod", "ProfitLossOfMinorityInterest"),
        "insurer": (("ProfitLossAfterTaxAndExtraordinaryItems", "ProfitLossAfterTaxBeforeExtraordinaryItems", None)
                    if has("ProfitLossAfterTaxAndExtraordinaryItems")
                    else ("ProfitOrLossAttributableToOwnersOfParent", "ProfitLossForPeriod", "ProfitOrLossAttributableToNonControllingInterests")
                    if has("InsuranceRevenue") else ("ProfitLossAfterTax", "ProfitLossAfterTax", None)),
        "indas": ("ProfitOrLossAttributableToOwnersOfParent", "ProfitLossForPeriod", "ProfitOrLossAttributableToNonControllingInterests"),
    }[fmt]

    revenue, quarter_start = first(80, 100, *revenue_tags)
    annual_revenue, annual_start = first(355, 370, *revenue_tags)
    notes: list[str] = []
    if fmt == "insurer" and has("InsuranceRevenue") and not has("NetPremiumIncome"):
        notes.append("Ind AS 117 results: the top line is insurance revenue (earned over the cover period), "
                     "not net premium written, so compare it with other insurers' premiums with care.")
    if fmt == "bank" and revenue is None:
        earned, other = quarter("InterestEarned"), quarter("OtherIncome")
        if earned is not None and other is not None:
            revenue = earned + other

    def owners_profit(lo: int, hi: int, label: str) -> float | None:
        owners_tag, total_tag, nci_tag = profit_tags
        tagged, _ = pick(owners_tag, lo, hi)
        total, _ = pick(total_tag, lo, hi)
        nci = pick(nci_tag, lo, hi)[0] if nci_tag else None
        if fmt != "indas":
            # Bank and insurer formats report the owners' figure as its own
            # line; "profit for the period" there comes before associates'
            # share and extraordinary items, so it isn't a cross-check.
            return tagged if tagged is not None else (total - (nci or 0.0) if total is not None else None)
        derived = total - (nci or 0.0) if total is not None else None
        if tagged is None:
            return derived
        # Owners' and minority figures tagged the wrong way round (Glenmark,
        # Mar-2026: owners -Rs 0.1 Cr, minority Rs 301 Cr). The arithmetic
        # still adds up, so only EPS x shares shows which one is the owners'.
        eps, _ = pick("BasicEarningsLossPerShareFromContinuingAndDiscontinuedOperations", lo, hi)
        capital, face = pick("PaidUpValueOfEquityShareCapital", 80, 100)[0], pick("FaceValueOfEquityShareCapital", 80, 100)[0]
        if nci is not None and eps and capital and face:
            implied = eps * capital / face
            if abs(nci - implied) <= 0.05 * abs(implied) and abs(tagged - implied) > 0.5 * abs(implied):
                notes.append(
                    f"{label}: the filing tags profit attributable to owners as Rs {tagged / 1e7:,.1f} Cr and minority "
                    f"interest as Rs {nci / 1e7:,.1f} Cr, but its EPS (Rs {eps:,.2f}) x shares implies Rs {implied / 1e7:,.1f} Cr "
                    f"for owners - the two tags are swapped. Rs {nci / 1e7:,.1f} Cr is used."
                )
                return nci
        if derived is not None and abs(derived) > 0 and abs(tagged - derived) / abs(derived) > 0.02:
            notes.append(
                f"{label}: the filing tags profit attributable to owners as Rs {tagged / 1e7:,.1f} Cr, but its own "
                f"total profit (Rs {total / 1e7:,.1f} Cr) less minority interest (Rs {(nci or 0) / 1e7:,.1f} Cr) is "
                f"Rs {derived / 1e7:,.1f} Cr. The arithmetic figure is used."
            )
            return derived
        return tagged

    quarter_ni = owners_profit(80, 100, "Quarter")
    annual_ni = owners_profit(355, 370, "Full year")
    if revenue is None:
        notes.append("The filing doesn't tag a three-month revenue figure for this quarter, so it is shown as unavailable.")

    def npa(tag: str) -> float | None:
        # Consolidated bank results often carry 0 in the NPA fields because
        # asset-quality ratios are disclosed on the standalone results. A
        # bank with literally zero NPAs doesn't exist, so 0 means "not given".
        v = quarter(tag)
        if not v:
            return None
        return v / 100 if v > 1 else v  # tagged as a fraction (0.0121 = 1.21%)

    bank = fmt == "bank"
    insurer = fmt == "insurer"
    return Filing(
        symbol=meta["symbol"],
        period_start=quarter_start or "",
        period_end=period_end,
        filed_at=meta.get("broadcast_Date") or "",
        audited=meta.get("audited"),
        revision=meta.get("type_Sub"),
        url=meta["xbrl"],
        revenue=revenue,
        net_income=quarter_ni,
        profit_before_exceptional_and_tax=quarter("ProfitBeforeExceptionalItemsAndTax"),
        profit_before_tax=quarter("ProfitBeforeTax", "ProfitLossFromOrdinaryActivitiesBeforeTax", "ProfitLossBeforeTax", "ProfitOrLossBeforeTax"),
        finance_costs=None if bank else quarter("FinanceCosts"),
        other_income=quarter("OtherIncome"),
        eps_basic=quarter(
            "BasicEarningsLossPerShareFromContinuingAndDiscontinuedOperations", "BasicEarningsLossPerShareFromContinuingOperations",
            "BasicEarningsPerShareAfterExtraordinaryItems",
            "BasicAndDilutedEPSAfterExtraordinaryItemsNetOfTaxExpenseForThePeriodNotToBeAnnualized",
        ),
        eps_diluted=quarter(
            "DilutedEarningsLossPerShareFromContinuingAndDiscontinuedOperations", "DilutedEarningsLossPerShareFromContinuingOperations",
            "DilutedEarningsPerShareAfterExtraordinaryItems",
            "BasicAndDilutedEPSAfterExtraordinaryItemsNetOfTaxExpenseForThePeriodNotToBeAnnualized",
        ),
        paid_up_capital=quarter("PaidUpValueOfEquityShareCapital"),
        face_value=quarter("FaceValueOfEquityShareCapital"),
        annual_start=annual_start,
        annual_revenue=annual_revenue,
        annual_net_income=annual_ni,
        operating_profit_reported=quarter("OperatingProfitBeforeProvisionAndContingencies") if bank else None,
        interest_earned=quarter("InterestEarned") if bank else None,
        interest_expended=quarter("InterestExpended") if bank else None,
        provisions=quarter("ProvisionsOtherThanTaxAndContingencies") if bank else None,
        exceptional_items=quarter("ExceptionalItems") if bank else None,
        gross_npa_pct=npa("PercentageOfGrossNpa") if bank else None,
        net_npa_pct=npa("PercentageOfNpa") if bank else None,
        solvency_ratio=_solvency(quarter("SolvencyRatio")) if insurer else None,
        expense_ratio=quarter("ExpensesOfManagementRatio") if insurer else None,
        consolidated=meta.get("consolidated", "Consolidated") != "Standalone",
        notes=notes,
    )


def _solvency(value: float | None) -> float | None:
    """Solvency as a multiple (1.5x is IRDAI's minimum). General insurers' GI
    filings state it divided by 100 (2.75x as 0.0275)."""
    if value is None or value == 0:
        return None
    return value * 100 if value < 0.2 else value


def _filed(row: dict) -> datetime:
    """When the filing was made. NSE leaves broadcast_Date blank on revised
    filings, which are often the complete version (PNB and Axis Bank refiled
    Sep-2025 because the originals carried only half-year figures), so the
    upload time in the XBRL file name (..._DDMMYYYYHHMMSS_WEB.xml) is used
    when the broadcast date is missing."""
    try:
        return datetime.strptime(row.get("broadcast_Date") or "", "%d-%b-%Y %H:%M:%S")
    except ValueError:
        pass
    stamp = re.search(r"_(\d{14})_WEB\.xml$", row.get("xbrl") or "", re.IGNORECASE)
    if stamp:
        try:
            return datetime.strptime(stamp.group(1), "%d%m%Y%H%M%S")
        except ValueError:
            pass
    return datetime.min


def list_filings(symbol: str, max_quarters: int = 6) -> list[dict]:
    """The company's latest consolidated quarterly filings (metadata only) -
    standalone if it files no consolidated results -
    newest first. When a quarter was filed more than once (a revision), the
    most recently broadcast filing wins."""
    rows = _get(FILINGS_URL.format(symbol=quote(symbol, safe="")), BASE + "/companies-listing/corporate-integrated-filing").json().get("data", [])
    rows = [r for r in rows if r.get("xbrl") and r.get("qe_Date")]
    # Consolidated results when the company files them. A company with no
    # subsidiaries (e.g. SBI Life) files standalone results only - those are
    # then the complete picture, and are used and labelled as standalone.
    basis = "Consolidated" if any(r.get("consolidated") == "Consolidated" for r in rows) else "Standalone"
    # A company that stopped filing consolidated results (ICICI Prudential Life
    # files standalone only from Jun-2026) is read standalone throughout, so
    # its latest quarters aren't lost and no comparison mixes the two bases.
    quarters = sorted({r["qe_Date"] for r in rows}, key=lambda q: datetime.strptime(q, "%d-%b-%Y"), reverse=True)
    if basis == "Consolidated" and len(quarters) >= 2 and not any(
            r.get("consolidated") == "Consolidated" and r["qe_Date"] in quarters[:2] for r in rows):
        basis = "Standalone"
    latest: dict[str, dict] = {}
    for row in rows:
        if row.get("consolidated") != basis:
            continue
        prev = latest.get(row["qe_Date"])
        if prev is None or _filed(row) > _filed(prev):
            latest[row["qe_Date"]] = row
    return sorted(latest.values(), key=lambda r: datetime.strptime(r["qe_Date"], "%d-%b-%Y"), reverse=True)[:max_quarters]


def download_filing(symbol: str, row: dict) -> Filing:
    """Downloads and parses one filing listed by list_filings."""
    return parse_filing_xbrl(_get(row["xbrl"]).text, {**row, "symbol": symbol})
