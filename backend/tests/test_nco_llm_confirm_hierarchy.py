"""_llm_confirm must rebuild hierarchy from the picked node, not the prior top hit."""
from __future__ import annotations

import csv
import os

from app.services.classification import nco_matching as matching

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


class _FakeExtractor:
    def __init__(self, payload: str):
        self._payload = payload
        self.skip_llm = False

    def _complete(self, prompt, max_tokens=160):
        return self._payload


def test_llm_confirm_picks_group_215_not_stale_family_3114(monkeypatch):
    rows = _load_concordance_rows()
    monkeypatch.setattr(matching, "_load_all_codes", lambda conn: rows)

    # Prior top was family 3114 (division 3); LLM picks group 215 (division 2).
    prior = {
        "level": "family",
        "code": "3114",
        "title": "Electronics Engineering Technicians",
        "division_code": "3",
        "division_title": "Technicians and Associate Professionals",
        "subdivision_code": "31",
        "subdivision_title": "Science and Engineering Associate Professionals",
        "group_code": "311",
        "group_title": "Physical and Engineering Science Technicians",
        "family_code": "3114",
        "family_title": "Electronics Engineering Technicians",
        "score": 0.9,
        "confidence_score": 0.9,
        "confidence": "medium",
        "auto_fill": False,
        "needs_manual_review": True,
        "source": "nco_pipeline",
        "status": "needs_review",
        "matching_method": ["semantic"],
        "reason": "stale top",
        "normalized_value": "electrotechnology engineers",
        "source_value": "Electrotechnology Engineers",
        "alternatives": [],
        "candidates": [
            {
                "level": "family",
                "code": "3114",
                "title": "Electronics Engineering Technicians",
                "family_code": "3114",
                "group_code": "311",
                "subdivision_code": "31",
                "division_code": "3",
            },
            {
                "level": "group",
                "code": "215",
                "title": "Electrotechnology Engineers",
                "group_code": "215",
                "subdivision_code": "21",
                "division_code": "2",
            },
        ],
        "ambiguous": True,
        "needs_llm": True,
    }

    extractor = _FakeExtractor(
        '{"code": "215", "reason": "Group Electrotechnology Engineers"}'
    )
    out = matching._llm_confirm(
        extractor, "Electrotechnology Engineers", prior, conn=object()
    )
    assert out is not None
    assert out.get("code") == "215"
    assert out.get("level") == "group"
    assert out.get("division_code") == "2"
    assert out.get("division_title") == "Professionals"
    assert out.get("subdivision_code") == "21"
    assert out.get("subdivision_title") == "Science and Engineering Professionals"
    assert out.get("group_code") == "215"
    assert not out.get("family_code")
    assert not out.get("family_title")


def _hierarchy_prefix_ok(result) -> bool:
    div = str(result.get("division_code") or "")
    sub = str(result.get("subdivision_code") or "")
    grp = str(result.get("group_code") or "")
    fam = str(result.get("family_code") or "")
    occ = str(result.get("nco_code") or result.get("code") or "")
    if sub and div and not sub.startswith(div):
        return False
    if grp and sub and not grp.startswith(sub):
        return False
    if fam and grp and not fam.startswith(grp):
        return False
    level = result.get("level")
    if level == "occupation" and occ and fam and not occ.startswith(fam.split(".")[0][:4] if fam else ""):
        # Occupation codes are fam + suffix; require family prefix of dotted code stem.
        stem = occ.split(".")[0]
        if fam and not stem.startswith(fam):
            return False
    return True


def test_hierarchy_prefix_invariant_batch(monkeypatch):
    from app.services.classification.nco_pipeline import build_index, rank_occupation

    rows = _load_concordance_rows()
    monkeypatch.setattr(matching, "_load_all_codes", lambda conn: rows)
    index = build_index(rows)
    labels = [
        "Health Professionals",
        "Other Health Professionals",
        "Sales Workers",
        "Other Sales Workers",
        "Teaching Professionals",
        "Electrotechnology Engineers",
        "Electrical Engineer, General",
    ]
    for label in labels:
        hit = rank_occupation(label, index)
        assert hit is not None, label
        rebuilt = matching.validate_and_rebuild_hierarchy(dict(hit), conn=object())
        assert _hierarchy_prefix_ok(rebuilt), (label, rebuilt)
