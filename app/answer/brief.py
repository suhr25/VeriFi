"""Quick brief: news, risks and outlook for the companies a question names,
in seconds. One web search per company (result snippets only, no page
downloads) and one short LLM call that may only restate those snippets, each
point citing its sources. The full research report (claim-by-claim
verification) stays available for anyone who wants it; it takes minutes on a
rate-limited model, this takes seconds."""
from __future__ import annotations

import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from urllib.parse import urlparse

import httpx
from pydantic import BaseModel, Field

from app.config import get_settings
from app.schemas.industry import IndustryCompanyRef

logger = logging.getLogger("financial_research_agent.answer.brief")

RESULTS_PER_COMPANY = 6
MAX_COMPANIES = 3
SNIPPET_CHARS = 400
CACHE_SECONDS = 6 * 3600
TIMEOUT = 8.0

_cache: dict[str, tuple[float, dict]] = {}
_lock = threading.Lock()


class _Point(BaseModel):
    text: str
    sources: list[int] = Field(default_factory=list)


class _BriefOutput(BaseModel):
    points: list[_Point] = Field(default_factory=list)


SYSTEM_PROMPT = """You write a short research brief about listed Indian companies for an investor.
You are given numbered web search results (title, publisher, date, snippet). Use ONLY what the
snippets state - never add facts, figures or opinions of your own. Write 3 to 6 points that answer
the user's question (risks, news, outlook, strategy, management - whatever they asked), most
important first. Each point is one or two plain sentences naming the company, and `sources` lists
the numbers of the results it rests on. Skip results that are ads, stock-price tickers or about
another company. Prefer recent results. If the snippets say nothing useful, return no points.
Return JSON: {"points": [{"text": "...", "sources": [1, 3]}]}"""


def _search(query: str) -> list[dict]:
    """Search results as {title, url, publisher, date, snippet}; [] without a key."""
    s = get_settings()
    try:
        if s.search_provider == "serpapi" and s.serpapi_api_key:
            resp = httpx.get("https://serpapi.com/search.json", timeout=TIMEOUT,
                             params={"q": query, "api_key": s.serpapi_api_key, "num": RESULTS_PER_COMPANY, "gl": "in", "hl": "en"})
            resp.raise_for_status()
            rows = resp.json().get("organic_results", [])
            return [{"title": r.get("title") or "", "url": r.get("link"), "date": r.get("date"),
                     "snippet": r.get("snippet") or ""} for r in rows[:RESULTS_PER_COMPANY] if r.get("snippet")]
        if s.search_provider == "tavily" and s.tavily_api_key:
            resp = httpx.post("https://api.tavily.com/search", timeout=TIMEOUT,
                              json={"api_key": s.tavily_api_key, "query": query, "max_results": RESULTS_PER_COMPANY})
            resp.raise_for_status()
            return [{"title": r.get("title") or "", "url": r.get("url"), "date": r.get("published_date"),
                     "snippet": r.get("content") or ""} for r in resp.json().get("results", []) if r.get("content")]
    except Exception as exc:  # noqa: BLE001
        logger.warning("Brief search failed for %r (%s)", query, exc)
    return []


def search_available() -> bool:
    s = get_settings()
    return not s.demo_mode and bool(s.serpapi_api_key if s.search_provider == "serpapi" else s.tavily_api_key)


def _topic(terms: list[str]) -> str:
    useful = [t for t in terms if t not in ("why", "explain", "future", "plan", "plans")]
    return " ".join(useful[:3]) or "latest news risks outlook"


def build_brief(query: str, companies: list[IndustryCompanyRef], terms: list[str]) -> dict:
    started = time.perf_counter()
    companies = companies[:MAX_COMPANIES]
    key = " | ".join([*(c.nse for c in companies), _topic(terms)])
    with _lock:
        hit = _cache.get(key)
    if hit and time.time() - hit[0] < CACHE_SECONDS:
        return {**hit[1], "elapsed_ms": round((time.perf_counter() - started) * 1000), "cached": True}

    year = date.today().year
    queries = [f"{c.short_name or c.name} {_topic(terms)} {year}" for c in companies]
    with ThreadPoolExecutor(max_workers=max(1, len(queries))) as pool:
        per_company = list(pool.map(_search, queries))

    sources, seen = [], set()
    for company, rows in zip(companies, per_company):
        for r in rows:
            url = (r.get("url") or "").rstrip("/")
            if not url or url in seen:
                continue
            seen.add(url)
            sources.append({"n": len(sources) + 1, "title": r["title"], "url": r["url"], "date": r.get("date"),
                            "publisher": urlparse(r["url"]).netloc.removeprefix("www."), "company": company.short_name or company.name,
                            "snippet": r["snippet"][:SNIPPET_CHARS]})

    points, used_llm = [], False
    if sources:
        from app.llm import get_llm_provider

        try:
            llm = get_llm_provider()
        except Exception as exc:  # noqa: BLE001 - e.g. a client import racing the RAG warm-up at startup
            logger.warning("LLM unavailable for the brief (%s)", exc)
            llm = None
        if llm is not None:
            listing = "\n".join(f"[{s['n']}] {s['title']} ({s['publisher']}{', ' + s['date'] if s.get('date') else ''}) "
                                f"- about {s['company']}\n{s['snippet']}" for s in sources)
            try:
                out = llm.complete_json(system=SYSTEM_PROMPT, user=f"Question: {query}\n\nSearch results:\n{listing}",
                                        schema_model=_BriefOutput, max_tokens=700, temperature=0.1)
                valid = {s["n"] for s in sources}
                points = [{"text": p.text.strip(), "sources": [n for n in p.sources if n in valid]}
                          for p in out.points if p.text.strip()][:6]
                points = [p for p in points if p["sources"]]
                used_llm = True
            except Exception as exc:  # noqa: BLE001
                logger.warning("Brief summary failed (%s); showing the search results as they are", exc)
        if not points:  # no model, or it failed: the snippets themselves
            points = [{"text": f"{s['company']}: {s['snippet']}", "sources": [s["n"]]} for s in sources[:5]]

    cited = {n for p in points for n in p["sources"]}
    result = {"query": query, "companies": [c.nse for c in companies], "topic": _topic(terms), "points": points,
              "sources": [s for s in sources if s["n"] in cited], "llm": used_llm}
    if sources:
        with _lock:
            _cache[key] = (time.time(), result)
    return {**result, "elapsed_ms": round((time.perf_counter() - started) * 1000), "cached": False}
