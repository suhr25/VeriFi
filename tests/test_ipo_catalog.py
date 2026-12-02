from app.ipo import catalog


LIVE = [
    {"symbol": "MATANGI", "company_name": "Matangi Rubber Limited", "board": "mainboard", "status": "open", "open_date": "2026-12-01",
     "close_date": "2026-12-03", "listing_date": None, "price_band_low": 163.0, "price_band_high": 172.0, "issue_price": None,
     "subscription_times": 17.97, "stored_id": None},
]
PAST = [
    {"symbol": "LICI", "company_name": "Life Insurance Corporation of India", "board": "mainboard", "status": "listed", "open_date": "2022-05-04",
     "close_date": "2022-05-09", "listing_date": "2022-05-17", "price_band_low": 902.0, "price_band_high": 949.0, "issue_price": 949.0,
     "subscription_times": None, "stored_id": None},
    {"symbol": "METALIC", "company_name": "Metalic Works Limited", "board": "sme", "status": "listed", "open_date": "2024-01-01",
     "close_date": "2024-01-03", "listing_date": "2024-01-08", "price_band_low": 50.0, "price_band_high": 50.0, "issue_price": 50.0,
     "subscription_times": None, "stored_id": None},
    {"symbol": "MATANGI", "company_name": "Matangi Rubber Limited", "board": "mainboard", "status": "closed", "open_date": "2026-12-01",
     "close_date": "2026-12-03", "listing_date": None, "price_band_low": 163.0, "price_band_high": 172.0, "issue_price": None,
     "subscription_times": None, "stored_id": None},
]


def _fake(monkeypatch):
    catalog._cache.clear()
    monkeypatch.setattr(catalog, "_load_live", lambda: [dict(r) for r in LIVE])
    monkeypatch.setattr(catalog, "_load_past", lambda: [dict(r) for r in PAST])
    monkeypatch.setattr(catalog, "_stored", lambda: {})


def test_open_issue_wins_over_past_list_and_comes_first(monkeypatch):
    _fake(monkeypatch)
    rows = catalog.catalog()
    assert [r["symbol"] for r in rows][0] == "MATANGI"
    matangi = rows[0]
    assert matangi["status"] == "open" and matangi["subscription_times"] == 17.97
    assert len(rows) == 3


def test_search_matches_word_starts_and_symbols(monkeypatch):
    _fake(monkeypatch)
    assert [r["symbol"] for r in catalog.search("lic")["items"]] == ["LICI"]  # not "Metalic"
    assert [r["symbol"] for r in catalog.search("life insurance")["items"]] == ["LICI"]
    assert [r["symbol"] for r in catalog.search("", board="sme")["items"]] == ["METALIC"]
    out = catalog.search("", status="open")
    assert out["total"] == 1 and out["counts"]["listed"] == 2


def test_dates_and_prices_parse():
    assert catalog._date("03-DEC-2026") == "2026-12-03"
    assert catalog._date("2026-12-03 00:00:00") == "2026-12-03"
    assert catalog._date("-") is None
    assert catalog._prices("Rs.163 to Rs.172") == (163.0, 172.0)


def test_ask_cites_exchange_facts_without_web(monkeypatch):
    _fake(monkeypatch)
    monkeypatch.setattr(catalog, "_nse_json", lambda path: {"issueInfo": {"dataList": [{"title": "Bid Lot", "value": "87 Equity Shares"}]},
                                                           "bidDetails": [{"category": "Total", "noOfTime": "17.97"}]})
    import app.answer.brief as brief
    monkeypatch.setattr(brief, "search_available", lambda: False)

    class FakeLLM:
        def complete_json(self, system, user, schema_model, **kw):
            assert "87 Equity Shares" in user and "Total 17.97x" in user
            return schema_model(answer="Lot size is 87 shares; subscribed 17.97 times.", sources=[1, 9])

    import app.llm
    monkeypatch.setattr(app.llm, "get_llm_provider", lambda: FakeLLM())
    out = catalog.ask("matangi", "lot size and subscription?")
    assert out["llm"] and "87" in out["answer"]
    assert [s["n"] for s in out["sources"]] == [1]  # the invalid citation 9 is dropped
    assert catalog.ask("matangi", "lot size and subscription?")["cached"] is True
    assert catalog.ask("NOPE", "x") is None
