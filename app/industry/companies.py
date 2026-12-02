"""One way to find companies in text, for every feature that answers about
companies (instant answers, the chatbot, Verify).

Hand-picked sector companies match first, by their curated names and
aliases; any other NSE-listed company then matches through the exchange
directory (app/industry/listings.py), which asks rather than guesses when a
name is shared ("Reliance").
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from app.industry import listings
from app.industry.universe import _curated, find_universe_company, industry_for_company
from app.schemas.industry import IndustryCompanyRef


@dataclass
class Resolved:
    companies: list[IndustryCompanyRef] = field(default_factory=list)
    ambiguous: list[listings.Mention] = field(default_factory=list)


def ref_for(symbol_or_name: str | None) -> IndustryCompanyRef | None:
    """A company by NSE symbol or name: the curated entry when one exists."""
    if not symbol_or_name:
        return None
    tracked = find_universe_company(symbol_or_name)
    if tracked:
        return tracked
    listed = listings.lookup(symbol_or_name)
    if listed is None:
        return None
    return find_universe_company(listed.symbol) or listed.ref()


def _curated_spans(text: str) -> list[tuple[int, int, IndustryCompanyRef]]:
    keyed = sorted(((k, c) for ind in _curated() for c in ind.companies
                    for k in {c.name.lower(), c.nse.lower(), *(a.lower() for a in c.aliases)}), key=lambda kc: -len(kc[0]))
    spans: list[tuple[int, int, IndustryCompanyRef]] = []
    for key, company in keyed:
        for m in re.finditer(rf"(?<!\w){re.escape(key)}(?!\w)", text, re.IGNORECASE):
            if not any(m.start() < e and s < m.end() for s, e, _ in spans):
                spans.append((m.start(), m.end(), company))
    return spans


def resolve(text: str) -> Resolved:
    """Companies named in text, in the order they appear, plus names that fit
    several listed companies (to ask about)."""
    spans = _curated_spans(text)
    hits: list[tuple[int, IndustryCompanyRef | listings.Mention]] = [(s, c) for s, _, c in spans]
    for m in listings.find_mentions(text):
        if any(m.start < e and s < m.end for s, e, _ in spans):
            continue
        hits.append((m.start, m))
    out = Resolved()
    seen: set[str] = set()
    for _, hit in sorted(hits, key=lambda h: h[0]):
        if isinstance(hit, listings.Mention):
            if hit.ambiguous:
                if not seen.intersection(hit.symbols):
                    out.ambiguous.append(hit)
                continue
            hit = ref_for(hit.symbols[0])
            if hit is None:
                continue
        if hit.nse not in seen:
            seen.add(hit.nse)
            out.companies.append(hit)
    return out


def profile_for(ref: IndustryCompanyRef, filings: list | None = None) -> str:
    """The metric set a company is measured on: its sector's, else the one
    its filings' format implies (a bank files in RBI format, an insurer in
    IRDAI format)."""
    home = industry_for_company(ref.nse)
    if home and home.profile != "general":
        return home.profile
    fmt = next((f.format for f in (filings or []) if getattr(f, "revenue", None) is not None), None)
    if fmt in ("bank", "insurer"):
        return fmt
    return home.profile if home else "general"
