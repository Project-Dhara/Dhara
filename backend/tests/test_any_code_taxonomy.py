"""Any-code taxonomy: convert-spec, generic match, alias isolation, compatibility.

Quality calibration for NIC is intentionally out of scope — these tests prove
the generic engine plumbing only.
"""
from __future__ import annotations

import os
import time
from pathlib import Path

import pytest

from app.services.classification.generic_pipeline import (
    build_generic_index,
    match_generic_values,
    rank_generic,
)
from app.services.classification.taxonomy_flags import (
    aliases_allowed_for_profile,
    classification_aliases_enabled,
)
from app.services.classification.taxonomy_spec import (
    PROFILE_GENERIC,
    TaxonomySpec,
    convert_spec,
)
from app.services.standards.generic_csv import parse_mapped_concordance, preview_concordance_csv

FIXTURE = Path(__file__).resolve().parents[1] / "data" / "fixtures" / "nic_like_sample.csv"

NIC_MAPPING = [
    {"label": "Section", "code_column": "Section_Code", "title_column": "Section_Title"},
    {"label": "Division", "code_column": "Division_Code", "title_column": "Division_Title"},
    {"label": "Group", "code_column": "Group_Code", "title_column": "Group_Title"},
    {"label": "Class", "code_column": "Class_Code", "title_column": "Class_Title"},
    {"label": "Subclass", "code_column": "Subclass_Code", "title_column": "Subclass_Title"},
]


@pytest.fixture
def nic_bytes():
    return FIXTURE.read_bytes()


def test_aliases_never_for_generic_profile(monkeypatch):
    monkeypatch.delenv("DHARA_GENERIC_TAXONOMY", raising=False)
    monkeypatch.setenv("DHARA_NCO_ALIASES", "1")
    assert classification_aliases_enabled() is True
    assert aliases_allowed_for_profile("nco_2015") is True
    assert aliases_allowed_for_profile("generic") is False
    monkeypatch.setenv("DHARA_GENERIC_TAXONOMY", "1")
    monkeypatch.delenv("DHARA_NCO_ALIASES", raising=False)
    assert classification_aliases_enabled() is False
    assert aliases_allowed_for_profile("nco_2015") is False


def test_preview_nic_like(nic_bytes):
    prev = preview_concordance_csv(nic_bytes)
    assert "Section_Code" in prev["columns"]
    assert prev["row_count"] >= 10
    assert prev["suggested_pairs"]


def test_convert_spec_independent_levels(nic_bytes):
    spec, nodes = parse_mapped_concordance(nic_bytes, NIC_MAPPING)
    assert spec.profile == PROFILE_GENERIC
    assert spec.leaf == "subclass"
    assert spec.level_keys() == ["section", "division", "group", "class", "subclass"]
    # Not NCO keys
    assert "occupation" not in spec.level_keys()
    leaf_nodes = [n for n in nodes if n["level_key"] == "subclass"]
    assert leaf_nodes
    # Leading-zero-ish / text codes preserved
    codes = {n["code"] for n in leaf_nodes}
    assert "01111" in codes
    assert all(isinstance(n["code"], str) for n in nodes)


def test_hierarchy_parent_child_consistency(nic_bytes):
    spec, nodes = parse_mapped_concordance(nic_bytes, NIC_MAPPING)
    by = {(n["level_key"], n["code"]): n for n in nodes}
    for n in nodes:
        if n["level_key"] == "section":
            assert n.get("parent_code") in (None, "")
            continue
        parent = n.get("parent_code")
        assert parent, n
        # Parent exists at previous level
        depth = next(lv.depth for lv in spec.levels if lv.key == n["level_key"])
        parent_key = spec.levels[depth - 1].key
        assert (parent_key, parent) in by


def test_generic_rank_exact_and_mid_level(nic_bytes, monkeypatch):
    monkeypatch.setenv("DHARA_GENERIC_TAXONOMY", "1")
    spec, nodes = parse_mapped_concordance(nic_bytes, NIC_MAPPING)
    index = build_generic_index(nodes, spec)
    leaf = rank_generic("Growing of wheat", index)
    assert leaf is not None
    assert leaf["code"] == "01111"
    assert leaf["level_key"] == "subclass"
    assert leaf["auto_fill"] is False
    mid = rank_generic("Manufacture of bakery products", index)
    assert mid is not None
    assert mid["code"] == "107"
    assert mid["level_key"] == "group"


def test_generic_match_enrich_confirm_only(nic_bytes, monkeypatch):
    monkeypatch.setenv("DHARA_GENERIC_TAXONOMY", "1")
    spec, nodes = parse_mapped_concordance(nic_bytes, NIC_MAPPING)
    matches = match_generic_values(
        ["Growing of rice", "Grocery retail"],
        nodes=nodes,
        spec=spec,
        standard_id=99,
        version=1,
        content_hash="test",
    )
    for m in matches.values():
        assert m is None or m.get("auto_fill") is False


def test_poisoned_nco_alias_does_not_affect_generic(nic_bytes, monkeypatch):
    """Compatibility: alias tables must not leak into generic ranking."""
    monkeypatch.setenv("DHARA_GENERIC_TAXONOMY", "1")
    monkeypatch.setenv("DHARA_NCO_ALIASES", "1")  # even if forced on…
    assert aliases_allowed_for_profile("generic") is False
    spec, nodes = parse_mapped_concordance(nic_bytes, NIC_MAPPING)
    index = build_generic_index(nodes, spec)
    hit = rank_generic("Growing of wheat", index)
    assert hit["code"] == "01111"
    assert hit["source"] == "generic_pipeline"


def test_export_headers_for_nic_name():
    from app.services.classification.taxonomy_spec import default_headers_for_name

    assert default_headers_for_name("NIC") == ("NIC codes", "NIC definition")


def test_provenance_snapshot_nic_headers():
    from app.services.classification.provenance import snapshot_provenance

    snap = snapshot_provenance(
        standard_id=7,
        standard_version=1,
        header_code="NIC codes",
        header_definition="NIC definition",
    )
    assert snap["confirmedHeaderCode"] == "NIC codes"
    assert snap["confirmedHeaderDefinition"] == "NIC definition"


def test_perf_smoke_synthetic_index():
    """Soft budget: build + rank on a few thousand nodes (not quality)."""
    levels = [
        {"label": "L0", "level_key": "l0"},
        {"label": "L1", "level_key": "l1"},
        {"label": "L2", "level_key": "l2"},
    ]
    spec = convert_spec(mapping=levels, profile=PROFILE_GENERIC)
    nodes = []
    for i in range(2000):
        nodes.append({
            "level_key": "l0",
            "code": str(i // 100),
            "title": f"Section {i // 100}",
            "parent_code": None,
            "extras": {},
        })
        nodes.append({
            "level_key": "l1",
            "code": str(i // 10),
            "title": f"Division {i // 10}",
            "parent_code": str(i // 100),
            "extras": {},
        })
        nodes.append({
            "level_key": "l2",
            "code": f"{i:04d}",
            "title": f"Leaf item {i}",
            "parent_code": str(i // 10),
            "extras": {},
        })
    # Dedup
    uniq = {(n["level_key"], n["code"]): n for n in nodes}
    nodes = list(uniq.values())
    t0 = time.perf_counter()
    index = build_generic_index(nodes, spec)
    for i in range(50):
        rank_generic(f"Leaf item {i}", index)
    elapsed = time.perf_counter() - t0
    assert elapsed < 8.0, f"perf smoke too slow: {elapsed:.2f}s"
    assert len(index["docs"]) == len(nodes)


def test_flag_off_preview_still_needs_flag(monkeypatch, nic_bytes):
    """Preview API is flag-gated at route; parse itself works offline."""
    monkeypatch.delenv("DHARA_GENERIC_TAXONOMY", raising=False)
    # Pure parse does not check flag — route does.
    spec, nodes = parse_mapped_concordance(nic_bytes, NIC_MAPPING)
    assert len(nodes) > 0
