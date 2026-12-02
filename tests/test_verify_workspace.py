"""Verify with VeriFi - spreadsheet audit, growth breakdown and IPO proceeds."""
import io
import zipfile
from datetime import date, datetime

import pytest
from fastapi.testclient import TestClient
from openpyxl import Workbook, load_workbook

from app.datastore import sync
from app.industry.universe import find_universe_company
from app.main import app
from app.storage.database import get_session
from app.storage.models import IpoORM
from app.verify import sheet
from tests.test_verify import fake_archive  # noqa: F401  (fixture)

XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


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


@pytest.fixture()
def guest():
    c = TestClient(app)
    c.post("/api/auth/demo")
    return c




# ------------------------------------------------------------ spreadsheet ---
def _workbook(rows, formula_row=False) -> bytes:
    wb = load_workbook(io.BytesIO(sheet.template_bytes()))
    ws = wb["Figures"]
    ws.delete_rows(2, ws.max_row)
    for r in rows:
        ws.append(r)
    if formula_row:
        ws.append(["INFY", "Revenue", "Q1 FY27", "Reported", "=40000+8211", "₹ crore", "Consolidated"])
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


ROWS = [
    ["INFY", "Revenue", "Q1 FY27", "Reported", 48211, "₹ crore", "Consolidated"],      # right
    ["INFY", "Net profit", "Q1 FY27", "YoY %", 12.3, "%", "Consolidated"],             # right
    ["INFY", "Net profit", "Q1 FY27", "QoQ %", 12.3, "%", "Consolidated"],             # wrong
    ["TCS", "Diluted EPS", "Q4 FY25", "Reported", 33.79, "₹ per share", "Consolidated"],
    ["INFY", "Revenue", "Q1 FY27", "Reported", 48211, "₹ crore", "Standalone"],        # no standalone evidence
    ["INFY", "Revenue", "this quarter", "Reported", 48211, "₹ crore", "Consolidated"], # ambiguous period
]


def test_template_downloads(guest):
    r = guest.get("/api/verify/sheet/template")
    assert r.status_code == 200 and r.headers["content-type"] == XLSX
    wb = load_workbook(io.BytesIO(r.content))
    assert [c.value for c in wb["Figures"][1]][:7] == sheet.HEADERS[:7]


def test_audit_flags_each_kind_of_row(guest):
    r = guest.post("/api/verify/sheet/audit", files={"file": ("f.xlsx", _workbook(ROWS, formula_row=True), XLSX)})
    assert r.status_code == 200
    status = [x["status"] for x in r.json()["rows"]]
    assert status == ["matches", "matches", "wrong", "matches", "missing_evidence", "ambiguous", "ambiguous"]
    rows = r.json()["rows"]
    assert rows[0]["source_url"].startswith("https://nsearchives.nseindia.com/") and rows[0]["inputs"][0]["kind"] == "source_reported"
    assert "doesn't evaluate formulas" in rows[6]["message"]


def test_percent_formatted_cells(guest):
    wb = load_workbook(io.BytesIO(_workbook([["INFY", "Net profit", "Q1 FY27", "YoY %", 0.123, "%", "Consolidated"]])))
    wb["Figures"]["E2"].number_format = "0.0%"
    out = io.BytesIO(); wb.save(out)
    r = guest.post("/api/verify/sheet/audit", files={"file": ("f.xlsx", out.getvalue(), XLSX)})
    assert r.json()["rows"][0]["status"] == "matches"


def test_annotated_copy(guest):
    r = guest.post("/api/verify/sheet/annotated", files={"file": ("f.xlsx", _workbook(ROWS), XLSX)})
    ws = load_workbook(io.BytesIO(r.content))["Figures"]
    assert ws["I1"].value == "VeriFi status" and ws["I2"].value == "Matches the filing" and ws["I4"].value == "Wrong value"
    assert ws["A2"].value == "INFY" and ws["E2"].value == 48211   # the user's cells are untouched


def test_untrusted_uploads_are_rejected(guest):
    assert guest.post("/api/verify/sheet/audit", files={"file": ("f.xlsx", b"not a zip", XLSX)}).status_code == 400
    bomb = io.BytesIO()
    with zipfile.ZipFile(bomb, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("xl/workbook.xml", "<x/>")
        z.writestr("xl/big.bin", b"0" * (30 * 1024 * 1024))
    r = guest.post("/api/verify/sheet/audit", files={"file": ("f.xlsx", bomb.getvalue(), XLSX)})
    assert r.status_code == 400 and "25 MB" in r.json()["detail"]
    wb = Workbook(); wb.active.append(["wrong", "header"]); out = io.BytesIO(); wb.save(out)
    assert guest.post("/api/verify/sheet/audit", files={"file": ("f.xlsx", out.getvalue(), XLSX)}).status_code == 400
    big = b"0" * (sheet.MAX_UPLOAD_BYTES + 10)
    assert guest.post("/api/verify/sheet/audit", files={"file": ("f.xlsx", big, XLSX)}).status_code == 413



# ------------------------------------------------------- growth breakdown ---
def test_growth_breakdown_from_segment_rows(guest, fake_archive):
    r = guest.get("/api/verify/growth-breakdown", params={"symbol": "INFY", "basis": "yoy", "period_end": "2026-06-30"}).json()
    assert r["available"]
    names = [c["segment"] for c in r["components"]]
    assert set(names) == {"Financial Services", "Other segments"}
    total = sum(float(c["contribution_pp"]) for c in r["components"]) + float(r["residual_pp"])
    assert abs(total - 14.03) < 0.01 and abs(float(r["residual_pp"])) < 0.01
    assert r["components"][0]["rows"]["now"].startswith("<in-capmkt:SegmentRevenue")
    assert any("geographic" in g for g in r["gaps"])


def test_growth_breakdown_explains_missing_filing(guest):
    r = guest.get("/api/verify/growth-breakdown", params={"symbol": "INFY", "basis": "qoq", "period_end": "2025-03-31"}).json()
    assert not r["available"] and "Q3 FY25" in r["message"]


# ------------------------------------------------------------ IPO proceeds ---
def test_ipo_tracker_reports_unavailable_utilisation(guest, db):
    if db.get(IpoORM, "ipo_test") is None:
        db.add(IpoORM(ipo_id="ipo_test", company_name="Test IPO Ltd", symbol="TESTIPO", board="mainboard", status="listed",
                      exchange="NSE", listing_date=date(2026, 10, 6), lead_managers=[], report_text="",
                      payload={"objects_of_issue": [{"use": "Working capital", "amount": "₹124.00 Cr"},
                                                    {"use": "General corporate purposes", "amount": "Remaining amount"},
                                                    {"use": "Issue expenses", "amount": "~₹26.42 Cr"}]},
                      created_at=datetime(2026, 10, 1), updated_at=datetime(2026, 10, 1)))
        db.commit()
    r = guest.get("/api/verify/ipo-proceeds/ipo_test").json()
    items = r["items"]
    assert [i["planned_cr"] for i in items] == ["124.00", None, "26.42"]
    assert [i["planned_status"] for i in items] == ["stated", "not quantified", "approximate"]
    assert all(i["spent"]["status"] == "unavailable" and i["reallocated"]["status"] == "unavailable" for i in items)
    assert r["utilisation_source"] is None
    assert guest.get("/api/verify/ipo-proceeds/nope").status_code == 404
