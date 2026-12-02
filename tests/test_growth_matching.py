from app.verify.growth import match_segments


def test_exact_and_spelling_variants_pair_up():
    now = ["financial services", "fiancial services x", "hi tech", "retails", "energy utilities resources and services", "manufacturing"]
    before = ["financial services", "hi-tech", "retail", "energy, utilities, resources and services", "manufacturing"]
    pairs = match_segments(now, before)
    assert pairs["financial services"] == "financial services"
    assert pairs["hi tech"] == "hi-tech"
    assert pairs["retails"] == "retail"
    assert pairs["energy utilities resources and services"] == "energy, utilities, resources and services"
    assert "fiancial services x" not in pairs  # prior segment already taken


def test_typo_matches_but_different_segments_do_not():
    pairs = match_segments(["fiancial services", "retail"], ["financial services", "real estate"])
    assert pairs == {"fiancial services": "financial services"}
