"""Claim verification against VeriFi's stored, verified filing facts.

Input is a claim spec (app.verify.parser.parse_claim, possibly edited by the
user). Output is one of four verdicts - supported, missing_context,
contradicted, insufficient_evidence - or, before any verdict, a list of
questions when an ambiguity could change the result.
"""
from __future__ import annotations

import copy
from datetime import date
from decimal import Decimal

from sqlalchemy.orm import Session

from app.verify import numbers as N
from app.verify import sources
from app.verify.facts import METRICS, Fact, FactBook, company as find_company
from app.verify.periods import BASIS_SHORT, BASIS_TEXT, fmt_date, long_label, prior_period, short_label

VERDICTS = {
    "supported": "Supported",
    "missing_context": "Missing context",
    "contradicted": "Contradicted",
    "insufficient_evidence": "Insufficient evidence",
}
METRIC_OPTIONS = {
    "profit": ["net_profit", "profit_before_tax"],
    "earnings": ["net_profit", "eps_diluted", "eps_basic", "profit_before_tax"],
    "eps": ["eps_diluted", "eps_basic"],
}
CHANGE_KINDS = ("change_pct", "change_abs", "direction")


def _d(value: str | None) -> date | None:
    return date.fromisoformat(value) if value else None


def _question(field: str, prompt: str, options: list[dict], why: str) -> dict:
    return {"field": field, "prompt": prompt, "why": why, "options": options}


def _period_option(ptype: str, end: date, latest: date | None) -> dict:
    label = long_label(ptype, end) + (" - latest stored filing" if end == latest else "")
    return {"value": {"type": ptype, "end": end.isoformat()}, "label": label}


def questions_for(spec: dict, book: FactBook | None) -> list[dict]:
    qs: list[dict] = []
    if not spec.get("company"):
        options = spec.get("company_options") or []
        phrase = spec.get("company_phrase")
        if options:
            qs.append(_question("company", f"Which company does \"{phrase}\" mean?",
                                [{"value": o["symbol"], "label": f"{o['name']} ({o['symbol']})"} for o in options],
                                f"Several NSE-listed companies go by \"{phrase}\", and each has different figures."))
        else:
            why = (f"VeriFi couldn't match \"{phrase}\" to a company listed on NSE." if phrase else
                   "VeriFi couldn't find the name of a company listed on NSE in the claim.")
            qs.append(_question("company", "Which company is the claim about?", [],
                                why + " Verify checks any NSE-listed Indian company against its own exchange filings; companies "
                                "listed only abroad, or not listed at all, can't be checked."))
            qs[-1]["help"] = "Type the company's name or NSE symbol in the Company field, then re-check."
    metric = spec.get("metric")
    if not metric and not spec.get("metric_unsupported"):
        hint = spec.get("metric_hint")
        keys = METRIC_OPTIONS.get(hint, list(METRICS))
        why = {"profit": "\"Profit\" can mean net profit or profit before tax, and they give different answers.",
               "earnings": "\"Earnings\" can mean net profit or earnings per share.",
               "eps": "Basic and diluted EPS differ, and the claim doesn't say which."}.get(hint, "The claim doesn't name a metric VeriFi recognises.")
        qs.append(_question("metric", "Which figure does the claim refer to?",
                            [{"value": k, "label": METRICS[k]["label"]} for k in keys], why))
    if not spec.get("period"):
        hint, options = spec.get("period_hint"), spec.get("period_options") or []
        latest = book.latest("quarter") if book else None
        opts: list[dict] = []
        if options and "end" in options[0]:
            opts = [{"value": {"type": o["type"], "end": o["end"]},
                     "label": f"{long_label(o['type'], _d(o['end']))} - {o['why']}"} for o in options]
            why = f"\"{hint}\" could be a calendar or an Indian fiscal quarter, which are six months apart."
        else:
            month = options[0].get("month") if options else None
            if book:
                for end in book.periods("quarter"):
                    if month is None or end.month == month:
                        opts.append(_period_option("quarter", end, latest))
                if metric in (None, "revenue", "net_profit") and not month:
                    opts += [_period_option("annual", end, None) for end in book.periods("annual")]
            why = (f"\"{hint}\" depends on when the claim was written; VeriFi won't assume it means the latest filing."
                   if hint else "The claim doesn't say which period it covers.")
        qs.append(_question("period", "Which period does the claim refer to?", opts, why))
    if not spec.get("assertions"):
        qs.append(_question("assertions", "What figure does the claim state?", [],
                            "No number or direction of change was found in the claim. Add the stated value below."))
    for i, a in enumerate(spec.get("assertions") or []):
        if a["kind"] in ("level", "change_abs") and metric and METRICS[metric]["unit"] == "INR" and a.get("unit") == "unit":
            qs.append(_question(f"assertions.{i}.unit", f"What unit is \"{a.get('text')}\" in?",
                                [{"value": u, "label": u} for u in ("crore", "lakh crore", "million", "billion", "unit")],
                                "Company-level amounts are almost never stated in single rupees; the unit changes the answer by orders of magnitude."))
        if a["kind"] in ("level", "change_abs") and a.get("unit") in ("million", "billion", "trillion", "thousand") and not a.get("currency"):
            qs.append(_question(f"assertions.{i}.currency", f"Which currency is \"{a.get('text')}\" in?",
                                [{"value": "INR", "label": "Indian rupees"}, {"value": "USD", "label": "US dollars"}],
                                "Indian companies, especially exporters, are often quoted in both rupees and dollars."))
    return qs


class Evaluator:
    def __init__(self, db: Session, spec: dict, book: FactBook, fetch_sources: bool):
        self.db, self.spec, self.book, self.fetch = db, spec, book, fetch_sources
        self.ref = find_company(spec["company"])
        self.metric = spec["metric"]
        self.m = METRICS[self.metric]
        self.ptype = spec["period"]["type"]
        self.pend = _d(spec["period"]["end"])
        self.facts_used: dict[str, Fact] = {}

    # -- helpers -------------------------------------------------------------
    def fmt(self, value: Decimal, decimals: int = 0) -> str:
        return N.fmt_amount(value, self.m["unit"], decimals)

    def _input(self, f: Fact, role: str) -> dict:
        self.facts_used[f"{f.document_id}:{f.metric}:{f.period_type}:{f.period_end}"] = f
        kind = "reconciled" if f.status == "corrected" else "source_reported"
        return {
            "role": role, "kind": kind, "metric": self.metric, "label": f"{self.m['label']}, {short_label(f.period_type, f.period_end)}",
            "value": N.plain(f.value), "display": self.fmt(f.value, 2 if self.m["unit"] == "INR_per_share" else 0),
            "unit": f.unit, "period_type": f.period_type, "period_start": f.period_start.isoformat() if f.period_start else None,
            "period_end": f.period_end.isoformat(), "document_id": f.document_id, "filed_at": f.filed_at.isoformat() if f.filed_at else None,
            "note": f.note,
        }

    def _like_for_like(self, cur: Fact, prior: Fact) -> str | None:
        if cur.consolidated != prior.consolidated:
            return "one figure is consolidated and the other standalone"
        if cur.unit != prior.unit:
            return f"the units differ ({cur.unit} vs {prior.unit})"
        if cur.period_start and prior.period_start:
            a, b = (cur.period_end - cur.period_start).days, (prior.period_end - prior.period_start).days
            lo, hi = (80, 100) if self.ptype == "quarter" else (355, 370)
            if not (lo <= a <= hi and lo <= b <= hi):
                return f"the periods are not the same length ({a + 1} and {b + 1} days)"
        return None

    def _missing(self, ptype: str, end: date) -> str:
        stored = self.book.periods(ptype, self.metric)
        have = ", ".join(short_label(ptype, p) for p in stored[:8]) or "none"
        return (f"VeriFi has no stored {self.m['short']} figure for {self.ref.short_name} for {long_label(ptype, end)}. "
                f"Stored {'quarters' if ptype == 'quarter' else 'years'}: {have}.")

    def _source_step(self, f: Fact) -> Decimal | None:
        ev = sources.evidence_for(self.db, f.document_id, self.metric, f.period_start, f.period_end, f.period_type, fetch=False)
        for row in ev.get("rows", []):
            st = N.xbrl_decimals_step(row.get("decimals"))
            if st is not None:
                return st
        return None

    def _compare_amount(self, computed_base: Decimal, a: dict, f: Fact | None) -> tuple[bool, str, list[str], Decimal]:
        """computed_base is in rupees (or rupees per share)."""
        notes: list[str] = []
        unit = a.get("unit") or "unit"
        mult = N.MULTIPLIERS.get(unit, Decimal(1))
        in_unit = N.divide(computed_base, mult)
        decimals = int(a.get("decimals") or 0)
        stated = Decimal(a["value"])
        src_step = self._source_step(f) if f is not None else None
        if src_step is not None:
            step_in_unit = N.divide(src_step, mult)
            if step_in_unit > N.step(decimals):
                coarse = max(0, -step_in_unit.normalize().as_tuple().exponent)
                notes.append(f"The filing states this figure to the nearest {self.fmt(src_step) if self.m['unit'] == 'INR' else src_step}, "
                             f"so the claim is checked at that precision ({coarse} decimal place{'s' if coarse != 1 else ''} in {unit}).")
                decimals = coarse
                stated = N.round_half_up(stated, coarse)
        holds, rule = N.compare(in_unit, stated, decimals, a.get("qualifier") or "exact")
        return holds, rule, notes, in_unit

    # -- assertions ----------------------------------------------------------
    def level(self, a: dict) -> dict:
        cur = self.book.get(self.metric, self.ptype, self.pend)
        if cur is None:
            return {"status": "insufficient_evidence", "reason": self._missing(self.ptype, self.pend)}
        if a.get("currency") not in (None, "INR"):
            return {"status": "insufficient_evidence", "inputs": [self._input(cur, "reported")],
                    "reason": f"The claim is in {a['currency']}; the filing reports in Indian rupees and VeriFi does not convert "
                              "currencies, because the exchange rate chosen changes the answer."}
        if self.m["unit"] == "INR_per_share" and a.get("unit") not in (None, "unit"):
            return {"status": "insufficient_evidence", "inputs": [self._input(cur, "reported")],
                    "reason": f"EPS is a per-share figure; the claim states it in {a['unit']}, which isn't comparable."}
        holds, rule, notes, in_unit = self._compare_amount(cur.value, a, cur)
        unit = a.get("unit") or "unit"
        return {
            "status": "supported" if holds else "contradicted",
            "computed": N.plain(in_unit), "computed_display": self.fmt(cur.value, 2 if self.m["unit"] == "INR_per_share" else 0),
            "rule": rule, "notes": notes, "inputs": [self._input(cur, "reported")],
            "formula": "Reported value" + (f" ÷ {N.plain(N.MULTIPLIERS[unit])} (rupees per {unit})" if unit not in ("unit",) else ""),
            "sentence": self.sentence_level(cur),
        }

    def change(self, a: dict, basis: str) -> dict:
        cur = self.book.get(self.metric, self.ptype, self.pend)
        if cur is None:
            return {"status": "insufficient_evidence", "basis": basis, "reason": self._missing(self.ptype, self.pend)}
        prior_end = prior_period(self.ptype, self.pend, basis)
        if prior_end is None:
            return {"status": "insufficient_evidence", "basis": basis, "inputs": [self._input(cur, "current")],
                    "reason": "A quarter-on-quarter comparison doesn't apply to a full fiscal year."}
        prior = self.book.get(self.metric, self.ptype, prior_end)
        if prior is None:
            return {"status": "insufficient_evidence", "basis": basis, "inputs": [self._input(cur, "current")],
                    "reason": f"A {BASIS_TEXT[basis]} comparison needs {long_label(self.ptype, prior_end)}. " + self._missing(self.ptype, prior_end)}
        mismatch = self._like_for_like(cur, prior)
        inputs = [self._input(cur, "current"), self._input(prior, "prior")]
        if mismatch:
            return {"status": "insufficient_evidence", "basis": basis, "inputs": inputs,
                    "reason": f"The two figures aren't like-for-like: {mismatch}."}
        delta = cur.value - prior.value
        if a["kind"] == "change_abs":
            if a.get("currency") not in (None, "INR"):
                return {"status": "insufficient_evidence", "basis": basis, "inputs": inputs,
                        "reason": f"The claim is in {a['currency']}; filings report in rupees and VeriFi does not convert currencies."}
            magnitude, sign_ok = self._direction_view(delta, a)
            holds, rule, notes, in_unit = self._compare_amount(magnitude, a, cur)
            ok = holds and sign_ok
            return {"status": "supported" if ok else "contradicted", "basis": basis, "computed": N.plain(delta),
                    "computed_display": ("+" if delta > 0 else "-" if delta < 0 else "") + self.fmt(abs(delta), 2 if self.m["unit"] == "INR_per_share" else 0),
                    "rule": rule, "notes": notes + ([] if sign_ok else [self._sign_note(delta, a)]), "inputs": inputs,
                    "formula": "Current − Prior", "sentence": self.sentence_change(cur, prior, basis, None, 1)}
        if prior.value <= 0:
            return {"status": "insufficient_evidence", "basis": basis, "inputs": inputs,
                    "reason": f"The {BASIS_TEXT[basis]} base ({self.fmt(prior.value)}) is {'zero' if prior.value == 0 else 'negative'}, "
                              "so a percentage change isn't meaningful."}
        pct = N.pct_change(cur.value, prior.value)
        decimals = max(1, int(a.get("decimals") or 0))
        if a["kind"] == "direction":
            want = a.get("direction")
            ok = (pct > 0) if want == "up" else (pct < 0)
            return {"status": "supported" if ok else "contradicted", "basis": basis, "computed": N.plain(pct),
                    "computed_display": N.fmt_pct(pct, 2), "rule": f"needs a {'rise' if want == 'up' else 'fall'}",
                    "notes": [], "inputs": inputs, "formula": "(Current − Prior) ÷ Prior × 100",
                    "sentence": self.sentence_change(cur, prior, basis, pct, decimals)}
        magnitude, sign_ok = self._direction_view(pct, a)
        holds, rule = N.compare(magnitude, Decimal(a["value"]), int(a.get("decimals") or 0), a.get("qualifier") or "exact")
        ok = holds and sign_ok
        return {"status": "supported" if ok else "contradicted", "basis": basis, "computed": N.plain(pct),
                "computed_display": N.fmt_pct(pct, 2), "rule": rule, "notes": [] if sign_ok else [self._sign_note(pct, a)],
                "inputs": inputs, "formula": "(Current − Prior) ÷ Prior × 100",
                "sentence": self.sentence_change(cur, prior, basis, pct, decimals)}

    def _direction_view(self, value: Decimal, a: dict) -> tuple[Decimal, bool]:
        """Claims state magnitudes with a verb ("fell 8%"). Compare magnitudes
        and check the sign separately."""
        d = a.get("direction")
        if d == "up":
            return value, value >= 0
        if d == "down":
            return -value, value <= 0
        return value, True

    def _sign_note(self, value: Decimal, a: dict) -> str:
        return (f"The claim says the figure {'rose' if a.get('direction') == 'up' else 'fell'}, but it "
                f"{'fell' if value < 0 else 'rose'}.")

    # -- sentences -----------------------------------------------------------
    def _scope_word(self) -> str:
        return "consolidated "

    def sentence_level(self, cur: Fact) -> str:
        dec = 2 if self.m["unit"] == "INR_per_share" else 0
        when = long_label(self.ptype, self.pend)
        filed = f", according to its exchange filing dated {fmt_date(cur.filed_at.date())}" if cur.filed_at else ""
        return f"{self.ref.short_name}'s {self._scope_word()}{self.m['short']} was {self.fmt(cur.value, dec)} in {when}{filed}."

    def sentence_change(self, cur: Fact, prior: Fact, basis: str, pct: Decimal | None, decimals: int) -> str:
        dec = 2 if self.m["unit"] == "INR_per_share" else 0
        delta = cur.value - prior.value
        verb = "rose" if delta > 0 else "fell" if delta < 0 else "was unchanged"
        size = f" {N.fmt_pct(abs(pct), decimals, signed=False)}" if pct is not None and delta != 0 else \
            (f" by {self.fmt(abs(delta), dec)}" if delta != 0 else "")
        filed = f", according to its exchange filing dated {fmt_date(cur.filed_at.date())}" if cur.filed_at else ""
        return (f"{self.ref.short_name}'s {self._scope_word()}{self.m['short']} {verb}{size} {BASIS_TEXT[basis]} to "
                f"{self.fmt(cur.value, dec)} in {long_label(self.ptype, self.pend)}, from {self.fmt(prior.value, dec)} in "
                f"{short_label(self.ptype, prior.period_end)}{filed}.")


def _fact_evidence(db: Session, doc_id: str, metric: str, f: Fact, fetch: bool) -> dict:
    src = sources.evidence_for(db, doc_id, metric, f.period_start, f.period_end, f.period_type, fetch=fetch)
    rows = src.get("rows") or []
    check = None
    if rows:
        try:
            filed = Decimal(rows[0]["raw_value"])
        except Exception:  # noqa: BLE001
            filed = None
        if filed is not None:
            if filed == f.value:
                check = {"status": "matches", "text": f"The filing's {rows[0]['element']} row equals the stored value."}
            elif f.status == "corrected":
                check = {"status": "reconciled", "text": "The filing's owners-of-parent tag disagrees with its own total profit less "
                                                         "minority interest; VeriFi uses the arithmetic figure. " + (f.note or "")}
            else:
                check = {"status": "differs", "text": f"The filing row ({N.plain(filed)}) differs from the stored value ({N.plain(f.value)})."}
    return {"metric": metric, "period_type": f.period_type, "period_end": f.period_end.isoformat(), "value": N.plain(f.value),
            "status": f.status, "note": f.note, "source": src, "reconciliation": check}


def _merge_status(statuses: list[str]) -> str:
    if "contradicted" in statuses:
        return "contradicted"
    if "missing_context" in statuses:
        return "missing_context"
    if "insufficient_evidence" in statuses:
        return "insufficient_evidence"
    return "supported"


def _describe(a: dict, r: dict) -> str:
    basis = r.get("basis")
    on = f" {BASIS_TEXT[basis]}" if basis else ""
    if r["status"] == "insufficient_evidence":
        return r.get("reason", "")
    if a["kind"] == "level":
        return f"The filing reports {r['computed_display']}; the claim states {a['text']} ({r['rule']})."
    if a["kind"] == "direction":
        return f"The change{on} was {r['computed_display']}; the claim says it {'rose' if a['direction'] == 'up' else 'fell'}."
    return f"The change{on} was {r['computed_display']}; the claim states {a['text']} ({r['rule']})."


def check(db: Session, spec: dict, *, fetch_sources: bool = False) -> dict:
    spec = copy.deepcopy(spec)
    spec.setdefault("assertions", [])
    ref = find_company(spec.get("company"))
    if spec.get("company") and ref is None:
        spec["company_phrase"] = spec.get("company_phrase") or spec["company"]
        spec["company"] = None
    elif ref:
        spec["company"] = ref.nse  # a name typed in the company field becomes its symbol
        spec["company_options"] = []
    book = FactBook(db, ref.nse) if ref else None
    base = {"spec": spec, "notes": list(spec.get("notes") or [])}

    if ref and not book.facts:
        return {**base, "status": "verdict", "verdict": "insufficient_evidence", "verdict_label": VERDICTS["insufficient_evidence"],
                "headline": f"VeriFi couldn't find quarterly results for {ref.name} on NSE.",
                "explanation": [f"{ref.name} ({ref.nse}) is listed on NSE, but VeriFi found no quarterly financial results it could read "
                                "in the exchange's integrated filings. Recently listed companies, and some that report in older formats, "
                                "don't have them yet - so there is nothing to check this claim against."],
                "assertions": [], "evidence": [], "replacements": [], "assumptions": [], "rounding": N.__doc__}

    if spec.get("metric_unsupported") and not spec.get("metric") and ref:
        return {**base, "status": "verdict", "verdict": "insufficient_evidence", "verdict_label": VERDICTS["insufficient_evidence"],
                "headline": f"VeriFi can't check \"{spec['metric_unsupported']}\" yet.",
                "explanation": [f"The claim is about {spec['metric_unsupported']}. Verify with VeriFi currently checks revenue, net profit, "
                                "profit before tax and EPS from exchange filings. If the claim is really about one of those, pick it in the metric field."],
                "assertions": [], "evidence": [], "replacements": [], "assumptions": [], "rounding": N.__doc__}

    # EPS without basic/diluted: only resolve automatically when both readings agree.
    if not spec.get("metric") and spec.get("metric_hint") == "eps" and ref and spec.get("period") and spec.get("assertions"):
        results = [check(db, {**spec, "metric": k, "metric_hint": None}, fetch_sources=fetch_sources) for k in ("eps_diluted", "eps_basic")]
        if all(r.get("status") == "verdict" for r in results) and results[0]["verdict"] == results[1]["verdict"]:
            out = results[0]
            out["assumptions"].append("The claim says EPS without saying basic or diluted. Both give the same verdict, so the diluted "
                                      "figure is shown; switch the metric field to see basic EPS.")
            out["spec"]["metric_hint"] = "eps"
            return out

    questions = questions_for(spec, book)
    if questions:
        return {**base, "status": "needs_clarification", "questions": questions,
                "headline": "VeriFi needs one more detail before it can give a verdict.",
                "explanation": ["Each question below could change the result, so VeriFi asks instead of assuming."]}

    assumptions: list[str] = []
    if spec.get("scope") == "standalone":
        return {**base, "status": "verdict", "verdict": "insufficient_evidence", "verdict_label": VERDICTS["insufficient_evidence"],
                "headline": "VeriFi only holds consolidated results.",
                "explanation": [f"The claim is about standalone results. VeriFi stores {ref.short_name}'s consolidated filings only, and "
                                "standalone and consolidated figures can differ widely, so it can't check this claim."],
                "assertions": [], "evidence": [], "replacements": [], "assumptions": [], "rounding": N.__doc__}
    if not spec.get("scope"):
        assumptions.append("The claim doesn't say standalone or consolidated. VeriFi compares consolidated results, the figures "
                           "companies headline; edit the scope field if the claim meant standalone.")
    if spec["metric"] == "net_profit":
        assumptions.append("Net profit means profit attributable to owners of the parent (after minority interest), as filed.")

    ev = Evaluator(db, spec, book, fetch_sources)
    out_assertions = []
    for a in spec["assertions"]:
        if a["kind"] == "level":
            r = ev.level(a)
            out_assertions.append({"assertion": a, "status": r["status"], "result": r, "explanation": _describe(a, r)})
            continue
        if a.get("basis"):
            r = ev.change(a, a["basis"])
            item = {"assertion": a, "status": r["status"], "result": r, "explanation": _describe(a, r)}
            if r["status"] == "contradicted" and ev.ptype == "quarter":
                other = "qoq" if a["basis"] == "yoy" else "yoy"
                alt = ev.change(a, other)
                item["alternate"] = {"result": alt, "explanation": _describe(a, alt)}
                if alt["status"] == "supported":
                    item["explanation"] += (f" The figure would match on a {BASIS_TEXT[other]} basis ({alt['computed_display']}), "
                                            f"but the claim explicitly says {BASIS_TEXT[a['basis']]}.")
            out_assertions.append(item)
            continue
        readings = [ev.change(a, b) for b in ("yoy", "qoq")]
        statuses = {r["status"] for r in readings}
        status = readings[0]["status"] if len(statuses) == 1 else "missing_context"
        out_assertions.append({
            "assertion": a, "status": status, "conditional": True,
            "interpretations": [{"basis": r["basis"], "status": r["status"], "result": r, "explanation": _describe(a, r)} for r in readings],
            "explanation": ("The claim doesn't say what the change is measured against. "
                            + " ".join(f"If it means {BASIS_TEXT[r['basis']]}: {VERDICTS[r['status']].lower()} - {_describe(a, r)}" for r in readings)),
        })

    verdict = _merge_status([x["status"] for x in out_assertions])
    company_period = f"{ref.short_name}, {ev.m['short']}, {long_label(ev.ptype, ev.pend)}"
    headline = {
        "supported": f"Supported by {ref.short_name}'s exchange filing.",
        "contradicted": f"The filing doesn't support this claim.",
        "missing_context": "True or false depending on a detail the claim leaves out.",
        "insufficient_evidence": "VeriFi doesn't hold enough evidence to decide.",
    }[verdict]
    if verdict == "missing_context":
        assumptions.append("Pick a comparison basis in the fields above to get a single verdict.")

    replacements: list[dict] = []
    for x in out_assertions:
        if x.get("conditional"):
            for i in x["interpretations"]:
                if i["result"].get("sentence"):
                    replacements.append({"label": f"If the claim means {BASIS_TEXT[i['basis']]}", "sentence": i["result"]["sentence"]})
        elif x["result"].get("sentence") and x["status"] in ("supported", "contradicted"):
            replacements.append({"label": "Precise version" if x["status"] == "supported" else "Corrected sentence",
                                 "sentence": x["result"]["sentence"]})
    seen, unique = set(), []
    for r in replacements:
        if r["sentence"] not in seen:
            seen.add(r["sentence"])
            unique.append(r)

    evidence = []
    docs: dict[str, list[Fact]] = {}
    for f in ev.facts_used.values():
        docs.setdefault(f.document_id, []).append(f)
    for doc_id, facts in sorted(docs.items(), key=lambda kv: kv[1][0].period_end, reverse=True):
        f0 = facts[0]
        evidence.append({
            "document_id": doc_id, "title": f"{ref.name} - consolidated financial results, {long_label('quarter', f0.period_end) if f0.period_type == 'quarter' else 'quarter ended ' + fmt_date(f0.period_end)}",
            "period_end": f0.period_end.isoformat(), "filed_at": f0.filed_at.isoformat() if f0.filed_at else None,
            "audited": f0.audited, "revision": f0.revision, "url": f0.source_url, "origin": f0.origin,
            "facts": [_fact_evidence(db, doc_id, ev.metric, f, fetch_sources) for f in facts],
        })

    explanation = [x["explanation"] for x in out_assertions]
    notes = [n for x in out_assertions for n in (x.get("result", {}).get("notes") or [])]
    return {
        **base, "status": "verdict", "verdict": verdict, "verdict_label": VERDICTS[verdict], "headline": headline,
        "subject": company_period, "explanation": explanation + notes, "assertions": out_assertions,
        "evidence": evidence, "replacements": unique, "assumptions": assumptions, "rounding": N.__doc__,
    }


def verify_text(db: Session, text: str, overrides: dict | None = None, *, fetch_sources: bool = False) -> dict:
    from app.verify.parser import parse_claim

    spec = parse_claim(text)
    if overrides:
        spec.update({k: v for k, v in overrides.items() if k in spec or k in ("company", "metric", "period", "scope", "assertions")})
    return check(db, spec, fetch_sources=fetch_sources)
