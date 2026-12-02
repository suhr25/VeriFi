"""Deterministic claim parser: free text -> an editable claim spec.

The parser never guesses an ambiguous field. "This quarter", a bare "profit"
and a growth figure with no stated comparison are recorded as hints and left
unresolved, so the engine asks the user (or shows conditional readings)
instead of letting the parser's choice decide the verdict.
"""
from __future__ import annotations

import re
from datetime import date

from app.industry import listings
from app.industry.companies import resolve as resolve_companies
from app.verify import numbers as N
from app.verify.periods import month_end, quarter_end_for

MONTHS = {m: i for i, m in enumerate(["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], start=1)}
ORDINAL = {"first": 1, "second": 2, "third": 3, "fourth": 4, "1st": 1, "2nd": 2, "3rd": 3, "4th": 4}

UNSUPPORTED = re.compile(
    r"\b((?:operating|net|profit|ebitda|ebit|gross)\s+margins?|margins?|ebitda|ebit|operating profit|total income|"
    r"free cash flow|cash flow|dividends?|headcount|attrition|deal wins?|tcv|order book|guidance|market cap(?:italisation|italization)?|"
    r"share price|stock price)\b", re.I)
REVENUE = re.compile(r"\b(revenues?|sales|top[\s-]?line|turnover|income from operations)\b", re.I)
EPS = re.compile(r"\b(eps|earnings per share)\b", re.I)
NET_PROFIT = re.compile(r"\b(net profits?|net income|profit after tax|pat|bottom[\s-]?line|net earnings|profit attributable)\b", re.I)
PBT = re.compile(r"\b(profit before tax|pbt|pre-?tax profits?)\b", re.I)
GENERIC_PROFIT = re.compile(r"\b(profits?|earnings)\b", re.I)

YOY = re.compile(
    r"\b(yoy|y-o-y|y/y|year[\s-]on[\s-]year|year[\s-]over[\s-]year|annually|from a year (?:ago|earlier)|"
    r"(?:over|from|versus|vs\.?|compared (?:with|to)|than) (?:the )?(?:same|corresponding) (?:quarter|period) (?:of |in )?(?:the )?(?:last|previous|prior) (?:year|fiscal)|"
    r"(?:over|from|versus|vs\.?|compared (?:with|to)|than) (?:a year (?:ago|earlier)|last year|the previous year|the prior year))\b", re.I)
QOQ = re.compile(
    r"\b(qoq|q-o-q|q/q|quarter[\s-]on[\s-]quarter|quarter[\s-]over[\s-]quarter|sequential(?:ly)?|"
    r"(?:over|from|versus|vs\.?|compared (?:with|to)|than) (?:the )?(?:previous|preceding|prior|last|sequential) quarter)\b", re.I)

UP = re.compile(r"\b(grew|grow|grows|growing|growth|rose|rise|rises|rising|increased?|increases|increasing|up|jumped|jumps|climbed|"
                r"gained|surged|soared|expanded|higher|improved|doubled)\b", re.I)
DOWN = re.compile(r"\b(fell|fall|falls|falling|declined?|declines|declining|dropped|drops?|decreased?|decreases|down|slipped|"
                  r"slumped|shrank|shrunk|contracted|lower|plunged|tumbled|slid)\b", re.I)

QUAL = "|".join(p for p, _ in N.QUALIFIERS)
CUR = r"₹|rs\.?|inr|us\$|\$|usd|€|eur|£|gbp"
CUR_WORD = r"rupees?|dollars?|euros?|pounds?"
UNIT = "|".join(p for p, _ in N.UNIT_ALIASES)
NUM = r"\d{1,3}(?:,\d{2,3})+(?:\.\d+)?|\d+(?:\.\d+)?"

PCT_RE = re.compile(rf"(?:(?P<qual>{QUAL})\s+)?(?P<sign>[-−+])?(?P<num>{NUM})\s*(?:%|per\s?cent\b|percent\b|pc\b)", re.I)
AMT_RE = re.compile(
    rf"(?:(?P<qual>{QUAL})\s+)?(?P<cur>{CUR})?\s?(?P<num>{NUM})(?:\s*(?P<unit>{UNIT})\b)?(?:\s+(?P<curw>{CUR_WORD})\b)?", re.I)


def _year(text: str) -> int:
    y = int(text)
    return y + 2000 if y < 100 else y


def _qualifier(text: str | None) -> str:
    if not text:
        return "exact"
    t = text.lower().strip()
    for pattern, key in N.QUALIFIERS:
        if re.fullmatch(pattern, t):
            return key
    return "exact"


def parse_period(text: str) -> tuple[dict | None, str | None, list[dict], tuple[int, int] | None]:
    """Returns (period, hint, options, span). period is {"type", "end"} or None.
    hint names the ambiguous wording; options lists readings when there are several."""
    t = text.lower()
    if m := re.search(r"\bq([1-4])\s*[-/ ]?\s*(?:of\s+)?fy\s*'?(\d{4}|\d{2})\b", t):
        end = quarter_end_for(int(m.group(1)), _year(m.group(2)))
        return {"type": "quarter", "end": end.isoformat()}, None, [], m.span()
    if m := re.search(r"\b(first|second|third|fourth|1st|2nd|3rd|4th) quarter (?:of )?(?:fy|fiscal(?: year)?)\s*'?(\d{4}|\d{2})\b", t):
        end = quarter_end_for(ORDINAL[m.group(1)], _year(m.group(2)))
        return {"type": "quarter", "end": end.isoformat()}, None, [], m.span()
    if m := re.search(r"\bq([1-4])\s*(?:of\s*)?(cy|calendar(?: year)?)\s*(\d{4})\b", t):
        q, y = int(m.group(1)), int(m.group(3))
        return {"type": "quarter", "end": month_end(y, q * 3).isoformat()}, None, [], m.span()
    if m := re.search(r"\bq([1-4])\s*(?:of\s*)?(\d{4})\b", t):
        q, y = int(m.group(1)), int(m.group(2))
        cal, fis = month_end(y, q * 3), quarter_end_for(q, y)
        opts = [{"type": "quarter", "end": fis.isoformat(), "why": f"Indian fiscal Q{q} of FY{str(y)[-2:]}"},
                {"type": "quarter", "end": cal.isoformat(), "why": f"calendar Q{q} {y}"}]
        return None, m.group(0), opts, m.span()
    if m := re.search(r"\b(?:fy|fiscal(?: year)?)\s*'?(\d{4}|\d{2})(?:\s*[-/]\s*'?(\d{2,4}))?\b", t):
        y = _year(m.group(2)) if m.group(2) else _year(m.group(1))
        if m.group(2) and len(m.group(2)) == 2:
            y = (_year(m.group(1)) // 100) * 100 + int(m.group(2))
        return {"type": "annual", "end": date(y, 3, 31).isoformat()}, None, [], m.span()
    if m := re.search(r"\bquarter\s+end(?:ed|ing)?\s+(?:on\s+)?(?:\d{1,2}(?:st|nd|rd|th)?\s+)?([a-z]{3})[a-z]*\.?,?\s+(\d{4})\b", t):
        mo = MONTHS.get(m.group(1))
        if mo:
            return {"type": "quarter", "end": month_end(int(m.group(2)), mo).isoformat()}, None, [], m.span()
    if m := re.search(r"\b([a-z]{3})[a-z]*[-\s']+(\d{4}|\d{2})\s+quarter\b", t):
        mo = MONTHS.get(m.group(1))
        if mo:
            return {"type": "quarter", "end": month_end(_year(m.group(2)), mo).isoformat()}, None, [], m.span()
    if m := re.search(r"\b(?:the\s+)?(january|february|march|april|may|june|july|august|september|october|november|december|"
                      r"jan|feb|mar|apr|jun|jul|aug|sep|sept|oct|nov|dec)\s+quarter\b", t):
        return None, m.group(0), [{"month": MONTHS[m.group(1)[:3]]}], m.span()
    if m := re.search(r"\b(this|the latest|latest|the last|last|the recent|recent|the most recent|most recent|the current|current|the reported|this past)\s+quarter\b", t):
        return None, m.group(0), [], m.span()
    if m := re.search(r"\b(this|last|the latest|latest|the current|current|the last|this past)\s+(fiscal(?: year)?|financial year|year)\b", t):
        return None, m.group(0), [], m.span()
    return None, None, [], None


def _metric(text: str) -> tuple[str | None, str | None, str | None]:
    """(metric, hint, unsupported)."""
    if EPS.search(text):
        diluted, basic = re.search(r"\bdiluted\b", text, re.I), re.search(r"\bbasic\b", text, re.I)
        if diluted and not basic:
            return "eps_diluted", None, None
        if basic and not diluted:
            return "eps_basic", None, None
        return None, "eps", None
    if REVENUE.search(text):
        return "revenue", None, None
    if PBT.search(text):
        return "profit_before_tax", None, None
    if NET_PROFIT.search(text):
        return "net_profit", None, None
    unsupported = UNSUPPORTED.search(text)
    if unsupported:
        return None, None, unsupported.group(0).lower()
    if m := GENERIC_PROFIT.search(text):
        return None, "earnings" if m.group(0).lower() == "earnings" else "profit", None
    return None, None, None


def _basis_near(text: str, end: int) -> str | None:
    window = text[end:end + 60]
    y, q = YOY.search(window), QOQ.search(window)
    if y and (not q or y.start() < q.start()):
        return "yoy"
    if q:
        return "qoq"
    return None


def _direction(text: str) -> str | None:
    up, down = UP.search(text), DOWN.search(text)
    if up and (not down or up.start() < down.start()):
        return "up"
    if down:
        return "down"
    return None


def parse_claim(text: str) -> dict:
    text = (text or "").strip()
    notes: list[str] = []
    # Any NSE-listed company, in the order the claim names them.
    resolved = resolve_companies(text)
    company_options: list[dict] = []
    company_phrase = None
    count = len(resolved.companies) + len(resolved.ambiguous)
    symbol = resolved.companies[0].nse if resolved.companies else None
    first_name = resolved.companies[0].short_name if resolved.companies else None
    if not resolved.companies and resolved.ambiguous:
        directory = listings.directory()
        first = resolved.ambiguous[0]
        company_phrase = first.phrase
        company_options = [{"symbol": s, "name": directory.companies[s].name} for s in first.symbols]
    if count > 1 and first_name:
        notes.append(f"The claim names {count} companies; VeriFi checks one claim at a time and used "
                     f"{first_name}. Edit the company field to check another.")

    basis_spans: list[tuple[int, int, str]] = [(m.start(), m.end(), "yoy") for m in YOY.finditer(text)]
    basis_spans += [(m.start(), m.end(), "qoq") for m in QOQ.finditer(text)]
    masked = text
    for s, e, _ in basis_spans:
        masked = masked[:s] + " " * (e - s) + masked[e:]
    period, hint, options, pspan = parse_period(masked)

    scope = None
    if re.search(r"\bstandalone\b", text, re.I):
        scope = "standalone"
    elif re.search(r"\bconsolidated\b", text, re.I):
        scope = "consolidated"

    metric, metric_hint, unsupported = _metric(text)
    global_bases = {b for _, _, b in basis_spans}
    global_basis = next(iter(global_bases)) if len(global_bases) == 1 else None
    direction = _direction(text)

    assertions: list[dict] = []
    taken: list[tuple[int, int]] = []
    if pspan:
        taken.append(pspan)
    for m in PCT_RE.finditer(text):
        parsed = N.parse_number(m.group("num"))
        if not parsed:
            continue
        value, decimals = parsed
        if m.group("sign") in ("-", "−"):
            value = -value
        before = text[max(0, m.start() - 4):m.start()].lower()
        basis = _basis_near(text, m.end()) or global_basis
        assertions.append({"kind": "change_pct", "basis": basis, "value": str(value), "decimals": decimals, "unit": "percent",
                           "currency": None, "qualifier": _qualifier(m.group("qual")), "direction": direction,
                           "text": m.group(0).strip(), "by": "by" in before})
        taken.append(m.span())
    for m in AMT_RE.finditer(text):
        if not (m.group("cur") or m.group("unit") or m.group("curw")):
            continue
        if any(s <= m.start("num") < e for s, e in taken):
            continue
        parsed = N.parse_number(m.group("num"))
        if not parsed:
            continue
        value, decimals = parsed
        unit = N.unit_key(m.group("unit")) or "unit"
        currency = N.currency_key(m.group("cur")) or N.currency_key(m.group("curw"))
        if currency is None and unit in ("crore", "lakh", "lakh crore"):
            currency = "INR"
        before = text[max(0, m.start() - 12):m.start()].lower()
        kind = "change_abs" if re.search(r"\bby\s*$", before) else "level"
        basis = (_basis_near(text, m.end()) or global_basis) if kind == "change_abs" else None
        assertions.append({"kind": kind, "basis": basis, "value": str(value), "decimals": decimals, "unit": unit,
                           "currency": currency, "qualifier": _qualifier(m.group("qual")),
                           "direction": direction if kind == "change_abs" else None, "text": m.group(0).strip(), "by": kind == "change_abs"})
        taken.append(m.span())
    if not assertions and direction:
        assertions.append({"kind": "direction", "basis": global_basis, "value": None, "decimals": 0, "unit": None,
                           "currency": None, "qualifier": "exact", "direction": direction, "text": UP.search(text).group(0)
                           if direction == "up" else DOWN.search(text).group(0), "by": False})

    if period and period["type"] == "annual":
        for a in assertions:
            if a["kind"] in ("change_pct", "change_abs", "direction") and a["basis"] is None:
                a["basis"] = "yoy"
                a["basis_implied"] = True

    return {
        "text": text,
        "company": symbol,
        "company_phrase": company_phrase,
        "company_options": company_options,
        "metric": metric,
        "metric_hint": metric_hint,
        "metric_unsupported": unsupported,
        "period": period,
        "period_hint": hint,
        "period_options": options,
        "scope": scope,
        "assertions": assertions,
        "notes": notes,
    }
