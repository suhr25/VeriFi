"""VeriFi Assistant: the site-wide chatbot.

Every answer is grounded in VeriFi's own data, gathered before the LLM is
called:
* company figures - the database-first answer path (app/answer) plus the
  stored per-quarter facts (app/verify/facts), with filing links;
* claim checks - when the message states a figure, the Verify engine's
  verdict and corrected sentence;
* IPOs - the most relevant excerpt of the stored IPO report (app/rag);
* the app guide - what each part of VeriFi does.

The LLM only phrases the answer and is told to use no number that isn't in
that context. If no LLM is configured, or the call fails, the assistant
replies with the same grounded facts directly, so it never goes silent.
"""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from datetime import date

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.industry.companies import resolve as resolve_companies
from app.storage.models import IpoORM

logger = logging.getLogger("financial_research_agent.chat")

MAX_MESSAGE_CHARS = 2000
MAX_HISTORY = 10
MAX_CONTEXT_CHARS = 7000

def _sectors_line() -> str:
    from app.industry import listings
    from app.industry.universe import get_industry, list_industries

    parts, auto = [], []
    for s in list_industries():
        if s.auto:
            auto.append(s)
            continue
        ind = get_industry(s.id)
        names = ", ".join(c.short_name for c in ind.companies) if ind else ""
        parts.append(f"{s.name} ({s.universe}: {names})")
    line = "; ".join(parts)
    if auto:
        line += (f". Plus {len(auto)} NSE sector dashboards covering {sum(s.company_count for s in auto)} companies "
                 f"({', '.join(s.name for s in auto)})")
    return line + (f". Any of the {listings.count():,} NSE-listed companies can be asked about by name; "
                   "VeriFi fetches its filings on demand")


APP_GUIDE = f"""VeriFi is a financial research website for listed Indian companies, grouped by sector, and mainboard IPOs.
Sectors VeriFi tracks: {_sectors_line()}.
- Industry dashboards (sidebar, one per sector): revenue, profit, margins, growth and rankings from each company's
  consolidated quarterly filing with NSE (XBRL), with cross-checks. Banks are compared on total income, net interest
  income, pre-provision operating margin, cost-to-income and NPAs; insurers on net premium, solvency and expense ratio.
- Company research (sidebar): ask about a company. Figures are answered instantly from stored filings; news, risks,
  strategy and management commentary run a full research report from live sources (takes 3-5 minutes), with each
  claim checked against the passage it came from.
- IPO Centre: every IPO on NSE (mainboard and SME; open, upcoming, closed, listed), searchable by name or symbol, with issue details, subscription by category and an Ask box that answers GMP, listing gains, profit and more from NSE data and cited web sources.
- Verify a claim (/verify, button at the bottom right): paste a claim like "Infosys's profit grew 12% this quarter";
  VeriFi asks about anything ambiguous, gives a verdict (Supported, Missing context, Contradicted, Insufficient
  evidence), shows the formula and the exact filing rows, writes a corrected sentence, and can publish a shareable
  receipt. It also audits an XLSX of figures, breaks revenue growth down by segment and tracks IPO proceeds.
- A browser extension adds "Verify with VeriFi" to the right-click menu for selected text."""

SYSTEM_PROMPT = f"""You are VeriFi Assistant, the chat helper inside VeriFi.

Rules:
1. For every figure (revenue, profit, EPS, margins, growth, IPO amounts, dates of results) use ONLY numbers that appear
   in the CONTEXT block. Never use outside knowledge for figures, recent events or news.
2. If the CONTEXT doesn't contain what was asked, say plainly that VeriFi doesn't hold it, then point to the right
   place: Company research for news, risks, strategy or management commentary (it builds a sourced report); the IPO
   Centre for IPO documents; Verify a claim to check a specific statement.
3. Say which period a figure is for (e.g. Q1 FY27) and that company figures come from the company's consolidated
   filing with NSE. Amounts are in Indian rupees; keep the crore units used in the CONTEXT.
4. When the CONTEXT has a VERIFY RESULT, give its verdict and reasoning faithfully, including any question it asks.
   Never present any text as a quotation from a filing or report; "suggested wording" is VeriFi's, not the company's.
5. Don't compute new figures yourself (differences, ratios, percentages, averages). Use the figures and changes given
   in the CONTEXT; to compare companies, state each one's figure side by side.
6. You may explain financial concepts (what EPS or YoY growth means) in general terms without quoting figures.
7. Never give personal investment advice such as whether to buy or sell; you can describe what the data shows.
8. Be concise: a few short sentences or "-" bullet points, under about 170 words unless asked for detail.
   Use plain text with **bold** for key numbers. No tables, no headings.

APP GUIDE (for questions about using VeriFi):
{APP_GUIDE}"""

FIN_WORDS = re.compile(r"\b(revenue|sales|profit|earnings|eps|margin|growth|grew|income|results?|quarter|q[1-4]|fy\d{2,4}|"
                       r"compare|vs|versus|largest|biggest|top|rank|industry|sector|nifty)\b", re.I)
CLAIM_HINT = re.compile(r"(\d[\d,.]*\s*(%|per\s?cent|crore|cr\b|lakh|billion|million))|(₹|rs\.?\s*\d)", re.I)
INDUSTRY_WORDS = re.compile(r"\b(industry|sector|nifty|all (?:the )?companies|largest|biggest|smallest|top|rank|ranking|"
                            r"leader|fastest|slowest|highest|lowest)\b", re.I)
FOLLOW_UP = re.compile(r"\b(it|its|it's|their|they|them|that|those|same|the company)\b", re.I)
IPO_WORDS = re.compile(r"\b(ipo|listing|listed|prospectus|drhp|rhp|offer document|subscription|subscribed|issue price|"
                       r"price band|anchor|allotment|gmp)\b", re.I)


@dataclass
class Grounding:
    sections: list[tuple[str, str]] = field(default_factory=list)
    sources: list[dict] = field(default_factory=list)
    fallback: list[str] = field(default_factory=list)
    used: list[str] = field(default_factory=list)

    def add(self, title: str, body: str) -> None:
        if body.strip():
            self.sections.append((title, body.strip()))

    def source(self, label: str, url: str | None) -> None:
        if url and all(s["url"] != url for s in self.sources):
            self.sources.append({"label": label, "url": url})

    def render(self) -> str:
        out, used = [], 0
        for title, body in self.sections:
            block = f"### {title}\n{body}"
            if used + len(block) > MAX_CONTEXT_CHARS:
                block = block[: max(0, MAX_CONTEXT_CHARS - used)]
            if not block:
                break
            out.append(block)
            used += len(block)
        return "\n\n".join(out) if out else "(no VeriFi data matched this message)"


def _cr(v) -> str:
    from app.verify import numbers as N

    return N.fmt_crore(N.D(v)) if v is not None else "n/a"


def _company_context(db: Session, g: Grounding, refs, text: str) -> None:
    from app.answer import intent as answer_intent
    from app.answer import service as answer_service
    from app.answer.service import inr, pct
    from app.verify import numbers as N
    from app.verify.facts import FactBook
    from app.verify.periods import long_label

    it = answer_intent.parse(text)
    it.companies = list(refs)
    try:
        ans = answer_service.answer(db, it)
    except Exception:  # noqa: BLE001 - grounding must never break the chat
        logger.exception("Database answer failed inside chat")
        ans = None
    if ans is not None and getattr(ans, "answered", False):
        g.used.append("filings")
        g.fallback.extend(ans.summary)
        lines = [f"Stored quarterly results cover {ans.coverage}."] + [f"- {s}" for s in ans.summary]
        for c in ans.companies:
            if not c.available:
                continue
            lines.append(
                f"- {c.name} ({c.nse}), latest quarter ended {c.latest_quarter}: revenue last 12 months {inr(c.revenue_ttm)}, "
                f"revenue growth YoY (latest quarter) {pct(c.revenue_growth_yoy, True)}, net profit last 12 months "
                f"{inr(c.net_income_ttm)}, profit growth YoY {pct(c.earnings_growth_yoy, True)}, operating margin "
                f"{pct(c.operating_margin)}, net margin {pct(c.profit_margin)}, diluted EPS last 12 months "
                f"{'₹%.2f' % c.eps_ttm if c.eps_ttm is not None else 'n/a'}, share of its sector's revenue {pct(c.revenue_share)}"
                + (f", net interest income last 12 months {inr(c.net_interest_income_ttm)}, cost-to-income {pct(c.cost_to_income)}"
                   if c.net_interest_income_ttm is not None else "")
                + (f", gross NPA {pct(c.gross_npa_pct)}" if c.gross_npa_pct is not None else "")
                + (f", solvency ratio {c.solvency_ratio:.2f}x" if c.solvency_ratio is not None else "") + ".")
        for nse, pf in (ans.period_figures or {}).items():
            lines.append(f"- {nse} requested period {pf.label}: " + (
                f"revenue {inr(pf.revenue)}, net profit {inr(pf.net_income)}" if pf.found else (pf.message or "not stored")))
        g.add("COMPANY FIGURES (database, consolidated NSE filings)", "\n".join(lines))
        if ans.warnings:
            g.add("DATA WARNINGS", "\n".join(ans.warnings))

    for ref in refs[:3]:
        book = FactBook(db, ref.nse)
        rows = []
        for end in book.periods("quarter")[:5]:
            rev, ni, eps = (book.get(m, "quarter", end) for m in ("revenue", "net_profit", "eps_diluted"))
            f = rev or ni
            rows.append(f"- {long_label('quarter', end)}: revenue {_cr(rev.value) if rev else 'n/a'}, net profit "
                        f"{_cr(ni.value) if ni else 'n/a'}, diluted EPS {('₹' + N.plain(N.round_half_up(eps.value, 2))) if eps else 'n/a'}"
                        f"{', filed ' + f.filed_at.date().isoformat() if f and f.filed_at else ''}")
            if f and f.source_url and len(g.sources) < 6:
                g.source(f"{ref.short_name} {long_label('quarter', end).split(' (')[0]} filing (XBRL)", f.source_url)
        for end in book.periods("annual", "revenue")[:1]:
            rev, ni = book.get("revenue", "annual", end), book.get("net_profit", "annual", end)
            rows.append(f"- {long_label('annual', end)}: revenue {_cr(rev.value) if rev else 'n/a'}, net profit {_cr(ni.value) if ni else 'n/a'}")
        if rows:
            g.add(f"{ref.name} ({ref.nse}) QUARTERLY FIGURES (consolidated, net profit = attributable to owners)", "\n".join(rows))


SECTOR_ROWS = 15


def _sectors_named(text: str) -> list:
    """Sectors the question names ("banks", "pharma", "FMCG"), hand-picked first."""
    from app.industry.universe import get_industry, list_industries

    low = text.lower()
    hits = []
    for s in list_industries():
        names = {s.name.lower(), s.short_name.lower()}
        if s.profile == "bank":
            names |= {"banking", "banks"}
        if s.profile == "insurer":
            names |= {"insurance", "insurers"}
        if any(re.search(rf"(?<!\w){re.escape(n)}(?!\w)", low) for n in names if len(n) > 2):
            hits.append(get_industry(s.id))
    return [i for i in hits if i]


def _industry_context(db: Session, g: Grounding, text: str = "") -> None:
    from app.answer.service import inr, pct
    from app.industry.analytics import OPERATING_LABEL, REVENUE_LABEL
    from app.industry.service import IndustryService
    from app.industry.universe import _curated

    # The sectors the question names, else the hand-picked ones - never all
    # ~750 companies, which would drown the answer.
    chosen = _sectors_named(text) or list(_curated())
    for industry in chosen[:4]:
        if industry is None:
            continue
        try:
            snap = IndustryService().get_snapshot(industry.id)  # the dashboard's own figures, cached
        except Exception:  # noqa: BLE001 - grounding must never break the chat
            logger.exception("Sector snapshot failed inside chat for %s", industry.id)
            continue
        cs = sorted((c for c in snap.companies if c.available), key=lambda c: c.revenue_ttm or 0, reverse=True)
        if not cs:
            continue
        top = REVENUE_LABEL.get(industry.profile, "revenue")
        op = OPERATING_LABEL.get(industry.profile, "operating margin")
        rows = []
        for c in cs[:SECTOR_ROWS]:
            bits = [f"{top} last 12 months {inr(c.revenue_ttm)} ({pct(c.revenue_growth_yoy, True)} YoY)",
                    f"net profit {inr(c.net_income_ttm)} ({pct(c.earnings_growth_yoy, True)} YoY)", f"net margin {pct(c.profit_margin)}"]
            if industry.profile == "bank":
                bits += [f"net interest income {inr(c.net_interest_income_ttm)}", f"cost-to-income {pct(c.cost_to_income)}",
                         f"gross NPA {pct(c.gross_npa_pct) if c.gross_npa_pct is not None else 'not stated'}"]
            elif industry.profile == "insurer":
                bits += [f"solvency ratio {f'{c.solvency_ratio:.2f}x' if c.solvency_ratio is not None else 'n/a'} (IRDAI minimum 1.50x)",
                         f"expense of management ratio {pct(c.expense_ratio)}"]
            else:
                bits.append(f"{op} {pct(c.operating_margin)}")
            rows.append(f"- {c.name} ({c.nse}), latest quarter {c.latest_quarter}: " + ", ".join(bits))
        if "industry" not in g.used:
            g.used.append("industry")
        more = f"\n- ... and {len(cs) - SECTOR_ROWS} smaller companies (all on the {industry.name} dashboard)" if len(cs) > SECTOR_ROWS else ""
        g.add(f"{industry.name.upper()} ({industry.universe}) - PER COMPANY, LARGEST FIRST (from quarterly filings)",
              "\n".join(rows) + more)


def _verify_context(db: Session, g: Grounding, text: str) -> None:
    from app.verify import engine
    from app.verify.parser import parse_claim

    spec = parse_claim(text)
    if not spec.get("company") or not spec.get("assertions") or not any(a.get("value") for a in spec["assertions"]):
        return
    try:
        r = engine.check(db, spec)
    except Exception:  # noqa: BLE001
        logger.exception("Verify engine failed inside chat")
        return
    g.used.append("verify")
    if r["status"] == "needs_clarification":
        body = "Status: needs clarification before a verdict.\n" + "\n".join(
            f"- {q['prompt']} ({q['why']}) Options: " + "; ".join(o["label"] for o in q["options"][:6]) for q in r["questions"])
        g.fallback.append("Before I can check that claim: " + " ".join(q["prompt"] + " " + q["why"] for q in r["questions"]))
    else:
        body = f"Verdict: {r['verdict_label']}. {r['headline']}\n" + "\n".join(f"- {e}" for e in r["explanation"])
        if r.get("replacements"):
            body += "\nVeriFi's suggested wording (written by VeriFi, not quoted from the filing):\n" + "\n".join(f"- {x['label']}: {x['sentence']}" for x in r["replacements"])
        g.fallback.append(f"Verdict: {r['verdict_label']}. " + " ".join(r["explanation"][:2]))
    g.add("VERIFY RESULT for the claim in the user's message", body)
    g.source("Check this claim step by step on Verify", "/verify")


def _ipo_context(db: Session, g: Grounding, text: str) -> None:
    from app.rag import retrieve_relevant_text

    ipos = db.scalars(select(IpoORM)).all()
    if not ipos:
        return
    low = text.lower()
    named = [i for i in ipos if i.company_name.lower().split(" ")[0] in low or i.symbol.lower() in low.split()]
    if not named and not IPO_WORDS.search(text):
        return
    chosen = named or (ipos if len(ipos) == 1 else [])
    if not chosen:
        g.add("IPOs VeriFi holds", "\n".join(f"- {i.company_name} ({i.symbol}), status {i.status}" for i in ipos))
        return
    ipo = chosen[0]
    g.used.append(f"ipo:{ipo.ipo_id}")
    facts = (f"{ipo.company_name} ({ipo.symbol}), {ipo.board} IPO, status {ipo.status}, exchange {ipo.exchange}; open "
             f"{ipo.open_date or 'n/a'}, close {ipo.close_date or 'n/a'}, listing {ipo.listing_date or 'n/a'}; price band "
             f"₹{ipo.price_band_low or '?'}-{ipo.price_band_high or '?'}; lot size {ipo.lot_size or 'n/a'}; issue size "
             f"₹{ipo.issue_size_cr or 'n/a'} crore (fresh issue ₹{ipo.fresh_issue_cr or 'n/a'} crore, offer for sale "
             f"₹{ipo.ofs_cr or 'n/a'} crore); registrar {ipo.registrar or 'n/a'}; lead managers "
             f"{', '.join(ipo.lead_managers or []) or 'n/a'}.")
    g.add("IPO LISTING DETAILS (VeriFi IPO Centre)", facts)
    if ipo.report_text:
        g.add(f"IPO REPORT EXCERPT - {ipo.company_name} (sections joined by [...])",
              retrieve_relevant_text(ipo.report_text, text, max_chars=4500))
    g.fallback.append(facts)
    g.source(f"{ipo.company_name} in the IPO Centre", "/")


def build_grounding(db: Session, messages: list[dict]) -> Grounding:
    g = Grounding()
    user_turns = [m["content"] for m in messages if m["role"] == "user"]
    current = user_turns[-1]
    resolved = resolve_companies(current)
    refs = resolved.companies
    if not refs and not resolved.ambiguous and (FIN_WORDS.search(current) or FOLLOW_UP.search(current)):
        for earlier in reversed(user_turns[:-1][-3:]):  # follow-ups like "and its margin?"
            refs = resolve_companies(earlier).companies
            if refs:
                break
    if resolved.ambiguous:
        from app.industry import listings

        d = listings.directory()
        g.add("AMBIGUOUS COMPANY NAME - ask the user which one they mean before giving any figures",
              "\n".join(f'- "{m.phrase}" could be: ' + "; ".join(f"{d.companies[s].name} ({s})" for s in m.symbols)
                        for m in resolved.ambiguous))
        g.fallback.extend(f'"{m.phrase}" could be several listed companies: '
                          + ", ".join(d.companies[s].name for s in m.symbols[:5]) + ". Which one do you mean?"
                          for m in resolved.ambiguous)
    if refs:
        _company_context(db, g, refs[:3], current)
    if CLAIM_HINT.search(current) and refs:
        _verify_context(db, g, current)
    named_sectors = _sectors_named(current)
    if INDUSTRY_WORDS.search(current) or named_sectors or (not refs and not resolved.ambiguous and FIN_WORDS.search(current)):
        _industry_context(db, g, current)
    _ipo_context(db, g, current)
    return g


def _transcript(messages: list[dict]) -> str:
    lines = []
    for m in messages[:-1]:
        who = "User" if m["role"] == "user" else "Assistant"
        lines.append(f"{who}: {m['content'][:800]}")
    return "\n".join(lines)


def _fallback_reply(g: Grounding, llm_problem: str) -> str:
    if g.fallback:
        return " ".join(g.fallback[:6]) + f"\n\n({llm_problem} - this reply is VeriFi's stored data without AI wording.)"
    return (f"{llm_problem}, so I can only answer from VeriFi's stored data, and nothing stored matched that. Try naming a "
            "company listed on NSE (for example \"Infosys revenue Q1 FY27\"), the IPO Centre, or Verify a claim.")


def chat(db: Session, messages: list[dict]) -> dict:
    from app.llm import get_llm_provider

    messages = [{"role": m["role"], "content": m["content"].strip()[:MAX_MESSAGE_CHARS]}
                for m in messages if m.get("role") in ("user", "assistant") and (m.get("content") or "").strip()][-MAX_HISTORY:]
    if not messages or messages[-1]["role"] != "user":
        raise ValueError("The last message must be from the user.")
    g = build_grounding(db, messages)
    context = g.render()
    history = _transcript(messages)
    user_prompt = (f"Today is {date.today():%d %b %Y}.\n\nCONTEXT (VeriFi data - the only allowed source of figures):\n{context}\n\n"
                   + (f"CONVERSATION SO FAR:\n{history}\n\n" if history else "")
                   + f"USER'S MESSAGE:\n{messages[-1]['content']}\n\n"
                   + "REMINDER: quote figures exactly as they appear in the CONTEXT; do not calculate differences, ratios or "
                     "percentages yourself, and do not give reasons or explanations that the CONTEXT doesn't state.")
    llm = get_llm_provider()
    if llm is None:
        return {"reply": _fallback_reply(g, "The AI model isn't configured"), "sources": g.sources, "grounded_on": g.used, "llm": False}
    try:
        reply = llm.complete(SYSTEM_PROMPT, user_prompt, max_tokens=700, temperature=0.2).strip()
    except Exception as exc:  # noqa: BLE001
        logger.warning("Chat LLM call failed: %s", exc)
        return {"reply": _fallback_reply(g, "The AI model didn't respond just now"), "sources": g.sources, "grounded_on": g.used, "llm": False}
    if not reply:
        return {"reply": _fallback_reply(g, "The AI model returned an empty reply"), "sources": g.sources, "grounded_on": g.used, "llm": False}
    return {"reply": reply, "sources": g.sources, "grounded_on": g.used, "llm": True}
