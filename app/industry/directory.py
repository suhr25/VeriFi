"""The company directory: every NSE-listed company with its headline figures
from stored filings, and one company's full detail on request.

Building the directory reads every stored filing, so it is cached for a few
minutes and rebuilt in the background when stale.
"""
from __future__ import annotations

import logging
import threading
import time

from pydantic import BaseModel

from app.datastore import store, sync
from app.industry import analytics, listings
from app.industry.companies import profile_for, ref_for
from app.industry.universe import _load, find_universe_company, industry_for_company
from app.schemas.industry import CompanyMetrics, IndustrySummary
from app.storage.database import get_session

logger = logging.getLogger(__name__)

TTL_SECONDS = 600.0


class DirectoryRow(BaseModel):
    symbol: str
    name: str
    sector_id: str | None = None
    sector: str | None = None
    tier: str | None = None
    profile: str = "general"
    available: bool = False
    latest_quarter: str | None = None
    ttm_quarters: list[str] = []  # quarter ends summed into the TTM figures, newest first
    yoy_compared_with: str | None = None  # quarter end the YoY growth figures compare with
    basis: str | None = None
    revenue_ttm: float | None = None
    net_income_ttm: float | None = None
    revenue_growth_yoy: float | None = None
    earnings_growth_yoy: float | None = None
    profit_margin: float | None = None
    verification_status: str = "unavailable"


class Directory(BaseModel):
    companies: list[DirectoryRow]
    total: int
    with_results: int
    sectors: int
    built_seconds: float


class CompanyDetail(BaseModel):
    company: CompanyMetrics
    sector: IndustrySummary | None = None
    warnings: list[str] = []


_lock = threading.Lock()
_build_lock = threading.Lock()
_cache: tuple[float, Directory] | None = None
_building = False


def _sector_of() -> dict[str, tuple[str, str]]:
    """symbol -> (sector id, sector name): the NSE sector when classified,
    else a hand-picked sector."""
    out: dict[str, tuple[str, str]] = {}
    industries = _load()
    for ind in sorted(industries, key=lambda i: not i.auto):  # NSE sectors win; they cover more peers
        for c in ind.companies:
            out.setdefault(c.nse, (ind.id, ind.name))
    return out


def _build() -> Directory:
    started = time.perf_counter()
    listed = listings.directory().companies
    sectors = _sector_of()
    tiers = {c.nse: c.tier for ind in _load() for c in ind.companies}
    symbols = sorted(listed)
    ids = {s: store.company_id_for(s) for s in symbols}
    db = get_session()
    try:
        filings = store.load_filings_many(db, list(ids.values()), limit=8)
    finally:
        db.close()
    rows = []
    for sym in symbols:
        fs = filings.get(ids[sym]) or []
        sector = sectors.get(sym)
        row = DirectoryRow(symbol=sym, name=listed[sym].name, sector_id=sector[0] if sector else None,
                           sector=sector[1] if sector else None, tier=tiers.get(sym))
        if fs:
            ref = find_universe_company(sym) or listed[sym].ref()
            m = analytics.build_company_metrics(ref, fs, profile_for(ref, fs))
            row = row.model_copy(update={
                "name": ref.name, "profile": m.profile, "available": m.available, "latest_quarter": m.latest_quarter,
                "ttm_quarters": m.ttm_quarters, "yoy_compared_with": m.yoy_compared_with, "basis": m.basis,
                "revenue_ttm": m.revenue_ttm, "net_income_ttm": m.net_income_ttm, "revenue_growth_yoy": m.revenue_growth_yoy,
                "earnings_growth_yoy": m.earnings_growth_yoy, "profit_margin": m.profit_margin,
                "verification_status": m.verification_status,
            })
        rows.append(row)
    return Directory(companies=rows, total=len(rows), with_results=sum(r.available for r in rows),
                     sectors=sum(1 for i in _load() if i.auto), built_seconds=round(time.perf_counter() - started, 2))


def _rebuild_in_background() -> None:
    global _building, _cache
    try:
        built = _build()
        with _lock:
            _cache = (time.monotonic(), built)
    except Exception:  # noqa: BLE001 - keep serving the previous directory
        logger.exception("Company directory rebuild failed")
    finally:
        _building = False


def get_directory() -> Directory:
    """The cached directory; rebuilt in the background once it's stale."""
    global _cache, _building
    with _lock:
        hit = _cache
        stale = hit is None or time.monotonic() - hit[0] > TTL_SECONDS
        start_bg = hit is not None and stale and not _building
        if start_bg:
            _building = True
    if hit is None:
        # One build at a time: a request arriving while the startup warm-up
        # builds waits for that build instead of starting a second one.
        with _build_lock:
            with _lock:
                if _cache is not None:
                    return _cache[1]
            built = _build()
            with _lock:
                _cache = (time.monotonic(), built)
            return built
    if start_bg:
        threading.Thread(target=_rebuild_in_background, name="directory-build", daemon=True).start()
    return hit[1]


def invalidate() -> None:
    global _cache
    with _lock:
        _cache = None


def company_detail(symbol: str) -> CompanyDetail | None:
    """One listed company, its filings fetched on demand when VeriFi holds none
    (or they're stale and no dashboard keeps them fresh)."""
    from app.industry.universe import summarize

    ref = ref_for(symbol)
    if ref is None:
        return None
    home = industry_for_company(ref.nse)
    missing, stale = sync.freshness([ref])
    todo = missing + ([] if home and not home.auto else stale)
    warnings = sync.refresh(todo, home.id if home else None) if todo else []
    db = get_session()
    try:
        fs = store.load_filings(db, store.company_id_for(ref.nse), limit=8)
    finally:
        db.close()
    sector = _sector_of().get(ref.nse)
    sector_ind = next((i for i in _load() if sector and i.id == sector[0]), None)
    metrics = analytics.build_company_metrics(ref, fs, profile_for(ref, fs))
    return CompanyDetail(company=metrics, sector=summarize(sector_ind) if sector_ind else None, warnings=warnings)
