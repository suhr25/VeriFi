"""Every IPO on NSE - open, upcoming, closed and listed, mainboard and SME -
straight from the exchange, plus an Ask box for any of them.

* catalog(): NSE's current, forthcoming and past issues (about 1,400 company
  IPOs), merged and cached. Debt, REIT and InvIT issues are left out.
* detail(symbol): the exchange's issue page for one IPO - price band, lot,
  issue size, lead managers, registrar, prospectus links and subscription by
  investor category - plus stored quarterly results once the company is listed.
* ask(symbol, question): answers from those exchange facts and stored results
  first, and from web search results for what the exchange doesn't publish
  (grey market premium, listing gains, analyst views). Every statement cites
  its source; nothing comes from the model's own knowledge.
"""
from __future__ import annotations

import logging
import re
import threading
import time
from datetime import date, datetime

from pydantic import BaseModel, Field

logger = logging.getLogger("financial_research_agent.ipo")

REFERER = "https://www.nseindia.com/market-data/all-upcoming-issues-ipo"
LIVE_SECONDS = 10 * 60  # open/upcoming issues and subscription move during the day
PAST_SECONDS = 6 * 3600
DETAIL_SECONDS = 10 * 60
ANSWER_SECONDS = 30 * 60

_lock = threading.Lock()
_cache: dict[str, tuple[float, object]] = {}


def _cached(key: str, ttl: float, load):
    with _lock:
        hit = _cache.get(key)
    if hit and time.time() - hit[0] < ttl:
        return hit[1]
    try:
        value = load()
    except Exception:
        if hit:  # NSE hiccup: keep showing the last good copy
            logger.warning("Refreshing %s failed; serving the cached copy", key, exc_info=True)
            return hit[1]
        raise
    with _lock:
        _cache[key] = (time.time(), value)
    return value


def _nse_json(path: str):
    from app.industry.nse import BASE, _get

    return _get(BASE + path, referer=REFERER).json()


def _date(text: str | None) -> str | None:
    text = (text or "").strip()
    for fmt in ("%d-%b-%Y", "%Y-%m-%d %H:%M:%S"):
        try:
            return datetime.strptime(text.title() if "-" in text[:3] else text, fmt).date().isoformat()
        except ValueError:
            continue
    return None


def _prices(text: str | None) -> tuple[float | None, float | None]:
    nums = [float(n.replace(",", "")) for n in re.findall(r"\d[\d,]*(?:\.\d+)?", text or "")]
    if not nums:
        return None, None
    return min(nums), max(nums)


def _board(kind: str | None) -> str | None:
    kind = (kind or "").upper()
    if kind in ("SME",):
        return "sme"
    if kind in ("EQ", "EQUITY"):
        return "mainboard"
    return None  # debt, REIT, InvIT


def _row(item: dict, status: str, board: str) -> dict:
    low, high = _prices(item.get("issuePrice") if status in ("open", "upcoming") else item.get("priceRange"))
    issue_price = None
    if status not in ("open", "upcoming"):
        ip = (item.get("issuePrice") or "").strip()
        issue_price = float(ip.replace(",", "")) if re.fullmatch(r"\d[\d,]*(\.\d+)?", ip) else None
    times = item.get("noOfTime")
    return {
        "symbol": (item.get("symbol") or "").strip().upper(),
        "company_name": (item.get("companyName") or item.get("company") or "").strip(),
        "board": board,
        "status": status,
        "open_date": _date(item.get("issueStartDate") or item.get("ipoStartDate")),
        "close_date": _date(item.get("issueEndDate") or item.get("ipoEndDate")),
        "listing_date": _date(item.get("listingDate")),
        "price_band_low": low,
        "price_band_high": high,
        "issue_price": issue_price,
        "subscription_times": round(float(times), 2) if times not in (None, "") else None,
        "stored_id": None,
    }


def _load_live() -> list[dict]:
    rows = []
    for item in _nse_json("/api/ipo-current-issue") or []:
        board = _board(item.get("series"))
        if board:
            rows.append(_row(item, "open", board))
    for item in _nse_json("/api/all-upcoming-issues?category=ipo") or []:
        board = _board(item.get("series"))
        if board:
            rows.append(_row(item, "upcoming", board))
    return rows


def _load_past() -> list[dict]:
    today = date.today().isoformat()
    rows = []
    for item in _nse_json("/api/public-past-issues") or []:
        board = _board(item.get("securityType"))
        if not board:
            continue
        row = _row(item, "closed", board)
        if row["listing_date"] and row["listing_date"] <= today:
            row["status"] = "listed"
        rows.append(row)
    return rows


def _stored() -> dict[str, dict]:
    """IPOs with a full report added by hand (scripts/seed_ipo.py)."""
    from sqlalchemy import select

    from app.storage.database import get_session
    from app.storage.models import IpoORM

    db = get_session()
    try:
        return {r.symbol.upper(): {
            "symbol": r.symbol.upper(), "company_name": r.company_name, "board": r.board, "status": r.status,
            "open_date": r.open_date.isoformat() if r.open_date else None,
            "close_date": r.close_date.isoformat() if r.close_date else None,
            "listing_date": r.listing_date.isoformat() if r.listing_date else None,
            "price_band_low": float(r.price_band_low) if r.price_band_low is not None else None,
            "price_band_high": float(r.price_band_high) if r.price_band_high is not None else None,
            "issue_price": None, "subscription_times": None, "stored_id": r.ipo_id,
        } for r in db.scalars(select(IpoORM))}
    finally:
        db.close()


def catalog() -> list[dict]:
    """All company IPOs, newest first. Open and upcoming issues win over the
    past-issues list when NSE carries the same symbol in both."""
    merged: dict[str, dict] = {}
    try:
        past = _cached("past", PAST_SECONDS, _load_past)
    except Exception:  # noqa: BLE001
        logger.warning("NSE past issues unavailable", exc_info=True)
        past = []
    try:
        live = _cached("live", LIVE_SECONDS, _load_live)
    except Exception:  # noqa: BLE001
        logger.warning("NSE current/upcoming issues unavailable", exc_info=True)
        live = []
    for row in [*past, *live]:
        if row["symbol"]:
            prev = merged.get(row["symbol"], row)
            merged[row["symbol"]] = {**prev, **{k: v for k, v in row.items() if v is not None}}
    for symbol, row in _stored().items():
        merged[symbol] = {**row, **merged.get(symbol, {}), "stored_id": row["stored_id"]}
    rank = {"open": 0, "upcoming": 1}
    return sorted(merged.values(), key=lambda r: (rank.get(r["status"], 2), _neg_date(r.get("open_date") or r.get("close_date"))))


def _neg_date(iso: str | None) -> int:
    return -int(iso.replace("-", "")) if iso else 0


def _norm(text: str) -> str:
    return re.sub(r"[^a-z0-9 ]", " ", text.lower())


_NAME_NOISE = {"limited", "ltd", "india", "the", "ipo", "of", "and", "private", "pvt"}


def search(q: str = "", board: str = "", status: str = "", limit: int = 60) -> dict:
    rows = catalog()
    counts = {s: sum(1 for r in rows if r["status"] == s and (not board or r["board"] == board)) for s in ("open", "upcoming", "closed", "listed")}
    if board:
        rows = [r for r in rows if r["board"] == board]
    if status:
        rows = [r for r in rows if r["status"] == status]
    words = [w for w in _norm(q).split() if w not in _NAME_NOISE]
    if words:
        joined = "".join(words)

        def matches(r: dict) -> bool:
            # Each word starts a word of the name ("lic" finds LIC, not "Metalic"), or the words spell the symbol.
            name_words = _norm(r["company_name"]).split()
            sym = r["symbol"].lower()
            return sym.startswith(joined) or all(any(n.startswith(w) for n in name_words) for w in words)

        def score(r: dict) -> int:
            sym, name = r["symbol"].lower(), _norm(r["company_name"])
            if sym == joined:
                return 0
            if sym.startswith(joined) or name.startswith(" ".join(words)):
                return 1
            return 2
        rows = sorted((r for r in rows if matches(r)), key=score)
    return {"total": len(rows), "counts": counts, "items": rows[:limit]}


def find(symbol: str) -> dict | None:
    symbol = symbol.strip().upper()
    return next((r for r in catalog() if r["symbol"] == symbol), None)


# ---------------------------------------------------------------- detail

_KEEP = {
    "Issue Size": "issue_size", "Issue Type": "issue_type", "Price Range": "price_range", "Discount": "discount",
    "Face Value": "face_value", "Bid Lot": "bid_lot", "Minimum Order Quantity": "min_order",
    "Maximum Subscription Amount for Retail Investor": "retail_max", "Book Running Lead Managers": "lead_managers",
    "Name of the Registrar": "registrar", "Sponsor Bank": "sponsor_bank",
}
_LINKS = {"Red Herring Prospectus": "Red herring prospectus", "Ratios / Basis of Issue Price": "Basis of issue price",
          "Anchor Allocation Report": "Anchor allocation", "Prospectus": "Prospectus"}


def _clean(value: str | None) -> str:
    value = re.sub(r"<[^>]+>", " ", value or "")
    return " ".join(value.replace('"', " ").split())


def _subscription(data: dict) -> list[dict]:
    rows = []
    active = (data.get("activeCat") or {}).get("dataList") or []
    for r in active[1:]:
        times = r.get("noOfTotalMeant")
        if times not in (None, ""):
            rows.append({"category": r.get("category"), "offered": r.get("noOfShareOffered"), "bid": r.get("noOfSharesBid"), "times": float(times)})
    if not rows or all(r["times"] == 0 for r in rows):
        rows = [{"category": r.get("category"), "offered": r.get("noOfSharesOffered"), "bid": r.get("noOfsharesBid"), "times": float(r["noOfTime"])}
                for r in data.get("bidDetails") or [] if r.get("noOfTime") not in (None, "")]
    for r in rows:
        r["times"] = round(r["times"], 2)
        r["category"] = re.sub(r"\s*\(", " (", r["category"] or "").strip()
    return rows


def _financials(symbol: str, name: str) -> dict | None:
    """Stored quarterly results once the company is listed and VeriFi holds them."""
    try:
        from app.datastore import store
        from app.industry import analytics
        from app.industry.companies import profile_for, ref_for
        from app.storage.database import get_session

        ref = ref_for(symbol) or ref_for(name)
        if ref is None:
            return None
        db = get_session()
        try:
            filings = store.load_filings(db, store.company_id_for(ref.nse))
        finally:
            db.close()
        if not filings:
            return None
        m = analytics.build_company_metrics(ref, filings, profile_for(ref, filings))
        cr = lambda v: round(v / 1e7, 2) if v is not None else None  # noqa: E731
        return {
            "period_end": filings[0].period_end,
            "revenue_ttm_cr": cr(m.revenue_ttm), "net_income_ttm_cr": cr(m.net_income_ttm),
            "operating_margin_pct": round(m.operating_margin * 100, 1) if m.operating_margin is not None else None,
            "net_margin_pct": round(m.profit_margin * 100, 1) if m.profit_margin is not None else None,
            "quarters": [{"period_end": f.period_end, "revenue_cr": cr(f.revenue), "net_income_cr": cr(f.net_income)} for f in filings[:4]],
        }
    except Exception:  # noqa: BLE001
        logger.warning("Stored results unavailable for %s", symbol, exc_info=True)
        return None


def detail(symbol: str) -> dict | None:
    row = find(symbol)
    if row is None:
        return None

    def load() -> dict:
        out = {**row, "issue": {}, "links": [], "subscription": []}
        series = "SME" if row["board"] == "sme" else "EQ"
        try:
            data = _nse_json(f"/api/ipo-detail?symbol={row['symbol']}&series={series}")
            for item in (data.get("issueInfo") or {}).get("dataList") or []:
                title, value = (item.get("title") or "").strip(), _clean(item.get("value"))
                if title in _KEEP and value:
                    out["issue"][_KEEP[title]] = value
                elif title in _LINKS and value.startswith("http"):
                    out["links"].append({"label": _LINKS[title], "url": value.split()[0]})
            out["subscription"] = _subscription(data)
        except Exception as exc:  # noqa: BLE001
            logger.warning("NSE issue details unavailable for %s (%s)", row["symbol"], exc)
        out["nse_url"] = f"https://www.nseindia.com/market-data/issue-information?symbol={row['symbol']}&series={series}&type=Active"
        out["financials"] = _financials(row["symbol"], row["company_name"]) if row["status"] == "listed" else None
        return out

    return _cached(f"detail:{row['symbol']}", DETAIL_SECONDS, load)


# ---------------------------------------------------------------- ask

class _Answer(BaseModel):
    answer: str
    sources: list[int] = Field(default_factory=list)


ASK_PROMPT = """You answer an investor's question about one Indian IPO.
You get numbered sources: [1] is the stock exchange's own issue details (and stored quarterly results
once the company is listed); the rest are web search results (title, publisher, date, snippet).
Use ONLY what these sources state - never add facts or figures from your own knowledge, never guess.
Prefer [1] for issue facts (price band, lot size, dates, subscription). Grey market premium (GMP),
listing gains, current price and analyst views can only come from the web results; say which date a
GMP or price is from when the snippet gives one, and note GMP is unofficial. If the sources don't
answer the question, say so plainly in one sentence. Answer in 2 to 5 short sentences or bullet points,
with figures in Rs / crore as the sources give them. `sources` lists the numbers you used.
Return JSON: {"answer": "...", "sources": [1, 3]}"""


def _facts(d: dict) -> str:
    lines = [f"{d['company_name']} (NSE symbol {d['symbol']}), {d['board']} IPO, status: {d['status']}."]
    if d.get("open_date"):
        lines.append(f"Bidding {d['open_date']} to {d.get('close_date') or '?'}; listing date {d.get('listing_date') or 'not yet'}.")
    if d.get("price_band_low"):
        lines.append(f"Price band Rs {d['price_band_low']:g} to Rs {d['price_band_high']:g}.")
    if d.get("issue_price"):
        lines.append(f"Final issue price Rs {d['issue_price']:g}.")
    for key, value in d.get("issue", {}).items():
        lines.append(f"{key.replace('_', ' ')}: {value}")
    if d.get("subscription"):
        lines.append("Subscription (times the shares on offer): " + "; ".join(f"{r['category']} {r['times']}x" for r in d["subscription"]))
    f = d.get("financials")
    if f:
        lines.append(f"Stored quarterly results (consolidated, latest quarter ended {f['period_end']}): revenue for the last four "
                     f"quarters Rs {f['revenue_ttm_cr']} crore, net profit Rs {f['net_income_ttm_cr']} crore, operating margin "
                     f"{f['operating_margin_pct']}%, net margin {f['net_margin_pct']}%. By quarter: "
                     + "; ".join(f"{q['period_end']} revenue Rs {q['revenue_cr']} cr, profit Rs {q['net_income_cr']} cr" for q in f["quarters"]))
    return "\n".join(lines)


def ask(symbol: str, question: str) -> dict | None:
    from app.answer.brief import _search, search_available

    started = time.perf_counter()
    d = detail(symbol)
    if d is None:
        return None
    key = f"ask:{d['symbol']}:{_norm(question).strip()}"
    with _lock:
        hit = _cache.get(key)
    if hit and time.time() - hit[0] < ANSWER_SECONDS:
        return {**hit[1], "elapsed_ms": round((time.perf_counter() - started) * 1000), "cached": True}

    sources = [{"n": 1, "title": f"{d['company_name']} - issue details" + (" and stored results" if d.get("financials") else ""),
                "url": d["nse_url"], "publisher": "nseindia.com", "date": None, "snippet": _facts(d)}]
    if search_available():
        year = (d.get("open_date") or date.today().isoformat())[:4]
        from urllib.parse import urlparse

        seen = set()
        for r in _search(f"{d['company_name']} IPO {question} {year}"):
            url = (r.get("url") or "").rstrip("/")
            if url and url not in seen:
                seen.add(url)
                sources.append({"n": len(sources) + 1, "title": r["title"], "url": r["url"], "date": r.get("date"),
                                "publisher": urlparse(r["url"]).netloc.removeprefix("www."), "snippet": r["snippet"][:400]})

    answer, cited, used_llm = "", [], False
    from app.llm import get_llm_provider

    try:
        llm = get_llm_provider()
    except Exception as exc:  # noqa: BLE001
        logger.warning("LLM unavailable for IPO ask (%s)", exc)
        llm = None
    if llm is not None:
        listing = "\n\n".join(f"[{s['n']}] {s['title']} ({s['publisher']}{', ' + s['date'] if s.get('date') else ''})\n{s['snippet']}"
                              for s in sources)
        try:
            out = llm.complete_json(system=ASK_PROMPT, user=f"Question: {question}\n\nSources:\n{listing}",
                                    schema_model=_Answer, max_tokens=600, temperature=0.1)
            answer = out.answer.strip()
            valid = {s["n"] for s in sources}
            cited = [n for n in out.sources if n in valid]
            used_llm = True
        except Exception as exc:  # noqa: BLE001
            logger.warning("IPO answer failed (%s); showing the sources as they are", exc)
    if not answer:
        answer = "The AI answerer isn't available right now, so here are the exchange's issue details and the most relevant web results."
        cited = [s["n"] for s in sources[:4]]

    result = {"symbol": d["symbol"], "question": question, "answer": answer, "llm": used_llm,
              "sources": [{k: v for k, v in s.items() if k != "snippet" or s["n"] != 1} for s in sources if s["n"] in cited or not used_llm]}
    if used_llm:
        with _lock:
            _cache[key] = (time.time(), result)
    return {**result, "elapsed_ms": round((time.perf_counter() - started) * 1000), "cached": False}
