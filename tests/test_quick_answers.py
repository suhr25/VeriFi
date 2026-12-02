"""Company research answers quickly: stored figures without LLM calls, a
choice instead of a minutes-long run for shared names, and a seconds-long
web brief for news and risks."""
import pytest
from fastapi.testclient import TestClient

from app.schemas import CompanyEntity


@pytest.fixture()
def client():
    from app.main import app

    c = TestClient(app)
    c.post("/api/auth/demo")
    return c


def test_shared_name_offers_the_companies_largest_first(client):
    body = client.post("/api/answer", json={"query": "How did Reliance do?"}).json()
    assert body["answered"] is False and body["kind"] == "ambiguous" and body["phrase"] == "Reliance"
    assert body["options"][0] == {"symbol": "RELIANCE", "name": body["options"][0]["name"]}
    from app.answer.intent import parse

    chosen = parse(f"How did {body['options'][0]['name']} do?")
    assert [c.nse for c in chosen.companies] == ["RELIANCE"] and not chosen.ambiguous


def test_unknown_name_is_not_answered_as_no_company(client):
    body = client.post("/api/answer", json={"query": "Acme Widgets revenue"}).json()
    assert body["answered"] is False and body["kind"] == "no_company" and body["options"] == []


def test_any_listed_company_is_looked_up_by_ticker_or_name():
    from app.datastore.research_source import _listed_ref

    assert _listed_ref(CompanyEntity(name="Asian Paints Ltd", ticker="ASIANPAINT.NS", resolved=True)).nse == "ASIANPAINT"
    assert _listed_ref(CompanyEntity(name="Reliance Industries", ticker=None, resolved=True)).nse == "RELIANCE"
    assert _listed_ref(CompanyEntity(name="Apple Inc.", ticker="AAPL", resolved=True)) is None


def test_stored_figures_become_claims_without_the_llm():
    from app.datastore.research_source import database_financials
    from app.extraction.claim_extractor import ClaimExtractor
    from app.industry.service import IndustryService
    from app.schemas import ResearchPlan

    IndustryService().get_snapshot("information-technology")
    src = database_financials(CompanyEntity(name="Wipro", ticker="WIPRO.NS", resolved=True))
    assert src is not None and src.metadata["facts"]

    class NoLLM:
        def complete_json(self, *a, **k):
            pytest.fail("stored figures must not go through the LLM")

    claims = ClaimExtractor(llm=NoLLM()).extract("run", [src], ResearchPlan(raw_query="Wipro"))
    assert len(claims) == len(src.metadata["facts"])
    for c in claims:
        assert src.document_text[c.evidence_span.start_char:c.evidence_span.end_char] == c.evidence_span.evidence_text


def test_brief_cites_only_the_results_it_was_given(client, monkeypatch):
    from app.answer import brief

    brief._cache.clear()
    monkeypatch.setattr(brief, "search_available", lambda: True)
    monkeypatch.setattr(brief, "_search", lambda q: [
        {"title": "Paytm faces RBI scrutiny", "url": "https://example.com/a", "date": "2 days ago", "snippet": "Paytm faces regulatory scrutiny."},
        {"title": "Paytm results", "url": "https://example.com/b", "date": None, "snippet": "Paytm narrowed its loss."}])

    class FakeLLM:
        def complete_json(self, system, user, schema_model, **k):
            assert "[1] Paytm faces RBI scrutiny" in user
            return schema_model(points=[{"text": "Paytm faces regulatory scrutiny.", "sources": [1, 9]},
                                        {"text": "Uncited point.", "sources": []}])

    monkeypatch.setattr("app.llm.get_llm_provider", lambda: FakeLLM())
    body = client.post("/api/answer/brief", json={"query": "What are the risks for Paytm"}).json()
    assert body["points"] == [{"text": "Paytm faces regulatory scrutiny.", "sources": [1]}]
    assert [s["n"] for s in body["sources"]] == [1] and body["llm"] is True
    again = client.post("/api/answer/brief", json={"query": "What are the risks for Paytm"}).json()
    assert again["cached"] is True


def test_brief_needs_a_named_company(client, monkeypatch):
    from app.answer import brief

    monkeypatch.setattr(brief, "search_available", lambda: True)
    assert client.post("/api/answer/brief", json={"query": "what is happening in markets"}).status_code == 422
