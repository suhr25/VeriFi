"""HTTP API and pages for Verify with VeriFi.

Protected (session required, mounted under /api with require_session):
    /api/verify/*            claim checks, evidence, receipts, sheet audit,
                             growth breakdown, IPO proceeds
Public:
    /api/public/receipts/{id}  a published receipt (explicitly shared)
    /verify, /r/{id}           the HTML pages (static; data comes from the APIs)

Claim text is never logged and checks are not stored.
"""
from __future__ import annotations

import logging
from typing import Any

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.auth.routes import db_session, require_session
from app.auth.service import Principal
from app.config import BASE_DIR
from app.verify import engine, growth, ipo_proceeds, receipts, sheet, sources
from app.verify.facts import FactBook, METRICS, company as find_company, universe
from app.verify.parser import parse_claim
from app.verify.periods import long_label

logger = logging.getLogger("financial_research_agent.verify")

router = APIRouter(prefix="/verify", tags=["verify"])
public_router = APIRouter(tags=["verify-public"])
pages_router = APIRouter(include_in_schema=False)
WEB_DIR = BASE_DIR / "app" / "web" / "verify"
MAX_TEXT = 1000

DEMO_CLAIM = "Infosys's profit grew 12% this quarter."


class ParseRequest(BaseModel):
    text: str = Field(max_length=MAX_TEXT)


class CheckRequest(BaseModel):
    text: str = Field(default="", max_length=MAX_TEXT)
    spec: dict[str, Any] | None = None
    fetch_sources: bool = False


class PublishRequest(BaseModel):
    text: str = Field(max_length=MAX_TEXT)
    spec: dict[str, Any]
    source_url: str | None = Field(default=None, max_length=2000)
    include_source_url: bool = False
    confirm_public: bool = False



def _user(principal: Principal) -> str:
    if principal.kind != "user" or not principal.user_id:
        raise HTTPException(status_code=403, detail="Sign in with an account to save private work. Guest sessions can still check claims.")
    return principal.user_id


def _ensure_filings(spec: dict) -> list[str]:
    """Database-first, like the answer path. A sector-dashboard company is
    fetched only when VeriFi holds none of its filings (the dashboards keep
    them fresh). Any other NSE-listed company is fetched on demand the first
    time it's checked, and again once its stored filings go stale."""
    from app.datastore import sync
    from app.industry.universe import find_universe_company, industry_for_company

    ref = find_company(spec.get("company"))
    if ref is None:
        return []
    missing, stale = sync.freshness([ref])
    tracked = find_universe_company(ref.nse) is not None
    todo = missing if tracked else missing + stale
    if not todo:
        return []
    industry = industry_for_company(ref.nse) if tracked else None
    return sync.refresh(todo, industry.id if industry else None)


def _company_info(db: Session, symbol: str | None) -> dict | None:
    """The periods VeriFi holds for the claim's company, for the fields panel."""
    ref = find_company(symbol)
    if ref is None:
        return None
    book = FactBook(db, ref.nse)
    return {"symbol": ref.nse, "name": ref.name, "short_name": ref.short_name,
            "quarters": [{"end": d.isoformat(), "label": long_label("quarter", d)} for d in book.periods("quarter")],
            "years": [{"end": d.isoformat(), "label": long_label("annual", d)} for d in book.periods("annual")]}


# ---- claims -----------------------------------------------------------------
@router.get("/companies")
def companies(db: Session = Depends(db_session)):
    out = []
    for c in universe():
        book = FactBook(db, c.nse)
        out.append({"symbol": c.nse, "name": c.name, "short_name": c.short_name,
                    "quarters": [{"end": d.isoformat(), "label": long_label("quarter", d)} for d in book.periods("quarter")],
                    "years": [{"end": d.isoformat(), "label": long_label("annual", d)} for d in book.periods("annual")]})
    return {"companies": out, "metrics": [{"key": k, "label": v["label"], "unit": v["unit"], "annual": v["annual"]} for k, v in METRICS.items()]}


@router.post("/parse")
def parse(req: ParseRequest):
    return parse_claim(req.text)


@router.post("/check")
def check(req: CheckRequest, db: Session = Depends(db_session)):
    spec = req.spec or parse_claim(req.text)
    warnings = _ensure_filings(spec)
    result = engine.check(db, spec, fetch_sources=req.fetch_sources)
    result["warnings"] = warnings
    result["company_info"] = _company_info(db, (result.get("spec") or {}).get("company"))
    return result


@router.get("/listed")
def listed():
    """Every NSE-listed company (symbol and name), for the company field."""
    from app.industry import listings

    return {"companies": [{"symbol": c.symbol, "name": c.name} for c in sorted(listings.directory().companies.values(), key=lambda c: c.name)]}


@router.get("/evidence/{document_id}")
def evidence(document_id: str, metric: str, period_type: str = "quarter", period_end: str = "", period_start: str = "",
             db: Session = Depends(db_session)):
    from datetime import date

    if metric not in METRICS:
        raise HTTPException(status_code=400, detail="Unknown metric.")
    try:
        pe = date.fromisoformat(period_end)
        ps = date.fromisoformat(period_start) if period_start else None
    except ValueError:
        raise HTTPException(status_code=400, detail="Bad period.")
    return sources.evidence_for(db, document_id, metric, ps, pe, period_type, fetch=True)


@router.get("/demo")
def demo():
    return {
        "label": "Worked example from a real filing",
        "claim": DEMO_CLAIM,
        "walkthrough": [
            "Submit the claim. VeriFi asks which profit and which quarter - \"profit\" and \"this quarter\" are ambiguous.",
            "Pick net profit and Q1 FY27 (quarter ended 30 Jun 2026). The claim doesn't say YoY or QoQ, so both readings are shown.",
            "Open the two linked XBRL filings. The ProfitOrLossAttributableToOwnersOfParent rows read 77690000000 (Q1 FY27) "
            "and 69210000000 (Q1 FY26).",
            "(77,690,000,000 − 69,210,000,000) ÷ 69,210,000,000 × 100 = 12.25%, which rounds to the claimed 12% - but against Q4 FY26 "
            "(85,010,000,000) the change is −8.61%.",
        ],
        "spec_after_answers": {"company": "INFY", "metric": "net_profit", "period": {"type": "quarter", "end": "2026-06-30"}},
    }


# ---- receipts ---------------------------------------------------------------
@router.post("/receipts", status_code=201)
def publish_receipt(req: PublishRequest, db: Session = Depends(db_session), principal: Principal = Depends(require_session)):
    try:
        row = receipts.publish(db, owner_user_id=principal.user_id, claim_text=req.text, spec=req.spec,
                               source_url=req.source_url, include_source_url=req.include_source_url,
                               confirm_public=req.confirm_public)
    except receipts.ReceiptError as exc:
        raise HTTPException(status_code=exc.status, detail=str(exc)) from exc
    return {"receipt_id": row.receipt_id, "url": f"/r/{row.receipt_id}", "content_sha256": row.content_sha256}


@router.get("/receipts")
def my_receipts(db: Session = Depends(db_session), principal: Principal = Depends(require_session)):
    return receipts.list_for(db, _user(principal))


@router.delete("/receipts/{receipt_id}", status_code=204)
def withdraw_receipt(receipt_id: str, db: Session = Depends(db_session), principal: Principal = Depends(require_session)):
    try:
        receipts.withdraw(db, _user(principal), receipt_id)
    except receipts.ReceiptError as exc:
        raise HTTPException(status_code=exc.status, detail=str(exc)) from exc
    return Response(status_code=204)


@public_router.get("/public/receipts/{receipt_id}")
def public_receipt(receipt_id: str, db: Session = Depends(db_session)):
    row = receipts.get(db, receipt_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Receipt not found.")
    view = receipts.public_view(row)
    if view["status"] == "withdrawn":
        raise HTTPException(status_code=410, detail="The publisher withdrew this receipt.")
    return view


# ---- spreadsheet audit --------------------------------------------------------
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


async def _read_upload(file: UploadFile) -> bytes:
    data = await file.read(sheet.MAX_UPLOAD_BYTES + 1)
    if len(data) > sheet.MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=413, detail="The file is larger than 2 MB.")
    return data


@router.get("/sheet/template")
def sheet_template():
    return Response(sheet.template_bytes(), media_type=XLSX,
                    headers={"Content-Disposition": 'attachment; filename="verifi-audit-template.xlsx"'})


@router.post("/sheet/audit")
async def sheet_audit(file: UploadFile = File(...), db: Session = Depends(db_session)):
    data = await _read_upload(file)
    try:
        return sheet.audit(db, data)
    except sheet.SheetError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/sheet/annotated")
async def sheet_annotated(file: UploadFile = File(...), db: Session = Depends(db_session)):
    data = await _read_upload(file)
    try:
        out = sheet.annotated_bytes(db, data)
    except sheet.SheetError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return Response(out, media_type=XLSX, headers={"Content-Disposition": 'attachment; filename="verifi-audited.xlsx"'})


# ---- deeper filing analysis ---------------------------------------------------
@router.get("/growth-breakdown")
def growth_breakdown(symbol: str, basis: str = "yoy", period_end: str | None = None, db: Session = Depends(db_session)):
    return growth.breakdown(db, symbol, period_end, basis)


@router.get("/ipo-proceeds")
def ipo_list(db: Session = Depends(db_session)):
    from sqlalchemy import select
    from app.storage.models import IpoORM

    return [{"ipo_id": i.ipo_id, "company": i.company_name} for i in db.scalars(select(IpoORM).order_by(IpoORM.company_name))]


@router.get("/ipo-proceeds/{ipo_id}")
def ipo_tracker(ipo_id: str, db: Session = Depends(db_session)):
    out = ipo_proceeds.tracker(db, ipo_id)
    if out is None:
        raise HTTPException(status_code=404, detail="IPO not found.")
    return out


# ---- pages --------------------------------------------------------------------
_PAGE_HEADERS = {"Cache-Control": "no-store", "X-Robots-Tag": "noindex", "Referrer-Policy": "no-referrer"}


@pages_router.get("/verify")
def verify_page():
    return FileResponse(str(WEB_DIR / "index.html"), headers=_PAGE_HEADERS)


@pages_router.get("/r/{receipt_id}")
def receipt_page(receipt_id: str):
    return FileResponse(str(WEB_DIR / "receipt.html"), headers=_PAGE_HEADERS)
