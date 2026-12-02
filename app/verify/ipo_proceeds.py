"""IPO Proceeds Tracker: planned uses vs later utilisation disclosures.

Planned uses come from the IPO record VeriFi already stores (seeded from the
offer-document summary in scripts/seed_ipo.py). VeriFi doesn't store any
post-listing utilisation disclosure (monitoring agency report or the
Regulation 32 statement of deviation) yet, so spent and reallocated amounts
are reported as unavailable rather than estimated.
"""
from __future__ import annotations

import re
from decimal import Decimal

from sqlalchemy.orm import Session

from app.storage.models import IpoORM

AMOUNT = re.compile(r"^~?\s*₹\s*([\d,]+(?:\.\d+)?)\s*Cr$", re.I)


def tracker(db: Session, ipo_id: str) -> dict | None:
    ipo = db.get(IpoORM, ipo_id)
    if ipo is None:
        return None
    payload = ipo.payload or {}
    objects = payload.get("objects_of_issue") or []
    items = []
    for o in objects:
        raw = str(o.get("amount", ""))
        m = AMOUNT.match(raw.strip())
        approx = raw.strip().startswith("~")
        items.append({
            "use": o.get("use"),
            "planned_text": raw,
            "planned_cr": m.group(1).replace(",", "") if m else None,
            "planned_status": ("approximate" if approx else "stated") if m else "not quantified",
            "spent": {"status": "unavailable", "text": "Unavailable - no utilisation disclosure stored"},
            "reallocated": {"status": "unavailable", "text": "Unavailable - no utilisation disclosure stored"},
        })
    quantified = [Decimal(i["planned_cr"]) for i in items if i["planned_cr"]]
    return {
        "ipo_id": ipo.ipo_id, "company": ipo.company_name, "symbol": ipo.symbol,
        "listing_date": ipo.listing_date.isoformat() if ipo.listing_date else None,
        "fresh_issue_cr": str(ipo.fresh_issue_cr) if ipo.fresh_issue_cr is not None else None,
        "items": items,
        "quantified_total_cr": str(sum(quantified)) if quantified else None,
        "planned_source": "VeriFi's stored IPO report, summarising the company's offer document (DRHP/RHP). The amounts were "
                          "not re-verified against the RHP itself.",
        "utilisation_source": None,
        "limitations": [
            "No post-listing utilisation disclosure (monitoring agency report or Regulation 32 statement of deviation) is stored "
            "in VeriFi, so spent and reallocated amounts are shown as unavailable.",
            "Items described in the offer document without a number (for example 'remaining amount') are shown as not quantified.",
        ],
    }
