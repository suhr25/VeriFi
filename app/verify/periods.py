"""Indian fiscal-period labels and comparison periods (April-March fiscal year)."""
from __future__ import annotations

import calendar
from datetime import date


def month_end(year: int, month: int) -> date:
    return date(year, month, calendar.monthrange(year, month)[1])


def fiscal_quarter(period_end: date) -> tuple[int, int]:
    """30 Jun 2026 -> (1, 2027): Q1 of FY27."""
    q = {6: 1, 9: 2, 12: 3, 3: 4}.get(period_end.month)
    if q is None:
        raise ValueError(f"{period_end} is not an Indian fiscal quarter end")
    fy = period_end.year if period_end.month == 3 else period_end.year + 1
    return q, fy


def quarter_end_for(q: int, fy: int) -> date:
    return {1: date(fy - 1, 6, 30), 2: date(fy - 1, 9, 30), 3: date(fy - 1, 12, 31), 4: date(fy, 3, 31)}[q]


def short_label(period_type: str, period_end: date) -> str:
    if period_type == "annual":
        return f"FY{str(period_end.year)[-2:]}"
    try:
        q, fy = fiscal_quarter(period_end)
    except ValueError:
        return f"quarter ended {period_end:%d %b %Y}"
    return f"Q{q} FY{str(fy)[-2:]}"


def long_label(period_type: str, period_end: date) -> str:
    if period_type == "annual":
        return f"FY{str(period_end.year)[-2:]} (April {period_end.year - 1} to March {period_end.year})"
    return f"{short_label(period_type, period_end)} (quarter ended {fmt_date(period_end)})"


def fmt_date(d: date) -> str:
    return f"{d.day} {d:%b %Y}"


def prior_period(period_type: str, period_end: date, basis: str) -> date | None:
    if basis == "yoy":
        return month_end(period_end.year - 1, period_end.month)
    if basis == "qoq" and period_type == "quarter":
        m, y = period_end.month - 3, period_end.year
        if m <= 0:
            m, y = m + 12, y - 1
        return month_end(y, m)
    return None


BASIS_TEXT = {"yoy": "year on year", "qoq": "quarter on quarter"}
BASIS_SHORT = {"yoy": "YoY", "qoq": "QoQ"}
