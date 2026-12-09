"""Terms & Conditions page (/info/terms-and-conditions) and services/terms.py."""
from app.services.terms import split_sections


def test_terms_page_splits_into_numbered_sections(browser):
    r = browser.get("/info/terms-and-conditions")
    assert r.status_code == 200 and r.text.count('class="pvt-card pvt-section"') == 15
    assert 'href="#basic-terms"' in r.text and 'id="community-guidelines"' in r.text
    assert '<div class="pvt-callout"><p><em>ARBITRATION NOTICE' in r.text
    assert "<h3>Limitation of Liability; Waiver</h3>" in r.text  # sub-heading stays inside its section
    assert "Tahoma" not in r.text and "<li><p>1. No Refund" not in r.text


def test_terms_split_sections_edge_cases():
    big = '<span style="font-size: 16px">{}</span>'
    d = split_sections(
        '<p>Lead line<br></p><p>Intro <span style="color:red">text</span>.</p>'
        f'<p>{big.format("A &amp; B")}</p><ol><li><p>1. First</p></li></ol><p>Short title</p>'
        f'<p>{big.format("A &amp; B")}</p><p><a href="javascript:alert(1)">bad</a> <a href="/ok">ok</a></p><h2>Real</h2>'
    )
    assert d["lead"] == "Lead line" and d["intro"] == ["<p>Intro text.</p>"] and d["callout"] == []
    assert [(s["id"], s["num"]) for s in d["sections"]] == [("a-b", "01"), ("a-b-2", "02"), ("real", "03")]
    assert d["sections"][0]["title"] == "A & B"
    assert d["sections"][0]["html"] == "<ol><li><p>First</p></li></ol><h3>Short title</h3>"
    assert d["sections"][1]["html"] == '<p>bad <a href="/ok">ok</a></p>'
    assert split_sections(None) == {"lead": "", "intro": [], "callout": [], "sections": []}
    assert split_sections("<p><script>x</script>&lt;b&gt;</p>")["lead"] == "x&lt;b&gt;"
