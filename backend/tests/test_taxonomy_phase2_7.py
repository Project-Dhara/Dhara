"""Phases 2–7: TaxonomySpec, provenance, confirm-only, export headers, weights."""
from __future__ import annotations

import json

from app.services.classification.confirm_only import (
    CANDIDATE_LIMIT,
    apply_confirm_only,
    ensure_candidate_list,
)
from app.services.classification.provenance import (
    backfill_nco_provenance,
    column_has_confirmed_codes,
    reset_provenance_if_empty,
    stable_column_id,
    uniquify_headers,
)
from app.services.classification.taxonomy_spec import (
    NCO_HEADER_CODE,
    NCO_HEADER_DEFINITION,
    content_hash_for_rows,
    convert_spec,
    default_headers_for_name,
    nco_2015_spec,
    weights_for,
)


def test_nco_headers_exact_strings():
    assert default_headers_for_name("NCO 2015") == (NCO_HEADER_CODE, NCO_HEADER_DEFINITION)
    assert default_headers_for_name("NIC") == ("NIC codes", "NIC definition")


def test_convert_spec_and_weights():
    spec = convert_spec(level_keys=["section", "division", "group"])
    assert spec.level_keys() == ["section", "division", "group"]
    assert weights_for(profile="nco", level_key="occupation")["alias"] == 0.10
    generic = weights_for(profile="generic", depth=4)
    # Generic depth bands have no alias slot (NCO-only dead weight).
    assert "alias" not in generic
    assert "lexical" in weights_for(profile="generic", depth=0)


def test_content_hash_stable():
    rows = [
        {"nco_code": "2", "occupation_title": "B"},
        {"nco_code": "1", "occupation_title": "A"},
    ]
    h1 = content_hash_for_rows(rows)
    h2 = content_hash_for_rows(list(reversed(rows)))
    assert h1 == h2
    assert len(h1) == 64


def test_stable_column_id_deterministic():
    a = stable_column_id(table_or_draft_id="t1", original_source_header="Occupation", occurrence_index=0)
    b = stable_column_id(table_or_draft_id="t1", original_source_header="Occupation", occurrence_index=0)
    c = stable_column_id(table_or_draft_id="t1", original_source_header="Occupation", occurrence_index=1)
    assert a == b and a != c


def test_backfill_provenance_idempotent():
    cls = {
        "Occupation": [
            {"code": "23", "value": "Teachers", "definition": "Teaching"},
            {"code": "", "value": "Other", "definition": ""},
        ]
    }
    updated, n = backfill_nco_provenance(cls, nco_standard_id=1)
    assert n == 1
    meta = updated["Occupation"]
    assert meta["confirmedClassificationStandardId"] == 1
    assert meta["confirmedHeaderCode"] == NCO_HEADER_CODE
    assert meta["confirmedHeaderDefinition"] == NCO_HEADER_DEFINITION
    _, n2 = backfill_nco_provenance(updated, nco_standard_id=1)
    assert n2 == 0


def test_reset_provenance_when_last_code_cleared():
    meta = {
        "codes": [{"code": "", "value": "x", "definition": ""}],
        "confirmedClassificationStandardId": 1,
        "confirmedHeaderCode": NCO_HEADER_CODE,
        "confirmedHeaderDefinition": NCO_HEADER_DEFINITION,
    }
    out = reset_provenance_if_empty(meta)
    assert "confirmedClassificationStandardId" not in out
    assert not column_has_confirmed_codes(out.get("codes"))


def test_uniquify_headers_same_standard():
    pairs = [
        ("Occupation", NCO_HEADER_CODE, NCO_HEADER_DEFINITION),
        ("Job title", NCO_HEADER_CODE, NCO_HEADER_DEFINITION),
    ]
    out = uniquify_headers(pairs)
    assert out[0][1] == NCO_HEADER_CODE
    assert "Job title" in out[1][1]
    assert out[0][1] != out[1][1]


def test_confirm_only_forces_auto_fill_false(monkeypatch):
    monkeypatch.setenv("DHARA_GENERIC_TAXONOMY", "1")
    result = {
        "code": "52",
        "level": "subdivision",
        "title": "Sales Workers",
        "confidence": "high",
        "auto_fill": True,
        "status": "exact_match",
        "alternatives": [
            {"level": "group", "code": "524", "title": "Other Sales Workers", "score": 0.5},
        ],
    }
    out = apply_confirm_only(result)
    assert out["auto_fill"] is False
    assert out["needs_manual_review"] is True
    assert out["match_strength"] == "strong_match"
    alts = out["alternatives"]
    assert any(a.get("none_of_these") for a in alts)
    assert len([a for a in alts if not a.get("none_of_these")]) <= CANDIDATE_LIMIT


def test_confirm_only_noop_when_flag_off(monkeypatch):
    monkeypatch.delenv("DHARA_GENERIC_TAXONOMY", raising=False)
    result = {"auto_fill": True, "status": "exact_match", "confidence": "high", "code": "1"}
    assert apply_confirm_only(result)["auto_fill"] is True


def test_best_per_level_in_candidates():
    alts = [
        {"level": "occupation", "code": "1111.0100", "score": 0.9},
        {"level": "occupation", "code": "1111.0200", "score": 0.8},
        {"level": "family", "code": "1111", "score": 0.7},
        {"level": "group", "code": "111", "score": 0.6},
        {"level": "subdivision", "code": "11", "score": 0.5},
        {"level": "division", "code": "1", "score": 0.4},
    ]
    out = ensure_candidate_list(alts, limit=8)
    levels = {a["level"] for a in out if not a.get("none_of_these")}
    assert {"occupation", "family", "group", "subdivision", "division"} <= levels
    assert out[-1].get("none_of_these") is True


def test_nco_spec_json_roundtrip():
    from app.services.classification.taxonomy_spec import NCO_LEVELS, TaxonomySpec

    spec = nco_2015_spec()
    raw = json.loads(json.dumps(spec.to_dict()))
    restored = TaxonomySpec.from_dict(raw)
    assert restored.level_keys() == list(NCO_LEVELS)


def test_export_prefers_snapped_headers():
    from app.services.catalogue.group_export import _preferred_pair_bases

    classifications = {
        "Occupation": {
            "codes": [{"code": "23", "value": "Teachers", "definition": "Teaching"}],
            "confirmedHeaderCode": NCO_HEADER_CODE,
            "confirmedHeaderDefinition": NCO_HEADER_DEFINITION,
        }
    }
    assert _preferred_pair_bases("Occupation", classifications=classifications) == (
        NCO_HEADER_CODE,
        NCO_HEADER_DEFINITION,
    )
