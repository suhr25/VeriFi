from __future__ import annotations

import json
import re
from functools import lru_cache

from app.config import BASE_DIR
from app.schemas.industry import IndustryCompanyRef, IndustryDefinition, IndustrySummary

INDUSTRIES_PATH = BASE_DIR / "sample_data" / "industries.json"


@lru_cache
def _curated() -> tuple[IndustryDefinition, ...]:
    """The hand-picked sectors in sample_data/industries.json."""
    with open(INDUSTRIES_PATH, encoding="utf-8") as f:
        raw = json.load(f)
    return tuple(IndustryDefinition.model_validate(item) for item in raw["industries"])


@lru_cache
def _load() -> tuple[IndustryDefinition, ...]:
    """Hand-picked sectors first, then one per NSE sector (app/industry/sectors.py)."""
    from app.industry.sectors import generated_industries

    curated = _curated()
    return curated + tuple(generated_industries(list(curated)))


def reload() -> None:
    """Re-read both sources, e.g. after `python -m app.cli classify`."""
    _curated.cache_clear()
    _load.cache_clear()


def list_industries() -> list[IndustrySummary]:
    return [summarize(ind) for ind in _load()]


def get_industry(industry_id: str) -> IndustryDefinition | None:
    return next((ind for ind in _load() if ind.id == industry_id), None)


def summarize(industry: IndustryDefinition) -> IndustrySummary:
    return IndustrySummary(
        id=industry.id,
        name=industry.name,
        short_name=industry.short_name,
        universe=industry.universe,
        description=industry.description,
        company_count=len(industry.companies),
        profile=industry.profile,
        auto=industry.auto,
    )


def industry_for_company(symbol: str) -> IndustryDefinition | None:
    return next((ind for ind in _load() if any(c.nse == symbol for c in ind.companies)), None)


def find_universe_company(text: str) -> IndustryCompanyRef | None:
    needle = text.strip().lower()
    if not needle:
        return None
    for industry in _load():
        for company in industry.companies:
            keys = {company.nse.lower(), company.symbol.lower(), company.name.lower(), *company.aliases}
            if needle in keys:
                return company
    return None


def find_universe_mentions(text: str) -> list[IndustryCompanyRef]:
    # Longest names claim their words first, so a shorter name inside a longer
    # one ("bank of india" in "state bank of india", "mahindra" in "tech
    # mahindra") is not counted as a second company.
    keyed = [
        (key, company)
        for industry in _curated()  # free text: hand-picked names and aliases only
        for company in industry.companies
        for key in {company.name.lower(), company.nse.lower(), *(a.lower() for a in company.aliases)}
    ]
    keyed.sort(key=lambda item: len(item[0]), reverse=True)
    claimed: list[tuple[int, int]] = []
    hits: list[tuple[int, IndustryCompanyRef]] = []
    for key, company in keyed:
        for match in re.finditer(rf"(?<!\w){re.escape(key)}(?!\w)", text, re.IGNORECASE):
            start, end = match.span()
            if any(start < e and s < end for s, e in claimed):
                continue
            claimed.append((start, end))
            hits.append((start, company))
    hits.sort(key=lambda item: item[0])
    seen: set[str] = set()
    ordered = []
    for _, company in hits:
        if company.symbol not in seen:
            seen.add(company.symbol)
            ordered.append(company)
    return ordered


def nse_industry_for_company(symbol: str) -> IndustryDefinition | None:
    """The NSE-sector dashboard holding a company - the one the sidebar shows;
    hand-picked sectors only when NSE classifies none."""
    return next((ind for ind in _load() if ind.auto and any(c.nse == symbol for c in ind.companies)), None) or industry_for_company(symbol)
