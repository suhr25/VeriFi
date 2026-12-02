"""Coverage beyond the hand-picked sectors: every NSE-listed company in answers,
the chatbot and the directory, and the generated NSE sector dashboards."""
import pytest
from fastapi.testclient import TestClient

from app.answer.intent import parse
from app.industry import analytics, sectors
from app.industry.companies import profile_for, resolve
from app.industry.nse import parse_filing_xbrl
from app.schemas.industry import CompanyMetrics, IndustryDefinition

from tests.test_industry import CTX, META, _xbrl


# ------------------------------------------------------------ name resolution ---
def test_companies_come_back_in_the_order_the_text_names_them():
    assert [c.nse for c in resolve("Compare Titan and Infosys").companies] == ["TITAN", "INFY"]
    assert [c.nse for c in resolve("Zomato vs Swiggy growth").companies] == ["ETERNAL", "SWIGGY"]


def test_a_shared_name_is_ambiguous_and_the_federal_bank_is_found():
    r = resolve("Compare HDFC Bank, Federal Bank and Reliance")
    assert [c.nse for c in r.companies] == ["HDFCBANK", "FEDERALBNK"]  # NSE lists it as "The Federal Bank"
    assert r.ambiguous and "RELIANCE" in r.ambiguous[0].symbols
    assert not resolve("How did Reliance do?").companies and resolve("How did Reliance do?").ambiguous


def test_unknown_names_and_common_words_match_nothing():
    for text in ("Apple revenue grew", "Acme Widgets revenue", "Reliance Jio revenue grew", "total revenue of the IT sector"):
        r = resolve(text)
        assert not r.companies and not r.ambiguous, text


def test_answer_intent_covers_any_listed_company():
    it = parse("Analyze Asian Paints revenue and risks")
    assert [c.nse for c in it.companies] == ["ASIANPAINT"]
    it = parse("How did Reliance do in Q2 FY27?")
    assert not it.companies and it.ambiguous and it.ambiguous[0][0] == "Reliance"


# ------------------------------------------------------------ NSE sectors ---
def _fake_classification():
    c = {}
    for i in range(5):
        c[f"CG{i}"] = {"sector": "Capital Goods", "tier": "Small cap", "name": f"Cap Goods {i}", "format": "indas"}
    c["BANKA"] = {"sector": "Financial Services", "tier": "Large cap", "name": "A Bank", "format": "bank"}
    c["LIFEA"] = {"sector": "Financial Services", "tier": "Mid cap", "name": "A Life", "format": "insurer"}
    c["NBFCA"] = {"sector": "Financial Services", "tier": "Mid cap", "name": "A Finance", "format": "indas"}
    c["FOR1"] = {"sector": "Forest Materials", "tier": "Small cap", "name": "Paper Co", "format": "indas"}
    c["DIV1"] = {"sector": "Diversified", "tier": "Small cap", "name": "Holding Co", "format": "indas"}
    return c


def test_generated_sectors_split_financials_by_format_and_pool_tiny_ones(monkeypatch):
    monkeypatch.setattr(sectors, "load", _fake_classification)
    out = {i.name: i for i in sectors.generated_industries([])}
    assert out["Capital Goods"].profile == "general" and len(out["Capital Goods"].companies) == 5
    assert out["Banks"].profile == "bank" and [c.nse for c in out["Banks"].companies] == ["BANKA"]
    assert out["Insurance"].profile == "insurer"
    assert out["Financial Services (non-bank)"].profile == "lender"
    assert sorted(c.nse for c in out["Other sectors"].companies) == ["DIV1", "FOR1"]
    assert all(i.auto and i.id.startswith("nse-") for i in out.values())


def test_curated_names_carry_over_into_nse_sectors(monkeypatch):
    monkeypatch.setattr(sectors, "load", lambda: {"INFY": {"sector": "Information Technology", "tier": "Large cap",
                                                          "name": "Infosys Ltd", "format": "indas"}})
    from app.industry.universe import _curated

    it = sectors.generated_industries(list(_curated()))[0]
    assert it.companies[0].short_name == "Infosys" and it.companies[0].aliases


# ------------------------------------------------------------ insurer formats ---
def test_general_insurer_format_reads_net_premium_written_and_rescales_solvency():
    xml = _xbrl([
        ("NetPremiumWritten", "Q", "62136600000"), ("PremiumEarned", "Q", "66518700000"),
        ("ProfitOrLossBeforeTax", "Q", "12474100000"), ("ProfitLossAfterTax", "Q", "9464000000"),
        ("SolvencyRatio", "Q", "0.0275"), ("ExpensesOfManagementRatio", "Q", "0.363"),
    ], CTX)
    f = parse_filing_xbrl(xml, META)
    assert f.format == "insurer" and f.revenue == 62136600000 and f.net_income == 9464000000
    assert f.profit_before_tax == 12474100000 and f.solvency_ratio == pytest.approx(2.75)


def test_ind_as_117_insurer_uses_insurance_revenue_and_says_so():
    xml = _xbrl([
        ("InsuranceRevenue", "Q", "50737675000"), ("ProfitLossBeforeTax", "Q", "3516366000"),
        ("ProfitLossForPeriod", "Q", "2648081000"), ("SolvencyRatio", "Q", "2.05"),
    ], CTX)
    f = parse_filing_xbrl(xml, META)
    assert f.format == "insurer" and f.revenue == 50737675000 and f.net_income == 2648081000
    assert any("Ind AS 117" in n for n in f.notes)


def test_profile_follows_the_filing_format_for_a_company_without_a_sector():
    from tests.test_industry import _filing

    from app.industry.listings import get

    ref = get("20MICRONS").ref()
    bank_like = [_filing("2026-06-30", 100, 10, interest_earned=80 * 1e7)]
    assert profile_for(ref, bank_like) == "bank"
    assert profile_for(ref, [_filing("2026-06-30", 100, 10)]) == "general"


# ------------------------------------------------------------ big sectors ---
def _co(sym: str, revenue: float, growth: float, margin: float) -> CompanyMetrics:
    return CompanyMetrics(name=sym, short_name=sym, symbol=f"{sym}.NS", nse=sym, tier="Small cap", revenue_ttm=revenue,
                          revenue_growth_yoy=growth, earnings_growth_yoy=growth, operating_margin=margin, profit_margin=margin / 2)


def test_big_sector_leaders_are_named_among_its_largest_companies():
    big = [_co(f"BIG{i}", 1000 - i, 0.10 + i / 100, 0.20) for i in range(12)]
    tiny = [_co(f"TINY{i}", 1, 9.0, 0.60) for i in range(10)]  # micro-caps tripling off a small base
    cs = big + tiny
    aggs = analytics.compute_aggregates(cs)
    conc = analytics.compute_revenue_share(cs)
    insights = analytics.build_insights(cs, aggs, conc)
    growth = next(i for i in insights if i.kind == "growth")
    assert growth.title.startswith("BIG") and "Among the" in growth.detail
    small = analytics.build_insights(big[:5], analytics.compute_aggregates(big[:5]), analytics.compute_revenue_share(big[:5]))
    assert "Among the" not in next(i for i in small if i.kind == "growth").detail


# ------------------------------------------------------------ API ---
@pytest.fixture()
def client():
    from app.main import app

    c = TestClient(app)
    c.post("/api/auth/demo")
    return c


def test_directory_lists_every_listed_company(client):
    from app.industry import directory, listings

    directory.invalidate()
    body = client.get("/api/companies").json()
    assert body["total"] == listings.count() > 2000
    infy = next(r for r in body["companies"] if r["symbol"] == "INFY")
    assert infy["sector"] and infy["sector_id"]


def test_unknown_company_detail_is_404(client):
    assert client.get("/api/companies/NOT-A-COMPANY-XYZ").status_code == 404


def test_answer_asks_which_reliance(client):
    body = client.post("/api/answer", json={"query": "How did Reliance do?"}).json()
    assert body["answered"] is False and "Reliance Industries (RELIANCE)" in body["reason"]
