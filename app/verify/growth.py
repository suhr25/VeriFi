"""Growth Breakdown: which reported segments drove a company's revenue change.

Uses the SegmentRevenue facts each company tags in its quarterly XBRL filing
(ReportableSegmentsAxis), matched across the two periods by the segment's own
description. Contribution of a segment, in percentage points, is
(segment now - segment before) / total revenue before x 100. The residual is
total growth minus the sum of segment contributions - inter-segment
eliminations, unallocated items and any segment that can't be matched.
"""
from __future__ import annotations

import html
import re
from datetime import date
from decimal import Decimal
from difflib import SequenceMatcher

from sqlalchemy.orm import Session

from app.storage.models import DocumentORM
from app.verify import numbers as N
from app.verify import sources
from app.verify.facts import FactBook, company as find_company
from app.verify.periods import BASIS_TEXT, long_label, prior_period, short_label

SEGMENT_AXIS = "in-capmkt:ReportableSegmentsAxis"


def _segments(db: Session, document_id: str, period_end: date) -> tuple[dict, Decimal | None, dict | None, list[dict]]:
    rows = sources.segment_rows(db, document_id)
    quarter = [r for r in rows if r["period_end"] == period_end.isoformat() and r["period_start"]
               and 80 <= (date.fromisoformat(r["period_end"]) - date.fromisoformat(r["period_start"])).days <= 100]
    desc = {r["context_ref"]: r["display_value"] for r in quarter if r["element"] == "DescriptionOfReportableSegment"}
    segs: dict[str, dict] = {}
    total, total_row = None, None
    for r in quarter:
        if r["element"] != "SegmentRevenue":
            continue
        if not r["dimensions"]:
            total, total_row = Decimal(r["raw_value"]), r
            continue
        if len(r["dimensions"]) == 1 and r["dimensions"][0]["axis"] == SEGMENT_AXIS:
            name = desc.get(r["context_ref"]) or r["dimensions"][0]["member"].split(":")[-1]
            segs[" ".join(name.lower().split())] = {"name": html.unescape(name), "value": Decimal(r["raw_value"]), "row": r,
                                                    "description_row": next((x for x in quarter if x["element"] == "DescriptionOfReportableSegment"
                                                                             and x["context_ref"] == r["context_ref"]), None)}
    geo = [r for r in rows if any("geograph" in d["axis"].lower() for d in r["dimensions"])]
    return segs, total, total_row, geo


def _key(name: str) -> str:
    """Spelling-insensitive form: letters and digits only ("Hi-Tech" == "Hi Tech")."""
    return re.sub(r"[^a-z0-9]", "", name.lower())


def match_segments(now: list[str], before: list[str], cutoff: float = 0.85) -> dict[str, str]:
    """Pair each current segment with the prior one it continues.

    Exact names first, then the same name ignoring punctuation and spacing, then
    near-identical spellings ("Fiancial Services" / "Financial Services",
    "Retails" / "Retail") - best pairs first, each segment used once.
    """
    pairs = {k: k for k in now if k in before}
    left = [k for k in now if k not in pairs]
    right = [k for k in before if k not in pairs.values()]
    scored = sorted(((SequenceMatcher(None, _key(a), _key(b)).ratio(), a, b) for a in left for b in right), reverse=True)
    for score, a, b in scored:
        if score >= cutoff and a not in pairs and b not in pairs.values():
            pairs[a] = b
    return pairs


def breakdown(db: Session, symbol: str, period_end: str | None, basis: str) -> dict:
    ref = find_company(symbol)
    if ref is None:
        return {"available": False, "message": "Pick a company VeriFi tracks."}
    if basis not in ("yoy", "qoq"):
        return {"available": False, "message": "Pick YoY or QoQ."}
    book = FactBook(db, ref.nse)
    end = date.fromisoformat(period_end) if period_end else book.latest("quarter")
    if end is None:
        return {"available": False, "message": f"VeriFi holds no filings for {ref.short_name}."}
    pe = prior_period("quarter", end, basis)
    cur, prior = book.get("revenue", "quarter", end), book.get("revenue", "quarter", pe)
    head = {"company": ref.name, "symbol": ref.nse, "period": long_label("quarter", end), "prior_period": long_label("quarter", pe),
            "basis": basis, "basis_text": BASIS_TEXT[basis]}
    if cur is None or prior is None:
        missing = short_label("quarter", end if cur is None else pe)
        return {**head, "available": False, "message": f"VeriFi doesn't hold {ref.short_name}'s filing for {missing}, so a "
                                                       f"{BASIS_TEXT[basis]} breakdown can't be built."}
    docs = []
    for f in (cur, prior):
        doc = db.get(DocumentORM, f.document_id)
        status = sources.ensure_excerpts(db, doc, retry_failed=True)
        docs.append({"document_id": f.document_id, "url": doc.source_url, "period": long_label("quarter", f.period_end),
                     "filed_at": f.filed_at.isoformat() if f.filed_at else None, "fetch_status": status.status,
                     "sha256": status.sha256, "error": status.error})
    if any(d["fetch_status"] != "ok" for d in docs):
        return {**head, "available": False, "documents": docs,
                "message": "VeriFi couldn't read the segment rows from both filings: " +
                           "; ".join(f"{d['period']}: {d['error']}" for d in docs if d["fetch_status"] != "ok")}
    s_now, t_now, t_now_row, geo_now = _segments(db, cur.document_id, end)
    s_then, t_then, t_then_row, geo_then = _segments(db, prior.document_id, pe)
    if not s_now or not s_then:
        return {**head, "available": False, "documents": docs,
                "message": "At least one of the two filings tags no segment revenue for the quarter (single-segment company or "
                           "the breakdown isn't tagged), so contributions can't be computed."}
    total_now = t_now if t_now is not None else cur.value
    total_then = t_then if t_then is not None else prior.value
    if total_then <= 0:
        return {**head, "available": False, "documents": docs, "message": "Prior-period revenue is zero or negative."}
    pairs = match_segments(list(s_now), list(s_then))
    matched = sorted(pairs, key=lambda k: -s_now[k]["value"])
    only_now = sorted(set(s_now) - set(pairs))
    only_then = sorted(set(s_then) - set(pairs.values()))
    components = []
    total_contrib = Decimal(0)
    for k in matched:
        a, b = s_now[k], s_then[pairs[k]]
        delta = a["value"] - b["value"]
        contrib = N.divide(delta, total_then) * 100
        total_contrib += contrib
        components.append({
            "segment": a["name"], "now": N.plain(a["value"]), "before": N.plain(b["value"]),
            "now_display": N.fmt_crore(a["value"]), "before_display": N.fmt_crore(b["value"]),
            "change_display": ("+" if delta >= 0 else "-") + N.fmt_crore(abs(delta)),
            "segment_growth": N.fmt_pct(N.pct_change(a["value"], b["value"]), 1) if b["value"] > 0 else "n/a",
            "contribution_pp": N.plain(N.round_half_up(contrib, 2)),
            "before_name": b["name"] if _key(b["name"]) != _key(a["name"]) else None,
            "share_now": N.plain(N.round_half_up(N.divide(a["value"], total_now) * 100, 1)) if total_now > 0 else None,
            "rows": {"now": a["row"]["raw_line"], "before": b["row"]["raw_line"],
                     "now_label": a["description_row"]["raw_line"] if a["description_row"] else None,
                     "before_label": b["description_row"]["raw_line"] if b["description_row"] else None},
        })
    growth = N.pct_change(total_now, total_then)
    residual = growth - total_contrib
    gaps = []
    renamed = [f"{s_then[pairs[k]]['name']} → {s_now[k]['name']}" for k in matched if _key(s_then[pairs[k]]["name"]) != _key(s_now[k]["name"])]
    if renamed:
        gaps.append("Matched across a spelling or naming change between the filings: " + "; ".join(renamed) + ".")
    if only_now or only_then:
        gaps.append("Segments don't line up across the two filings (a resegmentation or renamed segment). Unmatched now: "
                    f"{', '.join(s_now[k]['name'] for k in only_now) or 'none'}; unmatched before: "
                    f"{', '.join(s_then[k]['name'] for k in only_then) or 'none'}. Their change sits in the residual.")
    seg_sum_now = sum(v["value"] for v in s_now.values())
    if seg_sum_now != total_now:
        gaps.append(f"Segments add up to {N.fmt_crore(seg_sum_now)} against total revenue of {N.fmt_crore(total_now)} this period; "
                    "the difference (eliminations or unallocated revenue) is part of the residual.")
    if not geo_now:
        gaps.append("These filings don't tag a geographic revenue breakdown in XBRL, so no geography view is shown.")
    return {
        **head, "available": True, "documents": docs,
        "total": {"now_display": N.fmt_crore(total_now), "before_display": N.fmt_crore(total_then), "growth_display": N.fmt_pct(growth, 2),
                  "growth_pct": N.plain(N.round_half_up(growth, 2)),
                  "now_row": t_now_row["raw_line"] if t_now_row else None, "before_row": t_then_row["raw_line"] if t_then_row else None},
        "components": components,
        "residual_pp": N.plain(N.round_half_up(residual, 2)),
        "formula": "Contribution (pp) = (segment now − segment before) ÷ total revenue before × 100; residual = total growth − Σ contributions",
        "gaps": gaps,
    }
