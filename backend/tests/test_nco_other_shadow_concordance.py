"""Real-concordance Other-X shadow pairs with legacy crosswalk disabled."""
from __future__ import annotations

import csv
import os

import pytest

from app.services.classification.nco_pipeline import build_index, rank_occupation

CSV_PATH = os.path.join(
    os.path.dirname(os.path.dirname(__file__)),
    "data",
    "nco_2015_concordance.csv",
)

# (plain subdivision title, subdivision code, Other group title, group code)
SHADOW_PAIRS = [
    ("Health Professionals", "22", "Other Health Professionals", "226"),
    ("Teaching Professionals", "23", "Other Teaching Professionals", "235"),
    ("Health Associate Professionals", "32", "Other Health Associate Professionals", "325"),
    ("Personal Service Workers", "51", "Other Personal Services Workers", "516"),
    ("Sales Workers", "52", "Other Sales Workers", "524"),
    ("Stationary Plant and Machine Operators", "81", "Other Stationary Plant and Machine Operators", "818"),
]


def _load_concordance_rows():
    rows = []
    with open(CSV_PATH, newline="", encoding="utf-8-sig") as f:
        for r in csv.DictReader(f):
            code = (r.get("NCO_2015_Code") or "").strip()
            title = (r.get("Occupation_Title") or "").strip()
            if not code or not title:
                continue
            rows.append({
                "nco_code": code,
                "occupation_title": title,
                "division_code": (r.get("Division_Code") or "").strip(),
                "division_title": (r.get("Division_Title") or "").strip(),
                "subdivision_code": (r.get("SubDivision_Code") or "").strip(),
                "subdivision_title": (r.get("SubDivision_Title") or "").strip(),
                "group_code": (r.get("Group_Code") or "").strip(),
                "group_title": (r.get("Group_Title") or "").strip(),
                "family_code": (r.get("Family_Code") or "").strip(),
                "family_title": (r.get("Family_Title") or "").strip(),
            })
    return rows


@pytest.fixture(scope="module")
def nco_index():
    return build_index(_load_concordance_rows())


@pytest.mark.parametrize(
    "plain,sub_code,other,group_code",
    SHADOW_PAIRS,
    ids=[p[1] for p in SHADOW_PAIRS],
)
def test_plain_x_vs_other_x_on_real_concordance(nco_index, plain, sub_code, other, group_code):
    """Crosswalk is not used — rank_occupation only (proves ranking, not seed map)."""
    plain_hit = rank_occupation(plain, nco_index)
    assert plain_hit is not None, plain
    assert plain_hit.get("code") == sub_code, plain_hit
    assert plain_hit.get("level") == "subdivision"
    assert "Other" not in (plain_hit.get("title") or "")

    other_hit = rank_occupation(other, nco_index)
    assert other_hit is not None, other
    assert other_hit.get("code") == group_code, other_hit
    assert other_hit.get("level") == "group"
