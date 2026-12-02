"""Shareable, immutable verification receipts.

Privacy model:
* Checking a claim stores nothing - no claim text, no result, no search log.
* A receipt exists only after an explicit publish request with
  ``confirm_public=True``. The server re-runs the check itself; it never
  trusts a verdict sent by the browser.
* The attribution URL is left out unless the user opts in.
* The payload carries no publisher name or email.
* A published payload is never edited. Its SHA-256 over a canonical JSON
  encoding is stored and shown, so anyone can confirm the content is the
  content that was published. The owner may withdraw a receipt; the record
  is then served as withdrawn, not altered.
"""
from __future__ import annotations

import hashlib
import json
import secrets
from datetime import datetime, timezone
from urllib.parse import urlparse

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.storage.models import VerificationReceiptORM
from app.verify import engine

MAX_CLAIM_CHARS = 1000


class ReceiptError(Exception):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def canonical(payload: dict) -> str:
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str)


def digest(payload: dict) -> str:
    return hashlib.sha256(canonical(payload).encode("utf-8")).hexdigest()


def clean_source_url(url: str | None) -> str | None:
    if not url:
        return None
    url = url.strip()
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc or len(url) > 2000:
        raise ReceiptError("The source URL must be a full http(s) link.")
    return url


def publish(db: Session, *, owner_user_id: str | None, claim_text: str, spec: dict, source_url: str | None,
            include_source_url: bool, confirm_public: bool) -> VerificationReceiptORM:
    if not confirm_public:
        raise ReceiptError("Publishing makes the claim, verdict and evidence visible to anyone with the link. Confirm to continue.")
    claim_text = (claim_text or "").strip()
    if not claim_text or len(claim_text) > MAX_CLAIM_CHARS:
        raise ReceiptError(f"The claim must be between 1 and {MAX_CLAIM_CHARS} characters.")
    url = clean_source_url(source_url) if include_source_url else None
    result = engine.check(db, spec, fetch_sources=True)
    if result.get("status") != "verdict":
        raise ReceiptError("Resolve the open questions before publishing - a receipt needs a verdict.")
    result.pop("rounding", None)
    payload = {
        "format": "verifi-receipt/1",
        "published_at": _now().isoformat(timespec="seconds") + "Z",
        "claim_text": claim_text,
        "source_url": url,
        "source_url_note": "Where the publisher read the claim (attribution only; not evidence)." if url else None,
        "result": result,
    }
    row = VerificationReceiptORM(receipt_id="vr_" + secrets.token_urlsafe(12), owner_user_id=owner_user_id, payload=payload,
                                 content_sha256=digest(payload), created_at=_now())
    db.add(row)
    db.commit()
    return row


def public_view(row: VerificationReceiptORM) -> dict:
    if row.revoked_at:
        return {"receipt_id": row.receipt_id, "status": "withdrawn", "withdrawn_at": row.revoked_at.isoformat(timespec="seconds") + "Z"}
    return {"receipt_id": row.receipt_id, "status": "published", "content_sha256": row.content_sha256,
            "hash_matches": digest(row.payload) == row.content_sha256, "payload": row.payload}


def get(db: Session, receipt_id: str) -> VerificationReceiptORM | None:
    if not receipt_id.startswith("vr_") or len(receipt_id) > 40:
        return None
    return db.get(VerificationReceiptORM, receipt_id)


def list_for(db: Session, user_id: str) -> list[dict]:
    rows = db.scalars(select(VerificationReceiptORM).where(VerificationReceiptORM.owner_user_id == user_id)
                      .order_by(VerificationReceiptORM.created_at.desc())).all()
    return [{"receipt_id": r.receipt_id, "created_at": r.created_at.isoformat(timespec="seconds") + "Z",
             "verdict": r.payload.get("result", {}).get("verdict_label"), "claim_text": r.payload.get("claim_text"),
             "withdrawn": r.revoked_at is not None} for r in rows]


def withdraw(db: Session, user_id: str, receipt_id: str) -> None:
    row = get(db, receipt_id)
    if row is None or row.owner_user_id != user_id:
        raise ReceiptError("Receipt not found.", status=404)
    if row.revoked_at is None:
        row.revoked_at = _now()
        db.commit()
