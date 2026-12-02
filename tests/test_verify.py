"""Verify with VeriFi: parser, engine, sources and receipts.

Runs against the test SQLite database seeded from sample_data/filings_seed
(real NSE filings already in the repo). Network access is replaced by a fake
fetcher that serves synthetic XBRL built from the stored values.
"""
import json
import uuid
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app.datastore import store, sync
from app.industry.universe import find_universe_company
from app.main import app
from app.storage.database import get_session
from app.storage.models import DocumentORM, FinancialFactORM, SearchLogORM, VerificationReceiptORM
from app.verify import engine, numbers as N, sources
from app.verify.parser import parse_claim

ROOT = Path(__file__).resolve().parent.parent


# ---------------------------------------------------------------- fixtures ---
@pytest.fixture(scope="module", autouse=True)
def seeded():
    for sym in ("INFY", "TCS", "WIPRO"):
        sync.seed_company(find_universe_company(sym), "information-technology")
    yield


@pytest.fixture()
def db():
    s = get_session()
    yield s
    s.close()


def xbrl_for(period_start: str, period_end: str, facts: dict[str, str], segments: list[tuple[str, str]] = (),
             decimals: str = "-7") -> str:
    ctx = (f'<xbrli:context id="OneD"><xbrli:entity><xbrli:identifier scheme="x">1</xbrli:identifier></xbrli:entity>'
           f'<xbrli:period><xbrli:startDate>{period_start}</xbrli:startDate><xbrli:endDate>{period_end}</xbrli:endDate></xbrli:period></xbrli:context>')
    body = [f'<in-capmkt:NatureOfReportStandaloneConsolidated contextRef="OneD">Consolidated</in-capmkt:NatureOfReportStandaloneConsolidated>']
    for el, val in facts.items():
        unit = "INRPerShare" if "PerShare" in el else "INR"
        dec = "INF" if "PerShare" in el else decimals
        body.append(f'<in-capmkt:{el} contextRef="OneD" decimals="{dec}" unitRef="{unit}">{val}</in-capmkt:{el}>')
    for i, (name, val) in enumerate(segments, start=1):
        cid = f"OneReportable{i}D"
        ctx += (f'<xbrli:context id="{cid}"><xbrli:entity><xbrli:identifier scheme="x">1</xbrli:identifier><xbrli:segment>'
                f'<xbrldi:explicitMember dimension="in-capmkt:ReportableSegmentsAxis">in-capmkt:ReportableSegments{i}Member</xbrldi:explicitMember>'
                f'</xbrli:segment></xbrli:entity><xbrli:period><xbrli:startDate>{period_start}</xbrli:startDate>'
                f'<xbrli:endDate>{period_end}</xbrli:endDate></xbrli:period></xbrli:context>')
        body.append(f'<in-capmkt:DescriptionOfReportableSegment contextRef="{cid}">{name}</in-capmkt:DescriptionOfReportableSegment>')
        body.append(f'<in-capmkt:SegmentRevenue contextRef="{cid}" decimals="-7" unitRef="INR">{val}</in-capmkt:SegmentRevenue>')
    if segments:
        body.append(f'<in-capmkt:SegmentRevenue contextRef="OneD" decimals="-7" unitRef="INR">{facts["RevenueFromOperations"]}</in-capmkt:SegmentRevenue>')
    return f'<?xml version="1.0"?><xbrli:xbrl>{ctx}{"".join(body)}</xbrli:xbrl>'


@pytest.fixture()
def fake_archive(monkeypatch, db):
    """Serves an XBRL file per stored document, built from the stored values,
    with two synthetic segments that add up to revenue."""
    served: list[str] = []

    def fetch(url: str) -> bytes:
        served.append(url)
        doc = db.scalar(select(DocumentORM).where(DocumentORM.source_url == url))
        facts = {f.metric: f for f in db.scalars(select(FinancialFactORM).where(FinancialFactORM.document_id == doc.document_id,
                                                                                FinancialFactORM.period_type == "quarter"))}
        rev = int(facts["revenue"].value)
        values = {"RevenueFromOperations": str(rev), "ProfitOrLossAttributableToOwnersOfParent": str(int(facts["net_income"].value)),
                  "DilutedEarningsLossPerShareFromContinuingAndDiscontinuedOperations": N.plain(facts["eps_diluted"].value)}
        segs = [("Financial Services", str(rev * 3 // 10)), ("Other segments", str(rev - rev * 3 // 10))]
        return xbrl_for(doc.period_start.isoformat(), doc.period_end.isoformat(), values, segs).encode()

    monkeypatch.setattr(sources, "fetcher", fetch)
    return served


@pytest.fixture()
def client():
    c = TestClient(app)
    c.post("/api/auth/demo")
    return c


@pytest.fixture()
def user_client():
    c = TestClient(app)
    r = c.post("/api/auth/signup", json={"name": "Analyst", "email": f"a{uuid.uuid4().hex[:10]}@example.com", "password": "correct horse 1"})
    assert r.status_code == 201
    return c


def run(db, text, **over):
    spec = parse_claim(text)
    spec.update(over)
    return engine.check(db, spec)


# ------------------------------------------------------------------ parser ---
def test_relative_period_profit_and_basis_are_left_unresolved():
    s = parse_claim("Infosys's profit grew 10% this quarter.")
    assert s["company"] == "INFY"
    assert s["metric"] is None and s["metric_hint"] == "profit"
    assert s["period"] is None and s["period_hint"] == "this quarter"
    a = s["assertions"][0]
    assert a["kind"] == "change_pct" and a["basis"] is None and a["value"] == "10" and a["direction"] == "up"


def test_calendar_vs_fiscal_quarter_is_ambiguous():
    s = parse_claim("TCS revenue grew 3% in Q2 2026")
    assert s["period"] is None
    ends = {o["end"] for o in s["period_options"]}
    assert ends == {"2025-09-30", "2026-06-30"}


@pytest.mark.parametrize("text, kind, end", [
    ("Wipro revenue Q1 FY27", "quarter", "2026-06-30"),
    ("Wipro revenue in the fourth quarter of FY26", "quarter", "2026-03-31"),
    ("Wipro revenue for the quarter ended 30 June 2026", "quarter", "2026-06-30"),
    ("Wipro revenue for FY2025-26", "annual", "2026-03-31"),
    ("Wipro revenue in Q2 CY2026", "quarter", "2026-06-30"),
])
def test_explicit_periods(text, kind, end):
    assert parse_claim(text)["period"] == {"type": kind, "end": end}


def test_units_currency_scope_and_qualifiers():
    s = parse_claim("Infosys standalone revenue was about ₹1.2 lakh crore in FY26")
    a = s["assertions"][0]
    assert s["scope"] == "standalone" and a["unit"] == "lakh crore" and a["currency"] == "INR" and a["qualifier"] == "approx"
    s = parse_claim("Infosys revenue was $5.6 billion in Q1 FY27")
    assert s["assertions"][0]["currency"] == "USD" and s["assertions"][0]["unit"] == "billion"
    s = parse_claim("TCS net profit rose by Rs 500 crore QoQ in Q1 FY27")
    assert s["assertions"][0]["kind"] == "change_abs" and s["assertions"][0]["basis"] == "qoq"
    s = parse_claim("Infosys diluted EPS was ₹19.17 in Q1 FY27")
    assert s["metric"] == "eps_diluted" and s["assertions"][0]["value"] == "19.17" and s["assertions"][0]["decimals"] == 2


def test_unsupported_metric_is_named():
    assert parse_claim("Wipro operating margin expanded in Q1 FY27")["metric_unsupported"] == "operating margin"


# --------------------------------------------------------------- arithmetic ---
def test_rounding_rules():
    assert N.compare(Decimal("12.25"), Decimal("12"), 0, "exact")[0]
    assert N.compare(Decimal("12.25"), Decimal("12.3"), 1, "exact")[0]       # half-up
    assert not N.compare(Decimal("12.25"), Decimal("12.2"), 1, "exact")[0]
    assert N.compare(Decimal("11.5"), Decimal("12"), 0, "exact")[0]           # lower bound included
    assert not N.compare(Decimal("12.5"), Decimal("12"), 0, "exact")[0]       # upper bound excluded
    assert N.compare(Decimal("10.9"), Decimal("10"), 0, "approx")[0]
    assert not N.compare(Decimal("11.2"), Decimal("10"), 0, "approx")[0]
    assert N.compare(Decimal("10.01"), Decimal("10"), 0, "gt")[0] and not N.compare(Decimal("10"), Decimal("10"), 0, "gt")[0]
    assert N.pct_change(Decimal("77690000000"), Decimal("69210000000")).quantize(Decimal("0.0001")) == Decimal("12.2526")
    assert N.fmt_crore(Decimal("1786500000000")) == "₹1,78,650 crore"


# ------------------------------------------------------------------ engine ---
INFY_Q1 = {"type": "quarter", "end": "2026-06-30"}


def test_seed_matches_known_values(db):
    from app.verify.facts import FactBook
    book = FactBook(db, "INFY")
    assert book.get("net_profit", "quarter", date(2026, 6, 30)).value == Decimal("77690000000")
    assert book.get("net_profit", "quarter", date(2025, 6, 30)).value == Decimal("69210000000")
    assert book.get("net_profit", "quarter", date(2026, 3, 31)).value == Decimal("85010000000")


def test_ambiguous_claim_asks_instead_of_deciding(db):
    r = run(db, "Infosys's profit grew 10% this quarter.")
    assert r["status"] == "needs_clarification" and "verdict" not in r
    fields = {q["field"] for q in r["questions"]}
    assert fields == {"metric", "period"}
    period_q = next(q for q in r["questions"] if q["field"] == "period")
    assert period_q["options"][0]["value"] == INFY_Q1 and "latest stored filing" in period_q["options"][0]["label"]


def test_unspecified_basis_shows_both_readings(db):
    r = run(db, "Infosys's profit grew 12% this quarter.", metric="net_profit", period=INFY_Q1)
    assert r["verdict"] == "missing_context"
    item = r["assertions"][0]
    readings = {i["basis"]: i for i in item["interpretations"]}
    assert readings["yoy"]["status"] == "supported" and readings["yoy"]["result"]["computed"].startswith("12.25")
    assert readings["qoq"]["status"] == "contradicted" and readings["qoq"]["result"]["computed"].startswith("-8.6")
    assert len(r["replacements"]) == 2


def test_yoy_supported(db):
    r = run(db, "Infosys's net profit grew 12% year on year in Q1 FY27")
    assert r["verdict"] == "supported"
    calc = r["assertions"][0]["result"]
    assert calc["formula"] == "(Current − Prior) ÷ Prior × 100"
    assert [i["value"] for i in calc["inputs"]] == ["77690000000", "69210000000"]
    assert all(i["kind"] == "source_reported" for i in calc["inputs"])
    assert "rose 12.3% year on year to ₹7,769 crore" in r["replacements"][0]["sentence"]


def test_explicit_qoq_contradicted_but_yoy_explained(db):
    r = run(db, "Infosys's net profit grew 12% quarter on quarter in Q1 FY27")
    assert r["verdict"] == "contradicted"
    item = r["assertions"][0]
    assert item["alternate"]["result"]["status"] == "supported"
    assert "year on year" in item["explanation"] and "explicitly says quarter on quarter" in item["explanation"]
    assert "fell 8.6% quarter on quarter" in r["replacements"][0]["sentence"]


def test_wrong_direction_is_contradicted(db):
    r = run(db, "Infosys net profit fell 12% YoY in Q1 FY27")
    assert r["verdict"] == "contradicted"
    assert any("rose" in n for n in r["assertions"][0]["result"]["notes"])


@pytest.mark.parametrize("text, verdict", [
    ("Infosys net profit grew 12.3% YoY in Q1 FY27", "supported"),
    ("Infosys net profit grew 12.2% YoY in Q1 FY27", "contradicted"),
    ("Infosys net profit grew 12.25% YoY in Q1 FY27", "supported"),
    ("Infosys net profit grew more than 12% YoY in Q1 FY27", "supported"),
    ("Infosys net profit grew about 11% YoY in Q1 FY27", "contradicted"),
    ("Infosys net profit grew nearly 13% YoY in Q1 FY27", "supported"),
])
def test_rounded_values(db, text, verdict):
    assert run(db, text)["verdict"] == verdict


@pytest.mark.parametrize("text, verdict", [
    ("Infosys net profit was ₹7,769 crore in Q1 FY27", "supported"),
    ("Infosys net profit was Rs 77.69 billion in Q1 FY27", "supported"),
    ("Infosys net profit was ₹0.08 lakh crore in Q1 FY27", "supported"),
    ("Infosys net profit was ₹7,796 crore in Q1 FY27", "contradicted"),
    ("Infosys net profit was $0.9 billion in Q1 FY27", "insufficient_evidence"),
])
def test_unit_conversion(db, text, verdict):
    assert run(db, text)["verdict"] == verdict


def test_absolute_change_in_crore(db):
    # 7,769 - 6,921 = 848 crore
    assert run(db, "Infosys net profit rose by ₹848 crore YoY in Q1 FY27")["verdict"] == "supported"


def test_bare_rupee_amount_asks_for_unit(db):
    r = run(db, "Infosys net profit was ₹7,769 in Q1 FY27")
    assert r["status"] == "needs_clarification" and r["questions"][0]["field"] == "assertions.0.unit"


def test_standalone_vs_consolidated(db):
    r = run(db, "Infosys standalone revenue grew 14% YoY in Q1 FY27")
    assert r["verdict"] == "insufficient_evidence" and "consolidated" in r["explanation"][0]
    r = run(db, "Infosys consolidated revenue grew 14% YoY in Q1 FY27")
    assert r["verdict"] == "supported" and not any("doesn't say standalone" in a for a in r["assumptions"])
    r = run(db, "Infosys revenue grew 14% YoY in Q1 FY27")
    assert any("doesn't say standalone or consolidated" in a for a in r["assumptions"])


def test_missing_evidence(db):
    r = run(db, "Infosys revenue grew 5% QoQ in Q4 FY25")   # Q3 FY25 isn't stored
    assert r["verdict"] == "insufficient_evidence" and "Q3 FY25" in r["explanation"][0]
    r = run(db, "Infosys revenue was ₹10,000 crore in Q1 FY24")
    assert r["verdict"] == "insufficient_evidence" and "no stored revenue" in r["explanation"][0]
    r = run(db, "Wipro operating margin expanded in Q1 FY27")
    assert r["verdict"] == "insufficient_evidence"


def test_qoq_does_not_apply_to_a_year(db):
    spec = parse_claim("Infosys revenue grew 10% in FY26")
    spec["assertions"][0]["basis"] = "qoq"
    assert engine.check(db, spec)["verdict"] == "insufficient_evidence"


def test_annual_growth(db):
    r = run(db, "Infosys revenue grew 10% in FY26")
    assert r["verdict"] == "supported" and r["assertions"][0]["result"]["computed"].startswith("9.6")


def test_zero_and_negative_base(db):
    """Insert a company-quarter pair with a non-positive base for a period no
    real filing covers; growth must be refused, not computed."""
    cid = store.company_id_for("OFSS")
    store.upsert_company(db, find_universe_company("OFSS"), "information-technology")
    for i, (end, value) in enumerate([(date(2019, 6, 30), "0"), (date(2020, 6, 30), "100")]):
        doc = DocumentORM(document_id=f"doc_test_zero_{i}", company_id=cid, doc_type="quarterly_result", title="t",
                          period_start=date(end.year, 4, 1), period_end=end, consolidated=True, source="test",
                          source_url=None, checksum=f"test-zero-{i}", status="verified", notes=[], ingested_at=datetime(end.year, end.month, end.day))
        db.add(doc)
        db.flush()
        db.add(FinancialFactORM(company_id=cid, document_id=doc.document_id, metric="net_income", period_type="quarter",
                                period_start=date(end.year, 4, 1), period_end=end, consolidated=True, value=Decimal(value),
                                unit="INR", origin="test", created_at=datetime(end.year, end.month, end.day)))
    db.commit()
    r = run(db, "OFSS net profit grew 10% YoY in Q1 FY21")
    assert r["verdict"] == "insufficient_evidence" and "zero" in r["explanation"][0]


def test_eps_without_basic_or_diluted(db):
    r = run(db, "TCS EPS was ₹33.79 in Q4 FY25")   # basic == diluted for TCS
    assert r["verdict"] == "supported" and any("basic or diluted" in a for a in r["assumptions"])
    r = run(db, "Infosys EPS was ₹19.17 in Q1 FY27")  # basic 19.19, diluted 19.17
    assert r["status"] == "needs_clarification" and r["questions"][0]["field"] == "metric"


# ----------------------------------------------------------------- sources ---
def test_exact_source_rows_and_precision(db, fake_archive):
    r = engine.check(db, parse_claim("Infosys net profit grew 12% YoY in Q1 FY27"), fetch_sources=True)
    for doc in r["evidence"]:
        src = doc["facts"][0]["source"]
        assert src["kind"] == "exact_rows" and src["sha256"]
        assert src["rows"][0]["raw_line"].startswith("<in-capmkt:ProfitOrLossAttributableToOwnersOfParent")
        assert doc["facts"][0]["reconciliation"]["status"] == "matches"
    # The filing states profit to the nearest Rs 1 crore (decimals=-7), so a
    # claim with paise-level crore decimals is checked at the filing's precision.
    r = run(db, "Infosys net profit was ₹7,769.42 crore in Q1 FY27")
    assert r["verdict"] == "supported" and any("nearest" in n for n in r["explanation"])


def test_only_nse_archive_urls_are_fetched(db, monkeypatch):
    called = []
    monkeypatch.setattr(sources, "fetcher", lambda url: called.append(url) or b"")
    doc = DocumentORM(document_id="doc_test_host", company_id=store.company_id_for("INFY"), doc_type="quarterly_result",
                      title="t", period_end=date(2001, 3, 31), source="test", source_url="https://evil.example.com/x.xml",
                      checksum="test-host", status="other", notes=[], ingested_at=datetime(2001, 3, 31))
    db.add(doc)
    db.commit()
    status = sources.ensure_excerpts(db, doc)
    assert status.status == "failed" and not called and "NSE archive" in status.error


# ---------------------------------------------------------------- receipts ---
def _count(model):
    with get_session() as s:
        return s.scalar(select(func.count()).select_from(model))


def test_checking_stores_nothing(client):
    before = (_count(VerificationReceiptORM), _count(SearchLogORM))
    r = client.post("/api/verify/check", json={"text": "Infosys's net profit grew 12% year on year in Q1 FY27"})
    assert r.status_code == 200 and r.json()["verdict"] == "supported"
    assert (_count(VerificationReceiptORM), _count(SearchLogORM)) == before


def test_receipt_requires_explicit_consent_and_hides_private_data(client):
    text = "Infosys's net profit grew 12% year on year in Q1 FY27"
    spec = parse_claim(text)
    r = client.post("/api/verify/receipts", json={"text": text, "spec": spec, "source_url": "https://news.example.com/a"})
    assert r.status_code == 400
    r = client.post("/api/verify/receipts", json={"text": text, "spec": spec, "source_url": "https://news.example.com/a", "confirm_public": True})
    assert r.status_code == 201
    rid = r.json()["receipt_id"]
    public = TestClient(app).get(f"/api/public/receipts/{rid}")          # no session at all
    assert public.status_code == 200
    body = public.json()
    assert body["payload"]["claim_text"] == text and body["payload"]["source_url"] is None
    assert body["payload"]["result"]["verdict"] == "supported" and body["hash_matches"]
    dumped = json.dumps(body)
    assert "owner_user_id" not in dumped and "user_id" not in dumped and "@" not in dumped and "Guest" not in dumped


def test_receipt_includes_url_only_when_opted_in(client):
    text = "Infosys's net profit grew 12% year on year in Q1 FY27"
    r = client.post("/api/verify/receipts", json={"text": text, "spec": parse_claim(text), "source_url": "https://news.example.com/a",
                                                  "include_source_url": True, "confirm_public": True})
    body = TestClient(app).get(f"/api/public/receipts/{r.json()['receipt_id']}").json()
    assert body["payload"]["source_url"] == "https://news.example.com/a"


def test_receipt_verdict_is_recomputed_and_immutable(client):
    text = "Infosys's net profit grew 30% year on year in Q1 FY27"
    spec = parse_claim(text)
    spec["verdict"] = "supported"     # anything the browser adds is ignored
    rid = client.post("/api/verify/receipts", json={"text": text, "spec": spec, "confirm_public": True}).json()["receipt_id"]
    body = TestClient(app).get(f"/api/public/receipts/{rid}").json()
    assert body["payload"]["result"]["verdict"] == "contradicted"
    assert not any(r.path.startswith("/api/verify/receipts/{receipt_id}") and {"PUT", "PATCH"} & r.methods for r in app.routes)


def test_unresolved_claim_cannot_be_published(client):
    text = "Infosys's profit grew 10% this quarter."
    r = client.post("/api/verify/receipts", json={"text": text, "spec": parse_claim(text), "confirm_public": True})
    assert r.status_code == 400 and "open questions" in r.json()["detail"]


def test_owner_can_withdraw_and_guest_cannot(client, user_client):
    text = "Infosys's net profit grew 12% year on year in Q1 FY27"
    payload = {"text": text, "spec": parse_claim(text), "confirm_public": True}
    guest_rid = client.post("/api/verify/receipts", json=payload).json()["receipt_id"]
    assert client.delete(f"/api/verify/receipts/{guest_rid}").status_code == 403
    rid = user_client.post("/api/verify/receipts", json=payload).json()["receipt_id"]
    assert [x["receipt_id"] for x in user_client.get("/api/verify/receipts").json()][0] == rid
    assert user_client.delete(f"/api/verify/receipts/{rid}").status_code == 204
    assert TestClient(app).get(f"/api/public/receipts/{rid}").status_code == 410


def test_verify_api_requires_a_session():
    assert TestClient(app).post("/api/verify/check", json={"text": "x"}).status_code == 401


# ------------------------------------------------------------------- pages ---
def test_pages_and_assets_are_served():
    c = TestClient(app)
    page = c.get("/verify")
    assert page.status_code == 200 and "Verify with VeriFi" in page.text and page.headers["x-robots-tag"] == "noindex"
    assert c.get("/r/vr_anything").status_code == 200
    assert c.get("/verify-assets/verify.js").status_code == 200


def test_extension_is_minimal_and_keeps_selection_out_of_query_strings():
    manifest = json.loads((ROOT / "extension" / "manifest.json").read_text())
    assert manifest["manifest_version"] == 3
    assert set(manifest["permissions"]) == {"contextMenus", "storage"}
    assert "host_permissions" not in manifest and "content_scripts" not in manifest
    bg = (ROOT / "extension" / "background.js").read_text()
    assert 'target.hash = "claim="' in bg and "searchParams" not in bg and "fetch(" not in bg


# ------------------------------------------------- any NSE-listed company ---
def test_a_listed_company_outside_the_dashboards_is_recognised():
    assert parse_claim("Reliance Industries revenue grew 10% YoY in Q2 FY27")["company"] == "RELIANCE"
    assert parse_claim("Zomato net profit was Rs 500 crore in Q2 FY27")["company"] == "ETERNAL"
    assert parse_claim("Bajaj Finance's net profit rose 20% YoY in Q2 FY27")["company"] == "BAJFINANCE"
    assert parse_claim("IRCTC profit rose in Q2 FY27")["company"] == "IRCTC"


def test_an_ambiguous_name_is_asked_about_not_guessed(db):
    spec = parse_claim("Reliance revenue grew 10% YoY in Q2 FY27")
    assert spec["company"] is None and spec["company_phrase"] == "Reliance"
    assert "RELIANCE" in [o["symbol"] for o in spec["company_options"]]
    res = engine.check(db, spec)
    q = next(q for q in res["questions"] if q["field"] == "company")
    assert q["prompt"] == 'Which company does "Reliance" mean?'
    assert "RELIANCE" in [o["value"] for o in q["options"]] and "TCS" not in [o["value"] for o in q["options"]]


def test_an_unknown_or_foreign_company_is_not_matched_to_a_tracked_one(db):
    for text in ("Apple revenue grew 8% in Q4 2025", "Acme Widgets revenue grew 12% YoY in Q2 FY27", "Reliance Jio revenue grew 5% YoY"):
        spec = parse_claim(text)
        assert spec["company"] is None and not spec["company_options"], text
        q = next(q for q in engine.check(db, spec)["questions"] if q["field"] == "company")
        assert q["options"] == [] and "NSE-listed" in q["why"] and q["help"]


def test_a_company_name_typed_in_the_field_resolves_to_its_symbol():
    from app.verify.facts import company

    assert company("titan company").nse == "TITAN" and company("TITAN.NS").nse == "TITAN"
    assert company("zomato").nse == "ETERNAL"
    assert company("Acme Widgets") is None
    assert company("INFY").name == "Infosys"  # dashboard companies keep their curated names


def test_a_listed_company_with_no_filings_says_so(db):
    spec = parse_claim("Godrej Properties revenue grew 10% YoY in Q2 FY27")
    assert spec["company"] == "GODREJPROP"
    res = engine.check(db, spec)  # offline test database: nothing stored for it
    assert res["verdict"] == "insufficient_evidence"
    assert "couldn't find quarterly results for Godrej Properties" in res["headline"]
