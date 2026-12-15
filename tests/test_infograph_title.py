import pytest

from app.services.infograph_title import title_lines


@pytest.mark.parametrize("title, first, big, last", [
    ("Miss Generation 2026/2027", "Miss", ["Generation"], "2026/2027"),
    ("G at Bb  Candelaria 2026  - Power Scents Award ", "", ["G at Bb Candelaria 2026"], "Power Scents Award"),
    ("Mr & Ms Nursing  - Power Scents Award 2026", "Mr & Ms", ["Nursing"], "Power Scents Award 2026"),
    ("Grandma Universe -2026", "", ["Grandma Universe"], "2026"),
    ("Face of Nemash 2027", "Face of", ["Nemash"], "2027"),
    ("BINIBINING SAN JUAN-POWER SCENTS AMBASSADRESS AWARD 2026", "BINIBINING",
     ["SAN JUAN-POWER SCENTS", "AMBASSADRESS AWARD"], "2026"),
    ("Miss | Grand | Final 2026", "Miss", ["Grand"], "Final 2026"),
    ("miss", "", ["miss"], ""),
    ("", "", [""], ""),
])
def test_title_lines(title, first, big, last):
    t = title_lines(title)
    assert (t["first"], t["big"], t["last"]) == (first, big, last)


def test_reference_design_sizes():
    t = title_lines("Miss Generation 2026/2027")
    assert (t["first_size"], t["big_size"], t["last_size"], t["top"]) == (41, 68, 41, 203)
