from __future__ import annotations

import logging
import threading
import time

from sqlalchemy import select

from app.config import get_settings
from app.datastore import store, sync
from app.industry import analytics
from app.industry.universe import get_industry, industry_for_company, summarize
from app.schemas.industry import IndustryDefinition, IndustrySnapshot
from app.storage.database import get_session
from app.storage.models import CompanyORM

logger = logging.getLogger("financial_research_agent.industry.service")


def build_snapshot(industry: IndustryDefinition, mode: str = "live") -> IndustrySnapshot:
    started = time.perf_counter()
    ids = [store.company_id_for(ref.nse) for ref in industry.companies]
    db = get_session()
    try:
        filings = store.load_filings_many(db, ids)
        synced = [s for s in db.scalars(select(CompanyORM.last_synced_at).where(CompanyORM.company_id.in_(ids))) if s]
    finally:
        db.close()
    companies = [analytics.build_company_metrics(ref, filings[cid], industry.profile) for ref, cid in zip(industry.companies, ids)]

    available = [c for c in companies if c.available]
    concentration = analytics.compute_revenue_share(available)
    aggregates = analytics.compute_aggregates(available)
    return IndustrySnapshot(
        industry=summarize(industry),
        mode=mode,
        currency=industry.currency,
        fetch_seconds=round(time.perf_counter() - started, 3),
        synced_at=min(synced) if synced else None,
        companies=companies,
        aggregates=aggregates,
        concentration=concentration,
        insights=analytics.build_insights(available, aggregates, concentration, industry.profile),
        warnings=[f"{c.name}: {c.error}" for c in companies if not c.available],
    )


SNAPSHOT_TTL_SECONDS = 30.0


def _refresh_home(refs) -> list[str]:
    """Fetches filings, keeping each company filed under its home sector (the
    hand-picked one when it has one) whichever dashboard asked."""
    groups: dict[str | None, list] = {}
    for ref in refs:
        home = industry_for_company(ref.nse)
        groups.setdefault(home.id if home else None, []).append(ref)
    return [w for industry_id, group in groups.items() for w in sync.refresh(group, industry_id)]


class IndustryService:
    _refreshing: set[str] = set()
    _guard = threading.Lock()
    # industry_id -> (monotonic time, snapshot, stale). Building a snapshot
    # reads every filing and fact for the industry, so repeated page loads
    # (and the login page's public overview) reuse one for a short while.
    _cache: dict[str, tuple[float, IndustrySnapshot, bool]] = {}

    def __init__(self):
        self.settings = get_settings()

    @property
    def mode(self) -> str:
        return "demo" if self.settings.effective_demo_mode else "live"

    def get_snapshot(self, industry_id: str, force_refresh: bool = False) -> IndustrySnapshot | None:
        industry = get_industry(industry_id)
        if industry is None:
            return None

        if not force_refresh:
            with self._guard:
                hit = self._cache.get(industry_id)
            if hit and time.monotonic() - hit[0] < SNAPSHOT_TTL_SECONDS:
                return hit[1].model_copy(update={"stale": hit[2], "refreshing": industry_id in self._refreshing})

        warnings: list[str] = []
        stale: list = []
        if force_refresh:
            warnings += _refresh_home(industry.companies)
        else:
            missing, stale = sync.freshness(industry.companies)
            if missing and len(missing) < len(industry.companies):
                # Some companies are already stored: show those now and fetch
                # the rest in the background (the client polls while
                # refreshing) instead of holding the page on the exchange.
                self.refresh_in_background(industry_id, missing)
            elif missing:
                warnings += _refresh_home(missing)
            if self.settings.effective_demo_mode:
                stale = []
            if stale:
                self.refresh_in_background(industry_id, stale)

        snap = build_snapshot(industry, mode=self.mode)
        snap = snap.model_copy(update={"warnings": [*snap.warnings, *warnings]})
        if not warnings:
            with self._guard:
                self._cache[industry_id] = (time.monotonic(), snap, bool(stale))
        return snap.model_copy(update={"stale": bool(stale), "refreshing": industry_id in self._refreshing})

    def refresh_in_background(self, industry_id: str, refs=None) -> None:
        industry = get_industry(industry_id)
        if industry is None:
            return
        with self._guard:
            if industry_id in self._refreshing:
                return
            self._refreshing.add(industry_id)

        def _worker():
            try:
                todo = refs
                if todo is None:
                    missing, stale = sync.freshness(industry.companies)
                    todo = missing + ([] if self.settings.effective_demo_mode else stale)
                if todo:
                    _refresh_home(todo)
                    with self._guard:
                        self._cache.pop(industry_id, None)
            except Exception:  # noqa: BLE001
                logger.exception("Background refresh failed for industry=%s", industry_id)
            finally:
                with self._guard:
                    self._refreshing.discard(industry_id)

        threading.Thread(target=_worker, daemon=True, name=f"industry-sync-{industry_id}").start()
