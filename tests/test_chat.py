"""VeriFi Assistant (/api/chat): grounding, fallbacks and session rules.
The LLM is replaced by a fake that records the prompt it was given."""
from datetime import datetime

import pytest
from fastapi.testclient import TestClient

from app.chat import service
from app.datastore import sync
from app.industry.universe import find_universe_company
from app.main import app
from app.storage.database import get_session
from app.storage.models import IpoORM


@pytest.fixture(scope="module", autouse=True)
def seeded():
    for sym in ("INFY", "TCS", "WIPRO"):
        sync.seed_company(find_universe_company(sym), "information-technology")
    db = get_session()
    if db.get(IpoORM, "ipo_chat_test") is None:
        report = ("# 1. Snapshot\nThe IPO was subscribed **125.16x** overall.\n\n" + "Filler text about the business. " * 80 +
                  "\n\n# 23. IPO proceeds - use of funds\nThe company is raising **₹218.40 crore**. Main uses:\n"
                  "- Working capital: ₹124.00 crore\n- Product modernization: ₹12.86 crore\n\n" + "More filler text. " * 80)
        db.add(IpoORM(ipo_id="ipo_chat_test", company_name="Zentrix Systems Limited", symbol="ZENTRIX", board="mainboard",
                      status="listed", exchange="NSE", lead_managers=["Example Capital"], report_text=report, payload={},
                      created_at=datetime(2026, 10, 1), updated_at=datetime(2026, 10, 1)))
        db.commit()
    db.close()
    yield


class FakeLLM:
    def __init__(self, reply="Grounded reply.", fail=False):
        self.reply, self.fail, self.prompts = reply, fail, []

    def complete(self, system, user, max_tokens=2048, temperature=0.0):
        self.prompts.append((system, user))
        if self.fail:
            raise RuntimeError("provider down")
        return self.reply


@pytest.fixture()
def client():
    c = TestClient(app)
    c.post("/api/auth/demo")
    return c


def _use(monkeypatch, llm):
    monkeypatch.setattr("app.llm.get_llm_provider", lambda: llm)
    return llm


def test_chat_requires_a_session():
    r = TestClient(app).post("/api/chat", json={"messages": [{"role": "user", "content": "hi"}]})
    assert r.status_code == 401


def test_company_question_is_grounded_in_stored_filings(client, monkeypatch):
    llm = _use(monkeypatch, FakeLLM("Infosys earned **₹48,211 crore** in Q1 FY27."))
    r = client.post("/api/chat", json={"messages": [{"role": "user", "content": "How did Infosys do in its latest quarter?"}]})
    body = r.json()
    assert r.status_code == 200 and body["llm"] is True and body["reply"].startswith("Infosys earned")
    system, prompt = llm.prompts[0]
    assert "ONLY numbers that appear" in system
    assert "₹48,211 crore" in prompt and "₹7,769 crore" in prompt         # Q1 FY27 revenue and net profit
    assert "filings" in body["grounded_on"]
    assert any(s["url"].startswith("https://nsearchives.nseindia.com/") for s in body["sources"])


def test_follow_up_keeps_the_company(client, monkeypatch):
    llm = _use(monkeypatch, FakeLLM())
    client.post("/api/chat", json={"messages": [
        {"role": "user", "content": "Tell me about Wipro"},
        {"role": "assistant", "content": "Wipro is a NIFTY IT company."},
        {"role": "user", "content": "And what was its net profit last quarter?"},
    ]})
    prompt = llm.prompts[0][1]
    assert "Wipro" in prompt.split("USER'S MESSAGE")[0] and "CONVERSATION SO FAR" in prompt


def test_claims_are_checked_by_the_verify_engine(client, monkeypatch):
    llm = _use(monkeypatch, FakeLLM())
    body = client.post("/api/chat", json={"messages": [{"role": "user", "content": "Is it true Infosys's net profit grew 12% YoY in Q1 FY27?"}]}).json()
    assert "verify" in body["grounded_on"]
    assert "VERIFY RESULT" in llm.prompts[0][1] and "Verdict: Supported" in llm.prompts[0][1]


def test_industry_question_gets_every_company(client, monkeypatch):
    llm = _use(monkeypatch, FakeLLM())
    client.post("/api/chat", json={"messages": [{"role": "user", "content": "Which NIFTY IT company has the most revenue?"}]})
    prompt = llm.prompts[0][1]
    assert "(NIFTY IT) - PER COMPANY, LARGEST FIRST" in prompt and "Tata Consultancy Services" in prompt


def test_ipo_question_uses_the_report(client, monkeypatch):
    llm = _use(monkeypatch, FakeLLM())
    body = client.post("/api/chat", json={"messages": [{"role": "user", "content": "What is the Zentrix IPO money being used for?"}]}).json()
    prompt = llm.prompts[0][1]
    assert "₹124.00 crore" in prompt and "Example Capital" in prompt
    assert "ipo:ipo_chat_test" in body["grounded_on"]


def test_falls_back_to_stored_data_when_the_llm_fails(client, monkeypatch):
    _use(monkeypatch, FakeLLM(fail=True))
    body = client.post("/api/chat", json={"messages": [{"role": "user", "content": "Compare TCS and Wipro"}]}).json()
    assert body["llm"] is False and "TCS" in body["reply"] and "without AI wording" in body["reply"]


def test_works_without_an_llm_configured(client, monkeypatch):
    _use(monkeypatch, None)
    body = client.post("/api/chat", json={"messages": [{"role": "user", "content": "Infosys revenue"}]}).json()
    assert body["llm"] is False and "Infosys" in body["reply"]


def test_bad_conversations_are_rejected(client):
    assert client.post("/api/chat", json={"messages": []}).status_code == 422
    r = client.post("/api/chat", json={"messages": [{"role": "assistant", "content": "hello"}]})
    assert r.status_code == 400


def test_widget_assets_are_served_and_included():
    c = TestClient(app)
    assert c.get("/chat-assets/chat.js").status_code == 200 and c.get("/chat-assets/chat.css").status_code == 200
    assert '/chat-assets/chat.js' in c.get("/verify").text


def test_context_is_capped():
    g = service.Grounding()
    g.add("BIG", "x" * (service.MAX_CONTEXT_CHARS * 2))
    assert len(g.render()) <= service.MAX_CONTEXT_CHARS
