"""Phase 0/1: taxonomy feature flags and dead alias weight."""
from __future__ import annotations

from app.services.classification.nco_pipeline import _LEVEL_WEIGHTS, _combine
from app.services.classification import taxonomy_flags as flags


def test_generic_taxonomy_flag_defaults_off(monkeypatch):
    monkeypatch.delenv("DHARA_GENERIC_TAXONOMY", raising=False)
    assert flags.generic_taxonomy_enabled() is False
    monkeypatch.setenv("DHARA_GENERIC_TAXONOMY", "1")
    assert flags.generic_taxonomy_enabled() is True
    monkeypatch.setenv("DHARA_GENERIC_TAXONOMY", "false")
    assert flags.generic_taxonomy_enabled() is False


def test_aliases_on_while_generic_flag_off(monkeypatch):
    monkeypatch.delenv("DHARA_NCO_ALIASES", raising=False)
    monkeypatch.delenv("DHARA_GENERIC_TAXONOMY", raising=False)
    assert flags.classification_aliases_enabled() is True


def test_aliases_off_when_generic_flag_on(monkeypatch):
    monkeypatch.delenv("DHARA_NCO_ALIASES", raising=False)
    monkeypatch.setenv("DHARA_GENERIC_TAXONOMY", "1")
    assert flags.classification_aliases_enabled() is False


def test_nco_aliases_override(monkeypatch):
    monkeypatch.setenv("DHARA_GENERIC_TAXONOMY", "1")
    monkeypatch.setenv("DHARA_NCO_ALIASES", "1")
    assert flags.classification_aliases_enabled() is True
    monkeypatch.delenv("DHARA_GENERIC_TAXONOMY", raising=False)
    monkeypatch.setenv("DHARA_NCO_ALIASES", "0")
    assert flags.classification_aliases_enabled() is False


def test_aliases_allowed_for_profile(monkeypatch):
    monkeypatch.delenv("DHARA_GENERIC_TAXONOMY", raising=False)
    monkeypatch.setenv("DHARA_NCO_ALIASES", "1")
    assert flags.aliases_allowed_for_profile("nco_2015") is True
    assert flags.aliases_allowed_for_profile("generic") is False


def test_occupation_alias_weight_stays_dead_not_renormalized():
    """Zero alias signal must not drop the 0.10 slot from the denominator."""
    signals = {
        "semantic": 0.8,
        "rerank": 0.7,
        "lexical": 0.6,
        "alias": 0.0,
        "context": 0.0,
        "hierarchy": 0.0,
    }
    score = _combine(signals, use_context=False, use_hierarchy=False, level="occupation")
    w = _LEVEL_WEIGHTS["occupation"]
    expected_den = w["semantic"] + w["rerank"] + w["lexical"] + w["alias"]
    expected = (
        w["semantic"] * 0.8 + w["rerank"] * 0.7 + w["lexical"] * 0.6
    ) / expected_den
    assert abs(score - expected) < 1e-9
    without_alias_den = w["semantic"] + w["rerank"] + w["lexical"]
    inflated = (
        w["semantic"] * 0.8 + w["rerank"] * 0.7 + w["lexical"] * 0.6
    ) / without_alias_den
    assert inflated > score
