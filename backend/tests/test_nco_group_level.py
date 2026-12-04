"""Phase 1: group codes keep level=group (never remapped to subdivision)."""
from __future__ import annotations

import csv
import os

import pytest

from app.services.classification.nco_matching import validate_and_rebuild_hierarchy
from app.services.classification.nco_pipeline import build_index, rank_occupation

CSV_PATH = os.path.join(
    os.path.dirname(os.path.dirname(__file__)),
    "data",
    "nco_2015_concordance.csv",
)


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


@pytest.fixture(scope="module")
def concordance_rows():
    return _load_concordance_rows()


def test_other_sales_workers_stays_group_after_validate(nco_index, concordance_rows, monkeypatch):
    result = rank_occupation("Other Sales Workers", nco_index)
    assert result is not None
    assert result.get("code") == "524"
    assert result.get("level") == "group"

    monkeypatch.setattr(
        "app.services.classification.nco_matching._load_all_codes",
        lambda _conn: concordance_rows,
    )
    validated = validate_and_rebuild_hierarchy(dict(result), conn=object())
    assert validated.get("level") == "group"
    assert validated.get("code") == "524"
    assert validated.get("group_code") == "524"
    assert validated.get("title")
