"""Exact source rows from a stored filing's XBRL instance.

At ingestion VeriFi keeps the parsed numbers (FinancialFactORM) and the link
to the XBRL file, not the file itself. To quote a filing rather than only
link to it, this module downloads the XBRL file once, keeps the relevant
fact elements verbatim (SourceExcerptORM) along with a SHA-256 of the bytes
it read, and serves them from the database afterwards.

Only NSE archive hosts are fetched. Nothing here is generated: a row is
either the literal element text from the filing or it is absent.
"""
from __future__ import annotations

import hashlib
import html
import logging
import re
from datetime import date, datetime, timezone
from urllib.parse import urlparse

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.storage.models import DocumentORM, SourceExcerptORM, SourceFetchORM

logger = logging.getLogger("financial_research_agent.verify.sources")

# NSE serves filing XBRL from both its .com and .in archive hosts.
ALLOWED_HOSTS = {"nsearchives.nseindia.com", "archives.nseindia.com", "www.nseindia.com",
                 "nsearchives.nseindia.in", "archives.nseindia.in"}
MAX_BYTES = 8 * 1024 * 1024

METRIC_ELEMENTS: dict[str, list[str]] = {
    "revenue": ["RevenueFromOperations"],
    "net_profit": ["ProfitOrLossAttributableToOwnersOfParent", "ProfitLossForPeriod",
                   "ProfitOrLossAttributableToNonControllingInterests"],
    "profit_before_tax": ["ProfitBeforeTax"],
    "eps_basic": ["BasicEarningsLossPerShareFromContinuingAndDiscontinuedOperations",
                  "BasicEarningsLossPerShareFromContinuingOperations"],
    "eps_diluted": ["DilutedEarningsLossPerShareFromContinuingAndDiscontinuedOperations",
                    "DilutedEarningsLossPerShareFromContinuingOperations"],
}
META_ELEMENTS = ["NatureOfReportStandaloneConsolidated", "WhetherResultsAreAuditedOrUnaudited", "DateOfStartOfReportingPeriod",
                 "DateOfEndOfReportingPeriod", "Symbol", "NameOfTheCompany", "LevelOfRoundingUsedInFinancialStatements",
                 "ReportingCurrency"]
SEGMENT_ELEMENTS = ["SegmentRevenue", "DescriptionOfReportableSegment", "RevenueFromExternalCustomers",
                    "DescriptionOfGeographicalArea", "IsCompanyReportingMultisegmentOrSingleSegment"]
KEEP = {e for v in METRIC_ELEMENTS.values() for e in v} | set(META_ELEMENTS) | set(SEGMENT_ELEMENTS)

_CONTEXT_RE = re.compile(r'<xbrli:context id="([^"]+)">(.*?)</xbrli:context>', re.S)
_FACT_RE = re.compile(r"<(in-[a-z-]+):(\w+)\b([^>]*?)(?:/>|>(.*?)</\1:\2>)", re.S)


class SourceUnavailable(RuntimeError):
    pass


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _download(url: str) -> bytes:
    from curl_cffi import requests

    resp = requests.get(url, impersonate="chrome", timeout=20)
    if resp.status_code != 200:
        raise SourceUnavailable(f"the exchange archive returned HTTP {resp.status_code}")
    return resp.content


fetcher = _download  # replaced in tests


def _d(text: str | None) -> date | None:
    try:
        return date.fromisoformat(text.strip()[:10]) if text else None
    except ValueError:
        return None


def parse_contexts(xml: str) -> dict[str, dict]:
    out = {}
    for cid, body in _CONTEXT_RE.findall(xml):
        dims = [{"axis": a, "member": m.strip()} for a, m in
                re.findall(r'explicitMember dimension="([^"]+)">([^<]+)<', body)]
        dims += [{"axis": a, "member": html.unescape(m.strip()), "typed": True} for a, m in
                 re.findall(r'typedMember dimension="([^"]+)">\s*<[^>]+>([^<]*)<', body)]
        start, end = re.search(r"startDate>([^<]+)<", body), re.search(r"endDate>([^<]+)<", body)
        inst = re.search(r"instant>([^<]+)<", body)
        out[cid] = {"start": _d(start.group(1)) if start else None, "end": _d(end.group(1)) if end else None,
                    "instant": _d(inst.group(1)) if inst else None, "dimensions": dims}
    return out


def parse_rows(xml: str) -> list[dict]:
    contexts = parse_contexts(xml)
    rows = []
    for m in _FACT_RE.finditer(xml):
        element, attrs, value = m.group(2), m.group(3), m.group(4)
        if element not in KEEP or value is None:
            continue
        ctx_m = re.search(r'contextRef="([^"]+)"', attrs)
        if not ctx_m:
            continue
        ctx = contexts.get(ctx_m.group(1), {})
        unit = re.search(r'unitRef="([^"]+)"', attrs)
        dec = re.search(r'decimals="([^"]+)"', attrs)
        rows.append({
            "element": element, "context_ref": ctx_m.group(1), "period_start": ctx.get("start"), "period_end": ctx.get("end"),
            "instant": ctx.get("instant"), "dimensions": ctx.get("dimensions", []), "unit_ref": unit.group(1) if unit else None,
            "decimals": dec.group(1) if dec else None, "raw_value": value.strip(), "raw_line": m.group(0)[:2000],
        })
    return rows


def fetch_status(db: Session, document_id: str) -> SourceFetchORM | None:
    return db.get(SourceFetchORM, document_id)


def ensure_excerpts(db: Session, document: DocumentORM, *, retry_failed: bool = False) -> SourceFetchORM:
    """Downloads and stores the filing's relevant XBRL rows once. Never raises
    for network trouble - the returned status says what happened."""
    status = db.get(SourceFetchORM, document.document_id)
    if status and (status.status == "ok" or not retry_failed):
        return status
    url = document.source_url or ""
    host = urlparse(url).hostname or ""
    try:
        if urlparse(url).scheme != "https" or host not in ALLOWED_HOSTS:
            raise SourceUnavailable("the filing link is not an NSE archive URL, so VeriFi does not fetch it")
        raw = fetcher(url)
        if len(raw) > MAX_BYTES:
            raise SourceUnavailable("the filing is larger than VeriFi's 8 MB limit")
        xml = raw.decode("utf-8", errors="replace")
        rows = parse_rows(xml)
        if not rows:
            raise SourceUnavailable("the downloaded file contained no recognisable XBRL facts")
        db.execute(delete(SourceExcerptORM).where(SourceExcerptORM.document_id == document.document_id))
        for r in rows:
            db.add(SourceExcerptORM(document_id=document.document_id, **r))
        result = dict(status="ok", sha256=hashlib.sha256(raw).hexdigest(), byte_count=len(raw), error=None)
    except Exception as exc:  # noqa: BLE001 - reported to the user, never fatal
        logger.info("Source rows unavailable for %s: %s", document.document_id, exc)
        result = dict(status="failed", sha256=None, byte_count=None, error=str(exc)[:300])
    if status is None:
        status = SourceFetchORM(document_id=document.document_id, fetched_at=_now(), **result)
        db.add(status)
    else:
        for k, v in result.items():
            setattr(status, k, v)
        status.fetched_at = _now()
    db.commit()
    return status


def _row_dict(r: SourceExcerptORM) -> dict:
    return {
        "element": r.element, "context_ref": r.context_ref,
        "period_start": r.period_start.isoformat() if r.period_start else None,
        "period_end": r.period_end.isoformat() if r.period_end else None,
        "instant": r.instant.isoformat() if r.instant else None,
        "dimensions": r.dimensions or [], "unit_ref": r.unit_ref, "decimals": r.decimals,
        "raw_value": r.raw_value, "display_value": html.unescape(r.raw_value), "raw_line": r.raw_line,
    }


def metric_rows(db: Session, document_id: str, metric: str, period_start: date | None, period_end: date,
                period_type: str) -> list[dict]:
    """The undimensioned rows for one metric and period (the face-of-statement figure)."""
    elements = METRIC_ELEMENTS.get(metric, [])
    if not elements:
        return []
    rows = db.scalars(select(SourceExcerptORM).where(SourceExcerptORM.document_id == document_id,
                                                     SourceExcerptORM.element.in_(elements))).all()
    lo, hi = (80, 100) if period_type == "quarter" else (355, 370)
    out = []
    for r in rows:
        if r.dimensions or r.period_end != period_end or r.period_start is None:
            continue
        days = (r.period_end - r.period_start).days
        if lo <= days <= hi and (period_start is None or period_type == "annual" or r.period_start == period_start):
            out.append(_row_dict(r))
    out.sort(key=lambda d: elements.index(d["element"]))
    return out


def meta_rows(db: Session, document_id: str) -> list[dict]:
    rows = db.scalars(select(SourceExcerptORM).where(SourceExcerptORM.document_id == document_id,
                                                     SourceExcerptORM.element.in_(META_ELEMENTS))).all()
    return [_row_dict(r) for r in rows if not r.dimensions]


def segment_rows(db: Session, document_id: str) -> list[dict]:
    rows = db.scalars(select(SourceExcerptORM).where(SourceExcerptORM.document_id == document_id,
                                                     SourceExcerptORM.element.in_(SEGMENT_ELEMENTS))).all()
    return [_row_dict(r) for r in rows]


def evidence_for(db: Session, document_id: str, metric: str, period_start: date | None, period_end: date,
                 period_type: str, *, fetch: bool) -> dict:
    """Evidence block for one stored fact: exact rows when available, otherwise
    an accurately labelled document-level link."""
    doc = db.get(DocumentORM, document_id)
    if doc is None:
        return {"kind": "missing", "rows": [], "meta": [], "message": "The filing record is no longer stored."}
    status = ensure_excerpts(db, doc, retry_failed=True) if fetch else db.get(SourceFetchORM, document_id)
    if status is None:
        return {"kind": "document_link", "rows": [], "meta": [], "url": doc.source_url,
                "message": "Document-level link to the XBRL filing. Exact rows have not been fetched yet."}
    if status.status != "ok":
        return {"kind": "document_link", "rows": [], "meta": [], "url": doc.source_url,
                "message": f"Document-level link only: exact rows could not be read ({status.error})."}
    rows = metric_rows(db, document_id, metric, period_start, period_end, period_type)
    return {
        "kind": "exact_rows" if rows else "document_link", "rows": rows, "meta": meta_rows(db, document_id), "url": doc.source_url,
        "sha256": status.sha256, "fetched_at": status.fetched_at.isoformat(),
        "message": "Exact XBRL fact rows, quoted verbatim from the filing." if rows else
                   "The filing was read but no matching fact row was found for this metric and period; only the document link is shown.",
    }
