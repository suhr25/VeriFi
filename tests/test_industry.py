import pytest
from fastapi.testclient import TestClient

from app.industry import analytics
from app.industry.nse import Filing, parse_filing_xbrl
from app.industry.universe import find_universe_company, find_universe_mentions, get_industry, list_industries
from app.retrieval.company_resolver import CompanyResolver
from app.schemas.industry import CompanyMetrics, IndustryCompanyRef

REF = IndustryCompanyRef(name="Example Tech", short_name="ExT", symbol="EXT.NS", nse="EXT", tier="Large cap")
CR = 1e7


def _filing(end: str, revenue: float, ni: float, **kw) -> Filing:
    base = dict(
        symbol="EXT", period_start="", period_end=end, filed_at="", audited="Audited", revision="Original",
        url=f"https://example.test/xbrl/{end}.xml", revenue=revenue * CR, net_income=ni * CR,
        profit_before_exceptional_and_tax=ni * 1.3 * CR, finance_costs=1 * CR, other_income=2 * CR,
        eps_basic=ni * CR / (100 * CR), eps_diluted=ni * CR / (100 * CR), paid_up_capital=100 * CR, face_value=1.0,
    )
    base.update(kw)
    return Filing(**base)


FILINGS = [
    _filing("2026-06-30", 130, 13.0),
    _filing("2026-03-31", 120, 12.0, annual_revenue=445 * CR, annual_net_income=44.5 * CR),
    _filing("2025-12-31", 115, 11.5),
    _filing("2025-09-30", 110, 11.0),
    _filing("2025-06-30", 100, 10.0),
    _filing("2025-03-31", 95, 9.5, annual_revenue=380 * CR, annual_net_income=38.0 * CR),
]


def _build(filings=FILINGS) -> CompanyMetrics:
    return analytics.build_company_metrics(REF, list(filings))


def test_ttm_and_ratios_come_from_four_consecutive_filings():
    m = _build()
    assert m.revenue_ttm == pytest.approx((130 + 120 + 115 + 110) * CR)
    assert m.net_income_ttm == pytest.approx((13 + 12 + 11.5 + 11) * CR)
    assert m.profit_margin == pytest.approx(0.1)
    assert m.eps_ttm == pytest.approx((13 + 12 + 11.5 + 11) / 100)
    assert m.shares_outstanding == pytest.approx(100 * CR)
    assert m.revenue_growth_yoy == pytest.approx(0.30)
    assert m.earnings_growth_yoy == pytest.approx(0.30)
    assert m.verification_status == "verified"
    assert [q.filing_url for q in m.quarters][-1].endswith("2026-06-30.xml")


def test_no_market_data_in_company_metrics():
    fields = set(CompanyMetrics.model_fields)
    assert not {"price", "market_cap", "pe_trailing", "dividend_yield", "return_1y", "volatility_1y"} & fields
    assert not any(c.metric == "price" for c in _build().checks)


def test_missing_quarter_means_no_ttm_rather_than_a_shifted_window():
    gappy = [f for f in FILINGS if f.period_end != "2025-12-31"]
    m = _build(gappy)
    assert m.revenue_ttm is None and m.operating_margin is None


def test_quarterly_filings_that_do_not_add_up_to_the_annual_report_are_flagged():
    bad = [FILINGS[0], _filing("2026-03-31", 120, 12.0, annual_revenue=500 * CR, annual_net_income=44.5 * CR), *FILINGS[2:]]
    m = _build(bad)
    check = next(c for c in m.checks if c.metric == "revenue_ttm")
    assert check.status == "mismatch" and m.verification_status == "mismatch"


def test_eps_check_allows_a_mid_quarter_buyback():
    latest = _filing("2026-06-30", 130, 13.0, paid_up_capital=95 * CR, eps_basic=13.0 * CR / (97.5 * CR))
    m = _build([latest, *FILINGS[1:]])
    assert next(c for c in m.checks if c.metric == "eps").status == "verified"


def _xbrl(facts: list[tuple[str, str, str]], contexts: dict[str, tuple[str, str]], dims: set[str] = frozenset()) -> str:
    ctx = "".join(
        f'<xbrli:context id="{cid}"><xbrli:entity/>'
        + ('<xbrli:segment><xbrldi:explicitMember dimension="x">y</xbrldi:explicitMember></xbrli:segment>' if cid in dims else "")
        + f"<xbrli:period><xbrli:startDate>{s}</xbrli:startDate><xbrli:endDate>{e}</xbrli:endDate></xbrli:period></xbrli:context>"
        for cid, (s, e) in contexts.items()
    )
    body = "".join(f'<in-bse-fin:{tag} contextRef="{cid}" unitRef="INR" decimals="-7">{v}</in-bse-fin:{tag}>' for tag, cid, v in facts)
    return f"<xbrli:xbrl>{ctx}{body}</xbrli:xbrl>"


META = {"symbol": "EXT", "qe_Date": "31-MAR-2026", "xbrl": "https://x/f.xml", "broadcast_Date": "09-Apr-2026 23:42:16", "audited": "Audited"}
CTX = {"Q": ("2026-01-01", "2026-03-31"), "FY": ("2025-04-01", "2026-03-31"), "SEG": ("2026-01-01", "2026-03-31")}


def test_xbrl_picks_quarter_and_full_year_by_context_dates_and_ignores_segments():
    xml = _xbrl([
        ("RevenueFromOperations", "SEG", "1"),
        ("RevenueFromOperations", "FY", "2670210000000"),
        ("RevenueFromOperations", "Q", "706980000000"),
        ("ProfitLossForPeriod", "Q", "134200000000"),
        ("ProfitOrLossAttributableToOwnersOfParent", "Q", "133490000000"),
        ("ProfitOrLossAttributableToNonControllingInterests", "Q", "710000000"),
    ], CTX, dims={"SEG"})
    f = parse_filing_xbrl(xml, META)
    assert f.revenue == 706980000000 and f.annual_revenue == 2670210000000
    assert f.net_income == 133490000000 and f.notes == []


def test_mis_tagged_owners_profit_is_corrected_by_accounting_identity_and_noted():
    xml = _xbrl([
        ("RevenueFromOperations", "Q", "143930000000"),
        ("ProfitLossForPeriod", "Q", "11186000000"),
        ("ProfitOrLossAttributableToOwnersOfParent", "Q", "1987000000"),
        ("ProfitOrLossAttributableToNonControllingInterests", "Q", "51000000"),
    ], CTX)
    f = parse_filing_xbrl(xml, META)
    assert f.net_income == pytest.approx(11186000000 - 51000000)
    assert len(f.notes) == 1 and "1,113.5" in f.notes[0]


def test_zero_owners_profit_falls_back_to_total_profit():
    xml = _xbrl([
        ("RevenueFromOperations", "Q", "43030000000"),
        ("ProfitLossForPeriod", "Q", "4830430000"),
        ("ProfitOrLossAttributableToOwnersOfParent", "Q", "0"),
    ], CTX)
    assert parse_filing_xbrl(xml, META).net_income == 4830430000


def test_mis_dated_quarter_is_left_unavailable_not_guessed():
    xml = _xbrl([("RevenueFromOperations", "H", "34099000000")], {"H": ("2025-10-01", "2026-03-31")})
    f = parse_filing_xbrl(xml, META)
    assert f.revenue is None and any("three-month revenue" in n for n in f.notes)


def test_filing_notes_surface_as_informational_checks():
    noted = _filing("2026-06-30", 130, 13.0, notes=["Quarter: corrected."])
    m = _build([noted, *FILINGS[1:]])
    info = [c for c in m.checks if c.informational]
    assert len(info) == 1 and info[0].detail == "Quarter: corrected."
    assert m.verification_status == "verified"
    assert m.quarters[-1].notes == ["Quarter: corrected."]


def _company(symbol: str, revenue: float) -> CompanyMetrics:
    return CompanyMetrics(name=symbol, short_name=symbol, symbol=symbol, nse=symbol, tier="x", revenue_ttm=revenue)


def test_revenue_share_hhi_and_effective_count():
    companies = [_company("A", 50), _company("B", 30), _company("C", 20)]
    conc = analytics.compute_revenue_share(companies)
    assert conc.total_revenue == 100
    assert conc.hhi == pytest.approx(0.25 + 0.09 + 0.04)
    assert conc.effective_companies == pytest.approx(1 / 0.38)
    assert conc.largest == "A" and conc.top3_share == pytest.approx(1.0)
    assert companies[0].revenue_share == pytest.approx(0.5)


def test_universe_is_nifty_it_and_resolves_before_sec_tickers():
    it = next(i for i in list_industries() if i.id == "information-technology")
    assert it.company_count == 10 and it.profile == "general"
    assert find_universe_company("TCS").symbol == "TCS.NS"
    assert [c.nse for c in find_universe_mentions("compare hcl technologies with Wipro")] == ["HCLTECH", "WIPRO"]
    entity = CompanyResolver().resolve("TCS")
    assert entity.name == "Tata Consultancy Services" and entity.ticker == "TCS.NS"


def test_find_mentions_does_not_duplicate_universe_companies():
    found = CompanyResolver().find_mentions("Analyze Infosys and TCS")
    assert found == ["Infosys", "Tata Consultancy Services"]


@pytest.fixture()
def client():
    from app.main import app

    c = TestClient(app)
    c.post("/api/auth/demo")
    return c


def test_api_lists_industries(client):
    resp = client.get("/api/industries")
    assert resp.status_code == 200
    assert resp.json()[0]["id"] == "information-technology"


def test_api_serves_industry_from_the_database(client):
    resp = client.get("/api/industries/information-technology")
    assert resp.status_code == 200
    body = resp.json()
    assert body["mode"] == "demo"
    assert len(body["companies"]) == len(get_industry("information-technology").companies)
    assert all(c["available"] for c in body["companies"])
    assert body["concentration"]["total_revenue"] > 0
    assert "diversification" not in body and body["synced_at"]


def test_api_unknown_industry_is_404(client):
    assert client.get("/api/industries/no-such-sector").status_code == 404


# --- Banks, insurers and NBFCs (non-Ind AS results formats) -------------------
# Figures are HDFC Bank's, HDFC Life's and Bajaj Finance's consolidated
# quarter ending 30-Sep-2026, as tagged in their exchange filings.

SEP = {"Q": ("2026-07-01", "2026-09-30"), "H": ("2026-04-01", "2026-09-30")}
SEP_META = {**META, "qe_Date": "30-SEP-2026"}


def _bank_xml(**override) -> str:
    facts = {
        "Income": "1293586900000", "InterestEarned": "951316300000", "InterestExpended": "506674300000",
        "OtherIncome": "342270600000", "OperatingProfitBeforeProvisionAndContingencies": "328715400000",
        "ProvisionsOtherThanTaxAndContingencies": "42090000000", "ExceptionalItems": "-8370600000",
        "ProfitLossFromOrdinaryActivitiesBeforeTax": "278254800000", "ProfitLossForThePeriod": "207000300000",
        "ProfitLossAfterTaxesMinorityInterestAndShareOfProfitLossOfAssociates": "207000300000",
        "BasicEarningsPerShareAfterExtraordinaryItems": "13.43", "DilutedEarningsPerShareAfterExtraordinaryItems": "13.41",
        "PaidUpValueOfEquityShareCapital": "15418600000", "FaceValueOfEquityShareCapital": "1",
        "PercentageOfGrossNpa": "0", "PercentageOfNpa": "0",
    }
    facts.update(override)
    return _xbrl([(tag, "Q", v) for tag, v in facts.items()] + [("Income", "H", "2624690500000")], SEP)


def test_bank_results_format_is_read_and_its_identities_checked():
    f = parse_filing_xbrl(_bank_xml(), SEP_META)
    assert f.format == "bank"
    assert f.revenue == 1293586900000  # total income
    assert f.net_income == 207000300000
    assert f.net_interest_income == pytest.approx(951316300000 - 506674300000)
    assert f.operating_profit == 328715400000  # pre-provision operating profit, as reported
    assert f.finance_costs is None  # interest expended is the bank's cost of business, not a finance cost
    assert f.gross_npa_pct is None and f.net_npa_pct is None  # 0 in consolidated results = not disclosed
    m = analytics.build_company_metrics(REF, [f], "bank")
    status = {c.metric: c.status for c in m.checks}
    assert status["bank_income"] == "verified"
    assert status["bank_pbt"] == "verified"  # 32,871.5 - 4,209.0 - 837.1 = 27,825.5 Cr
    assert status["eps"] == "verified"


def test_bank_profit_that_does_not_reconcile_is_flagged():
    f = parse_filing_xbrl(_bank_xml(ProfitLossFromOrdinaryActivitiesBeforeTax="300000000000"), SEP_META)
    m = analytics.build_company_metrics(REF, [f], "bank")
    assert next(c for c in m.checks if c.metric == "bank_pbt").status == "mismatch"
    assert m.verification_status == "mismatch"


def test_insurer_results_format_uses_net_premium_and_solvency():
    xml = _xbrl([
        ("GrossPremiumIncome", "Q", "225021500000"), ("NetPremiumIncome", "Q", "218557900000"),
        ("ProfitLossBeforeTax", "Q", "5405000000"), ("ProfitLossAfterTaxAndExtraordinaryItems", "Q", "5216000000"),
        ("BasicAndDilutedEPSAfterExtraordinaryItemsNetOfTaxExpenseForThePeriodNotToBeAnnualized", "Q", "2.41"),
        ("SolvencyRatio", "Q", "1.8"), ("ExpensesOfManagementRatio", "Q", "0.2195"),
    ], SEP)
    f = parse_filing_xbrl(xml, SEP_META)
    assert f.format == "insurer"
    assert f.revenue == 218557900000 and f.net_income == 5216000000
    assert f.eps_basic == f.eps_diluted == 2.41
    m = analytics.build_company_metrics(REF, [f], "insurer")
    assert m.solvency_ratio == 1.8 and m.expense_ratio == 0.2195
    eps = next(c for c in m.checks if c.metric == "eps")
    assert eps.status == "unavailable" and "face value" in eps.detail


def test_nbfc_filing_with_interest_tags_is_still_ind_as_and_margin_is_pre_tax():
    xml = _xbrl([
        ("RevenueFromOperations", "Q", "245464000000"), ("InterestEarned", "Q", "1"),
        ("ProfitBeforeExceptionalItemsAndTax", "Q", "85335000000"), ("FinanceCosts", "Q", "80000000000"),
        ("OtherIncome", "Q", "300000000"), ("ProfitLossForPeriod", "Q", "62662000000"),
    ], SEP)
    f = parse_filing_xbrl(xml, SEP_META)
    assert f.format == "indas" and f.revenue == 245464000000
    quarters = [f, *[Filing(**{**f.__dict__, "period_end": end, "url": end}) for end in ("2026-06-30", "2026-03-31", "2025-12-31")]]
    m = analytics.build_company_metrics(REF, quarters, "lender")
    assert m.operating_margin == pytest.approx(85335000000 / 245464000000)  # finance costs not added back


def test_sector_insights_speak_the_sectors_language():
    banks = []
    for short, cti_npa in (("A", (0.40, 0.012)), ("B", (0.55, 0.025))):
        c = _company(short, 100)
        c.cost_to_income, c.gross_npa_pct, c.revenue_growth_yoy = cti_npa[0], cti_npa[1], 0.1
        banks.append(c)
    concentration = analytics.compute_revenue_share(banks)
    insights = analytics.build_insights(banks, analytics.compute_aggregates(banks), concentration, "bank")
    text = " ".join(i.title for i in insights)
    assert "total income" in text and "leanest" in text and "gross NPA 1.20%" in text


def test_swapped_owners_and_minority_tags_are_caught_by_eps():
    # Glenmark, Mar-2026: owners' profit and minority interest tagged the wrong
    # way round. Total less minority still "adds up", so only EPS x shares
    # (Rs 10.68 x 28.22 Cr shares = Rs 301.4 Cr) shows which one is the owners'.
    xml = _xbrl([
        ("RevenueFromOperations", "Q", "37710000000"),
        ("ProfitLossForPeriod", "Q", "3013190000"),
        ("ProfitOrLossAttributableToOwnersOfParent", "Q", "-950000"),
        ("ProfitOrLossAttributableToNonControllingInterests", "Q", "3014140000"),
        ("BasicEarningsLossPerShareFromContinuingAndDiscontinuedOperations", "Q", "10.68"),
        ("PaidUpValueOfEquityShareCapital", "Q", "282200000"),
        ("FaceValueOfEquityShareCapital", "Q", "1"),
    ], CTX)
    f = parse_filing_xbrl(xml, META)
    assert f.net_income == 3014140000
    assert any("swapped" in n for n in f.notes)


def test_revised_filing_without_broadcast_date_counts_as_the_newest():
    from datetime import datetime

    from app.industry.nse import _filed

    original = {"broadcast_Date": "18-Oct-2025 21:11:57", "xbrl": "https://x/INTEGRATED_FILING_BANKING_1553913_18102025091157_WEB.xml"}
    revised = {"broadcast_Date": None, "xbrl": "https://x/INTEGRATED_FILING_BANKING_1556434_24102025053748_WEB.xml"}
    assert _filed(revised) == datetime(2025, 10, 24, 5, 37, 48)
    assert _filed(revised) > _filed(original)
    assert _filed({"xbrl": "https://x/odd.xml"}) == datetime.min


def test_every_sector_loads_with_ten_companies_and_its_profile():
    profiles = {i.id: i.profile for i in list_industries()}
    assert profiles["banking"] == "bank"
    assert {"fmcg", "automobiles", "pharmaceuticals", "metals-mining"} <= profiles.keys()
    for summary in list_industries():
        assert get_industry(summary.id).companies and summary.company_count == len(get_industry(summary.id).companies)
    assert find_universe_company("M&M").symbol == "M&M.NS"


def test_a_shorter_name_inside_a_longer_one_is_not_a_second_company():
    assert [c.nse for c in find_universe_mentions("compare State Bank of India with Union Bank of India")] == ["SBIN", "UNIONBANK"]
    assert [c.nse for c in find_universe_mentions("how is Bank of India doing")] == ["BANKINDIA"]
    assert [c.nse for c in find_universe_mentions("Tech Mahindra revenue")] == ["TECHM"]
    assert [c.nse for c in find_universe_mentions("Tech Mahindra vs Mahindra & Mahindra")] == ["TECHM", "M&M"]
