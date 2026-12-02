"""Audit My Spreadsheet: check a VeriFi XLSX template row by row.

Uploaded workbooks are untrusted input:
* size, entry-count and uncompressed-size limits are checked on the zip
  before openpyxl touches it (zip-bomb guard);
* openpyxl parses XML through defusedxml when installed (it is a dependency);
* formulas are never evaluated - only the value Excel cached when the file was
  last saved is read (data_only=True); a formula without a cached value is
  reported, not computed;
* macros (vbaProject.bin) are never loaded or run (keep_vba=False);
* nothing from the upload is stored on the server.
"""
from __future__ import annotations

import io
import zipfile
from datetime import date
from decimal import Decimal

from sqlalchemy.orm import Session

from app.verify import engine
from app.verify import numbers as N
from app.verify.facts import METRICS, company as find_company, universe
from app.verify.parser import parse_period
from app.verify.periods import long_label

MAX_UPLOAD_BYTES = 2 * 1024 * 1024
MAX_UNCOMPRESSED = 25 * 1024 * 1024
MAX_ENTRIES = 300
MAX_ROWS = 300

HEADERS = ["Company (NSE symbol)", "Metric", "Period", "Basis", "Value", "Unit", "Scope", "Your note"]
METRIC_NAMES = {"revenue": "revenue", "net profit": "net_profit", "profit before tax": "profit_before_tax",
                "diluted eps": "eps_diluted", "basic eps": "eps_basic", "eps (diluted)": "eps_diluted", "eps (basic)": "eps_basic"}
BASIS_NAMES = {"reported": None, "reported value": None, "yoy %": "yoy", "yoy": "yoy", "qoq %": "qoq", "qoq": "qoq"}
UNIT_NAMES = {"₹ crore": "crore", "rs crore": "crore", "crore": "crore", "%": "percent", "percent": "percent",
              "₹ per share": "unit", "rs per share": "unit", "per share": "unit", "₹ lakh crore": "lakh crore"}
STATUS = {
    "supported": ("matches", "Matches the filing"),
    "contradicted": ("wrong", "Wrong value"),
    "insufficient_evidence": ("missing_evidence", "Missing evidence"),
    "missing_context": ("ambiguous", "Ambiguous row"),
    "needs_clarification": ("ambiguous", "Ambiguous row"),
}


class SheetError(Exception):
    pass


def template_bytes() -> bytes:
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill
    from openpyxl.worksheet.datavalidation import DataValidation

    wb = Workbook()
    ws = wb.active
    ws.title = "Figures"
    ws.append(HEADERS)
    for c in ws[1]:
        c.font = Font(bold=True, color="FFFFFF")
        c.fill = PatternFill("solid", fgColor="0A1D23")
    examples = [
        ["INFY", "Revenue", "Q1 FY27", "Reported", 48211, "₹ crore", "Consolidated", "Example row - replace with your own"],
        ["INFY", "Net profit", "Q1 FY27", "YoY %", 12.3, "%", "Consolidated", "Example row"],
        ["TCS", "Diluted EPS", "Q4 FY25", "Reported", 33.79, "₹ per share", "Consolidated", "Example row"],
        ["WIPRO", "Revenue", "Q1 FY27", "QoQ %", "", "%", "Consolidated", "Fill in the value"],
    ]
    for row in examples:
        ws.append(row)
    widths = [22, 16, 14, 12, 14, 14, 14, 36]
    for i, w in enumerate(widths):
        ws.column_dimensions[chr(65 + i)].width = w
    lists = {
        "A": ",".join(c.nse for c in universe()),
        "B": "Revenue,Net profit,Diluted EPS,Basic EPS",
        "D": "Reported,YoY %,QoQ %",
        "F": "₹ crore,%,₹ per share",
        "G": "Consolidated,Standalone",
    }
    for col, values in lists.items():
        dv = DataValidation(type="list", formula1=f'"{values}"', allow_blank=True)
        ws.add_data_validation(dv)
        dv.add(f"{col}2:{col}{MAX_ROWS + 1}")
    help_ws = wb.create_sheet("How to use")
    for line in [
        "VeriFi spreadsheet audit template",
        "",
        "One figure per row on the Figures sheet. Keep the header row unchanged.",
        "Company: NSE symbol of a company VeriFi tracks (" + ", ".join(c.nse for c in universe()) + ").",
        "Metric: Revenue, Net profit (attributable to owners), Diluted EPS or Basic EPS.",
        "Period: Indian fiscal quarter such as Q1 FY27, or FY26 for a full year (revenue and net profit only).",
        "Basis: Reported for the figure itself; YoY % or QoQ % for a percentage change.",
        "Value: a number. Percent cells may be typed as 12.3 or formatted as 12.3%.",
        "Unit: ₹ crore, % or ₹ per share.",
        "Scope: VeriFi holds consolidated results; standalone rows are flagged as missing evidence.",
        "",
        "VeriFi reads only the values saved in the file. Formulas are never evaluated and macros never run.",
    ]:
        help_ws.append([line])
    help_ws.column_dimensions["A"].width = 120
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


def _check_zip(data: bytes) -> None:
    if len(data) > MAX_UPLOAD_BYTES:
        raise SheetError("The file is larger than 2 MB.")
    if not zipfile.is_zipfile(io.BytesIO(data)):
        raise SheetError("That isn't an .xlsx workbook.")
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        infos = z.infolist()
        if len(infos) > MAX_ENTRIES:
            raise SheetError("The workbook has too many internal parts to be a VeriFi template.")
        if sum(i.file_size for i in infos) > MAX_UNCOMPRESSED:
            raise SheetError("The workbook expands to more than 25 MB, so it was rejected.")
        if "xl/workbook.xml" not in {i.filename for i in infos}:
            raise SheetError("That isn't an .xlsx workbook.")


def _cell_decimal(value, number_format: str | None, unit: str | None) -> tuple[Decimal, int] | None:
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        d = N.D(value)
        if unit == "percent" and number_format and "%" in number_format:
            d = d * 100
        d = d.normalize()
        decimals = max(0, -d.as_tuple().exponent)
        return d, decimals
    text = str(value).strip().replace("₹", "").replace("%", "").replace("Rs", "").strip()
    return N.parse_number(text)


def _norm(v) -> str:
    return str(v).strip().lower() if v is not None else ""


def read_rows(data: bytes) -> tuple[list[dict], list[str]]:
    from openpyxl import load_workbook

    _check_zip(data)
    notes = []
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        if any(i.filename.endswith("vbaProject.bin") for i in z.infolist()):
            notes.append("The workbook contains macros. They were ignored and never run.")
    try:
        wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True, keep_vba=False, keep_links=False)
    except Exception as exc:  # noqa: BLE001
        raise SheetError(f"The workbook couldn't be read ({type(exc).__name__}).") from exc
    ws = wb["Figures"] if "Figures" in wb.sheetnames else wb.worksheets[0]
    rows = ws.iter_rows()
    header = next(rows, None)
    if header is None:
        raise SheetError("The Figures sheet is empty.")
    names = [_norm(c.value) for c in header]
    want = [h.lower() for h in HEADERS[:7]]
    if names[:7] != want:
        raise SheetError("The header row doesn't match the VeriFi template. Download the template and keep its first row unchanged.")
    out = []
    for i, row in enumerate(rows, start=2):
        if i > MAX_ROWS + 1:
            notes.append(f"Only the first {MAX_ROWS} rows were audited.")
            break
        cells = list(row)[:8]
        cells += [None] * (8 - len(cells))
        values = [getattr(c, "value", None) for c in cells]
        if all(v in (None, "") for v in values[:7]):
            continue
        out.append({"row": i, "values": values, "value_format": getattr(cells[4], "number_format", None)})
    wb.close()
    return out, notes


def audit_row(db: Session, raw: dict) -> dict:
    sym, metric_name, period_text, basis_name, value, unit_name, scope = raw["values"][:7]
    problems: list[str] = []
    ref = find_company(str(sym).strip()) if sym else None
    if not ref:
        problems.append(f"Company \"{sym or ''}\" isn't a company VeriFi tracks.")
    metric = METRIC_NAMES.get(_norm(metric_name))
    if not metric:
        problems.append(f"Metric \"{metric_name or ''}\" isn't one of Revenue, Net profit, Diluted EPS, Basic EPS.")
    period, hint, _, _ = parse_period(str(period_text or ""))
    if not period:
        problems.append(f"Period \"{period_text or ''}\" is ambiguous; use a fiscal label such as Q1 FY27 or FY26.")
    b_key = _norm(basis_name)
    if b_key not in BASIS_NAMES:
        problems.append(f"Basis \"{basis_name or ''}\" should be Reported, YoY % or QoQ %.")
    basis = BASIS_NAMES.get(b_key)
    unit = UNIT_NAMES.get(_norm(unit_name))
    if unit is None:
        problems.append(f"Unit \"{unit_name or ''}\" should be ₹ crore, % or ₹ per share.")
    num = _cell_decimal(value, raw.get("value_format"), unit)
    if num is None:
        problems.append("No value saved in the cell. VeriFi doesn't evaluate formulas; open and save the file in Excel so a value is stored.")
    if basis and unit not in (None, "percent"):
        problems.append("A YoY/QoQ row needs the unit %.")
    if basis is None and b_key in BASIS_NAMES and unit == "percent":
        problems.append("A Reported row needs ₹ crore or ₹ per share, not %.")
    base = {"row": raw["row"], "input": {"company": sym, "metric": metric_name, "period": period_text, "basis": basis_name,
                                         "value": None if value is None else str(value), "unit": unit_name, "scope": scope}}
    if problems:
        return {**base, "status": "ambiguous", "label": "Ambiguous row", "message": " ".join(problems)}
    val, decimals = num
    kind = "change_pct" if basis else "level"
    spec = {"company": ref.nse, "metric": metric, "metric_hint": None, "metric_unsupported": None, "period": period,
            "period_hint": None, "period_options": [], "scope": _norm(scope) or None,
            "assertions": [{"kind": kind, "basis": basis, "value": str(val), "decimals": decimals, "unit": unit,
                            "currency": "INR", "qualifier": "exact", "direction": None, "text": f"{value} {unit_name}"}],
            "notes": []}
    result = engine.check(db, spec)
    verdict = result.get("verdict") if result.get("status") == "verdict" else "needs_clarification"
    status, label = STATUS[verdict]
    a = (result.get("assertions") or [{}])[0]
    r = a.get("result") or {}
    inputs = r.get("inputs") or []
    doc = next((e for e in result.get("evidence") or []), None)
    message = " ".join(result.get("explanation") or [result.get("headline", "")])
    return {**base, "status": status, "label": label, "message": message,
            "verifi_value": r.get("computed_display"), "formula": r.get("formula"),
            "inputs": inputs, "source_url": doc.get("url") if doc else None,
            "filed_at": doc.get("filed_at") if doc else None, "period_label": long_label(period["type"], date.fromisoformat(period["end"])),
            "sentence": next((x["sentence"] for x in result.get("replacements") or []), None)}


def audit(db: Session, data: bytes) -> dict:
    rows, notes = read_rows(data)
    results = [audit_row(db, r) for r in rows]
    counts: dict[str, int] = {}
    for r in results:
        counts[r["status"]] = counts.get(r["status"], 0) + 1
    return {"rows": results, "counts": counts, "notes": notes}


def annotated_bytes(db: Session, data: bytes) -> bytes:
    """A copy of the uploaded workbook with four VeriFi columns added to the
    Figures sheet. The user's own cells are left as they were."""
    from openpyxl import load_workbook
    from openpyxl.styles import Font, PatternFill

    report = audit(db, data)
    wb = load_workbook(io.BytesIO(data), data_only=False, keep_vba=False, keep_links=False)
    ws = wb["Figures"] if "Figures" in wb.sheetnames else wb.worksheets[0]
    start = 9
    for j, h in enumerate(["VeriFi status", "VeriFi value", "VeriFi explanation", "Source filing"]):
        cell = ws.cell(row=1, column=start + j, value=h)
        cell.font = Font(bold=True)
    fills = {"matches": "D9F2E6", "wrong": "FBDAD6", "missing_evidence": "FCEFD6", "ambiguous": "FCEFD6"}
    for r in report["rows"]:
        ws.cell(row=r["row"], column=start, value=r["label"]).fill = PatternFill("solid", fgColor=fills.get(r["status"], "FFFFFF"))
        ws.cell(row=r["row"], column=start + 1, value=r.get("verifi_value"))
        ws.cell(row=r["row"], column=start + 2, value=r["message"][:1000])
        if r.get("source_url"):
            c = ws.cell(row=r["row"], column=start + 3, value=r["source_url"])
            c.hyperlink = r["source_url"]
    for col, w in zip("IJKL", (18, 22, 80, 60)):
        ws.column_dimensions[col].width = w
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()
