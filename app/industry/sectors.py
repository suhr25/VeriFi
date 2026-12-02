"""NSE sector dashboards, generated for every classified listed company.

The classification is NSE's own: the "Industry" column of the NIFTY Total
Market and NIFTY Microcap 250 index lists - about 750 companies, nearly all
of the market by value. Size tiers come from the NIFTY 100 / Midcap 150 /
Smallcap 250 / Microcap 250 lists. Listed companies outside these indices
have no published sector; they appear in the company directory, unclassified.

Financial Services mixes three results formats, so it is split by the format
each company actually files in (read from its stored filings): banks (RBI
format), insurers (IRDAI format), and everyone else (Ind AS lenders, AMCs,
brokers, exchanges), each with the metrics that suit it.

`python -m app.cli classify` rebuilds data/nse_sectors.json (and the copy in
sample_data/ that offline mode and tests use).
"""
from __future__ import annotations

import csv
import io
import json
import logging
import re

from app.config import BASE_DIR
from app.schemas.industry import IndustryCompanyRef, IndustryDefinition

logger = logging.getLogger(__name__)

INDEX_URL = "https://nsearchives.nseindia.com/content/indices/{}"
CLASSIFYING = ("ind_niftytotalmarket_list.csv", "ind_niftymicrocap250_list.csv")
TIERS = (("ind_nifty100list.csv", "Large cap"), ("ind_niftymidcap150list.csv", "Mid cap"),
         ("ind_niftysmallcap250list.csv", "Small cap"), ("ind_niftymicrocap250_list.csv", "Micro cap"))
CACHED = BASE_DIR / "data" / "nse_sectors.json"
BUNDLED = BASE_DIR / "sample_data" / "nse_sectors.json"

FINANCIAL = "Financial Services"
MIN_SECTOR = 3
SPLIT = {  # format -> (name, short name, profile)
    "bank": ("Banks", "Banks", "bank"),
    "insurer": ("Insurance", "Insurance", "insurer"),
    "indas": ("Financial Services (non-bank)", "Fin. services", "lender"),
}
SHORT = {
    "Automobile and Auto Components": "Auto", "Fast Moving Consumer Goods": "FMCG", "Information Technology": "IT",
    "Oil Gas & Consumable Fuels": "Oil & gas", "Media Entertainment & Publication": "Media",
    "Construction Materials": "Building mat.", "Consumer Durables": "Durables", "Consumer Services": "Consumer svcs",
    "Metals & Mining": "Metals", "Capital Goods": "Cap. goods", "Telecommunication": "Telecom",
}


def slug(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")


def build_classification(fetch, formats: dict[str, str]) -> dict:
    """{symbol: {"sector", "tier", "name"}} from the index lists. `fetch(url)`
    returns CSV text; `formats` maps symbol -> results format for the split."""
    tiers: dict[str, str] = {}
    for file, tier in TIERS:
        for row in csv.DictReader(io.StringIO(fetch(INDEX_URL.format(file)))):
            tiers.setdefault(row["Symbol"].strip(), tier)
    out: dict[str, dict] = {}
    for file in CLASSIFYING:
        for row in csv.DictReader(io.StringIO(fetch(INDEX_URL.format(file)))):
            sym = row["Symbol"].strip()
            if sym in out:
                continue
            out[sym] = {"sector": row["Industry"].strip(), "tier": tiers.get(sym, "Small cap"),
                        "name": re.sub(r"\s+(Ltd\.?|Limited)$", "", row["Company Name"].strip()),
                        "format": formats.get(sym, "indas")}
    return out


def load() -> dict:
    for path in (CACHED, BUNDLED):
        if path.exists():
            try:
                return json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError) as exc:
                logger.warning("Couldn't read %s (%s)", path, exc)
    return {}


def save(classification: dict) -> None:
    text = json.dumps(classification, indent=0, sort_keys=True, ensure_ascii=False)
    for path in (CACHED, BUNDLED):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")


def generated_industries(curated: list[IndustryDefinition]) -> list[IndustryDefinition]:
    """One dashboard per NSE sector. Companies keep the curated name and
    aliases when a hand-written sector already lists them."""
    known = {c.nse: c for ind in curated for c in ind.companies}
    groups: dict[tuple[str, str, str], list[IndustryCompanyRef]] = {}
    for sym, info in sorted(load().items()):
        sector = info["sector"]
        if sector == FINANCIAL:
            name, short, profile = SPLIT.get(info.get("format", "indas"), SPLIT["indas"])
        else:
            name, short, profile = sector, SHORT.get(sector, sector), "general"
        base = known.get(sym)
        ref = IndustryCompanyRef(
            name=base.name if base else info["name"], short_name=base.short_name if base else info["name"],
            symbol=f"{sym}.NS", nse=sym, tier=info.get("tier", "Small cap"), aliases=base.aliases if base else [],
        )
        groups.setdefault((name, short, profile), []).append(ref)
    # A sector of one or two companies is no comparison: pool those together.
    small = [k for k, refs in groups.items() if len(refs) < MIN_SECTOR and k[2] == "general"]
    if len(small) > 1:
        groups.setdefault(("Other sectors", "Other", "general"), []).extend(r for k in small for r in groups.pop(k))
    out = []
    for (name, short, profile), refs in sorted(groups.items(), key=lambda kv: -len(kv[1])):
        out.append(IndustryDefinition(
            id=f"nse-{slug(name)}", name=name, short_name=short, universe=f"NSE sector · {len(refs)} companies",
            description=(f"Every {name} company in NSE's NIFTY Total Market and Microcap 250 indices - {len(refs)} listed "
                         "companies, compared on their own quarterly filings. Sector as classified by NSE."),
            currency="INR", profile=profile, companies=refs, auto=True,
        ))
    return out
