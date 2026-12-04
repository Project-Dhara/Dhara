"""Byte-identity of NCO occupation (deep-first) and hierarchy (shallow-first) search_text."""
from __future__ import annotations

import csv
import json
import os
from pathlib import Path

from app.services.classification.nco_pipeline import _index_content_hash, build_index

CSV_PATH = os.path.join(
    os.path.dirname(os.path.dirname(__file__)),
    "data",
    "nco_2015_concordance.csv",
)
FIXTURE = Path(__file__).resolve().parent / "fixtures" / "nco_search_text_identity.json"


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


def test_nco_search_text_and_content_hash_match_fixture():
    assert FIXTURE.is_file(), f"missing fixture {FIXTURE}"
    expected = json.loads(FIXTURE.read_text(encoding="utf-8"))
    rows = _load_concordance_rows()
    index = build_index(rows)
    occ = [
        {"code": d["nco_code"], "search_text": d["search_text"]}
        for d in index["docs"]
    ]
    hier = [
        {"level": d["level"], "code": d["code"], "search_text": d["search_text"]}
        for d in (index.get("hierarchy") or {}).get("docs") or []
    ]
    assert occ == expected["occupation_search_texts"]
    assert hier == expected["hierarchy_search_texts"]
    assert _index_content_hash(rows) == expected["content_hash"]
    # Spot-check join order: occupation deep-first, hierarchy shallow-first sample.
    sample = next(d for d in index["docs"] if d["nco_code"] == "1111.0100")
    parts = sample["search_text"].split(" | ")
    assert parts[0] == sample["title"]
    assert parts[-1]  # division last
    fam = next(
        d for d in (index.get("hierarchy") or {}).get("docs") or []
        if d["level"] == "family" and d["code"] == "1111"
    )
    fam_parts = fam["search_text"].split(" | ")
    assert fam_parts[0]  # starts with division (shallow)
