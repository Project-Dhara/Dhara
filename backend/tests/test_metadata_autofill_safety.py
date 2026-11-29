"""Stage 4 safety: field guards, skip/fill, workers default, waiting, keep_alive."""
from __future__ import annotations

import json
from unittest.mock import MagicMock, patch

from app.services.ingestion.wizard.extractor import (
    TableExtractor,
    clear_format_level_cache,
    ollama_keep_alive,
)
from app.services.metadata import metadata_fill as mf
from app.services.metadata.metadata_fill import (
    _clear_caption_like_geography,
    _compact_prefill_geography,
    _fill_empty_group_metadata,
    _guard_geography_from_evidence,
    _guard_last_updated_fields,
    _looks_like_json_junk,
    _prefill_structural_metadata,
    _sanitize_compact_prose_values,
    _self_hosted_metadata_workers,
    mark_metadata_warmed,
    recently_warmed,
)
from app.services.metadata.excel_facts import (
    prepare_kyds_for_compact_llm,
    shrink_facts_for_compact_llm,
)
from app.services.metadata.nmds_llm import (
    METADATA_FIELDS,
    METADATA_RESPONSE_FORMAT,
    compact_metadata_max_tokens,
    generate_metadata_with_llm,
)


class _FakeExtractor:
    def __init__(self, skip_llm=False, self_hosted=False, payload=None):
        self.skip_llm = skip_llm
        self.calls = 0
        self._self_hosted = self_hosted
        self.base_url = "http://127.0.0.1:11434/v1" if self_hosted else None
        self.model_override = "gemma3:1b" if self_hosted else None
        self._raw_provider = "self-hosted" if self_hosted else "openai"
        self._payload = payload
        self._last_complete_stats = {}

    def _complete(self, prompt, max_tokens, **kwargs):
        self.calls += 1
        if self._payload is not None:
            return json.dumps(self._payload)
        return json.dumps({
            "title": "Births",
            "product": "Vital statistics",
            "category": "Health",
            "geography": "Delhi",
            "frequency": "Annual",
            "time_period": "2023",
            "data_source": "Department of Health",
            "description": "Registered births.",
            "last_updated": None,
            "future_release": None,
            "key_statistics": "1,200 births",
            "remarks": None,
        })


def _blank_group(*, title="Births", table_title="Births by age"):
    return {
        "file_name": title,
        "metadata": {
            "title": title,
            "product": "",
            "category": "",
            "geography": "",
            "frequency": "",
            "time_period": "",
            "data_source": "",
            "description": "",
            "last_updated": "",
            "future_release": "",
            "key_statistics": "",
            "remarks": "",
        },
        "matched_tables": [{
            "table": {
                "title": table_title,
                "source_file": "report.pdf",
                "columns": ["Age", "Count"],
                "rows": [["0-1", "10"]],
            },
        }],
    }


def test_last_updated_stripped_without_explicit_evidence():
    meta = _guard_last_updated_fields(
        {"last_updated": "March 2024", "future_release": "2025"},
        facts={"sheets": []},
        kyds={"department": "Health"},
    )
    assert meta["last_updated"] is None
    assert meta["future_release"] is None


def test_last_updated_kept_when_kyds_has_explicit_key():
    meta = _guard_last_updated_fields(
        {"last_updated": "March 2024", "future_release": None},
        facts={},
        kyds={"department": "Health", "last_updated": "March 2024"},
    )
    assert meta["last_updated"] == "March 2024"
    assert meta["future_release"] is None


def test_geography_drops_unsupported_urban_rural_keeps_title_place():
    group = _blank_group(title="Report — North", table_title="Report — North")
    facts = {
        "sheets": [{
            "tables": [{
                "title_context": "Report — North",
                "column_names": ["Age", "Count"],
                "sample_rows": [{"Age": "0-1", "Count": "10"}],
            }],
        }],
    }
    out = _guard_geography_from_evidence(
        {"geography": "Urban, Rural", "title": "Report — North"},
        group=group,
        facts=facts,
    )
    geo = (out.get("geography") or "").casefold()
    assert "urban" not in geo
    assert "rural" not in geo
    assert "north" in geo


def test_geography_keeps_urban_when_present_in_evidence():
    group = _blank_group(table_title="Urban and Rural births")
    facts = {
        "sheets": [{
            "tables": [{
                "title_context": "Urban and Rural births",
                "column_names": ["Area", "Count"],
                "sample_rows": [{"Area": "Urban", "Count": "10"}],
            }],
        }],
    }
    out = _guard_geography_from_evidence(
        {"geography": "Urban, Rural"},
        group=group,
        facts=facts,
    )
    assert out["geography"] == "Urban, Rural"


def test_fill_strips_hallucinated_last_updated():
    payload = {
        "title": "Births",
        "product": "Vital statistics",
        "category": "Health",
        "geography": "Delhi",
        "frequency": "Annual",
        "time_period": "2023",
        "data_source": "Department of Health",
        "description": "Registered births.",
        "last_updated": "January 2020",
        "future_release": "Next year",
        "key_statistics": "1,200 births",
        "remarks": None,
    }
    groups = [_blank_group()]
    extractor = _FakeExtractor(payload=payload)
    skipped, errors = _fill_empty_group_metadata(groups, {}, {}, extractor)
    assert skipped is False
    assert errors == []
    assert groups[0]["metadata"]["last_updated"] in (None, "")
    assert groups[0]["metadata"]["future_release"] in (None, "")


def test_complete_group_still_skips_llm():
    group = _blank_group()
    group["metadata"].update({
        "product": "From workbook",
        "category": "Health",
        "geography": "Delhi",
        "frequency": "Annual",
        "time_period": "2023",
        "description": "Already mapped",
        "key_statistics": "n = 10",
        "remarks": "Workbook note",
    })
    extractor = _FakeExtractor()
    skipped, errors = _fill_empty_group_metadata([group], {}, {}, extractor)
    assert skipped is False
    assert errors == []
    assert extractor.calls == 0


def test_self_hosted_workers_default_one(monkeypatch):
    monkeypatch.delenv("DHARA_SELF_HOSTED_METADATA_WORKERS", raising=False)
    assert _self_hosted_metadata_workers() == 1
    monkeypatch.setenv("DHARA_SELF_HOSTED_METADATA_WORKERS", "2")
    assert _self_hosted_metadata_workers() == 2
    monkeypatch.setenv("DHARA_SELF_HOSTED_METADATA_WORKERS", "9")
    assert _self_hosted_metadata_workers() == 2


def test_self_hosted_default_serial_same_as_workers_two_with_identical_replies(monkeypatch):
    """Default workers=1 and opt-in workers=2 merge identically for same LLM replies."""
    monkeypatch.delenv("DHARA_SELF_HOSTED_METADATA_WORKERS", raising=False)

    def _run(workers_env: str | None):
        if workers_env is None:
            monkeypatch.delenv("DHARA_SELF_HOSTED_METADATA_WORKERS", raising=False)
        else:
            monkeypatch.setenv("DHARA_SELF_HOSTED_METADATA_WORKERS", workers_env)
        groups = [_blank_group(), _blank_group()]
        groups[1]["file_name"] = "Deaths"
        groups[1]["metadata"]["title"] = "Deaths"
        groups[1]["matched_tables"][0]["table"]["title"] = "Deaths by age"
        extractor = _FakeExtractor(self_hosted=True)
        skipped, errors = _fill_empty_group_metadata(
            groups, {}, {"department": "Department of Health"}, extractor,
        )
        assert skipped is False
        assert errors == []
        return (
            extractor.calls,
            groups[0]["metadata"]["product"],
            groups[1]["metadata"]["product"],
            groups[0]["metadata"]["data_source"],
            groups[1]["metadata"]["data_source"],
        )

    serial = _run(None)
    parallel = _run("2")
    assert serial[0] == 2
    assert parallel[0] == 2
    assert serial[1:] == parallel[1:]


def test_waiting_when_pdf_busy(monkeypatch):
    groups = [_blank_group()]
    extractor = _FakeExtractor(self_hosted=True)

    with patch(
        "app.services.metadata.metadata_fill._pdf_or_nco_busy",
        return_value=True,
    ):
        skipped, errors = _fill_empty_group_metadata(groups, {}, {}, extractor)

    assert skipped is False
    assert extractor.calls == 0
    assert len(errors) == 1
    assert errors[0]["waiting"] is True
    assert "waiting for the current file" in errors[0]["error"]


def test_compact_max_tokens_env(monkeypatch):
    monkeypatch.delenv("DHARA_METADATA_COMPACT_MAX_TOKENS", raising=False)
    assert compact_metadata_max_tokens() == 400
    monkeypatch.setenv("DHARA_METADATA_COMPACT_MAX_TOKENS", "1400")
    assert compact_metadata_max_tokens() == 1400
    # Floor at 300 so misconfiguration cannot starve prose output.
    monkeypatch.setenv("DHARA_METADATA_COMPACT_MAX_TOKENS", "200")
    assert compact_metadata_max_tokens() == 300


def test_generate_compact_respects_max_tokens_env(monkeypatch):
    monkeypatch.setenv("DHARA_METADATA_COMPACT_MAX_TOKENS", "1200")
    calls = []

    def complete_fn(prompt, max_tokens, **kwargs):
        calls.append((max_tokens, kwargs))
        return json.dumps({
            "description": None,
            "key_statistics": None,
            "remarks": None,
        })

    generate_metadata_with_llm(
        {"sheets": []},
        kyds={},
        complete_fn=complete_fn,
        compact=True,
    )
    assert calls[0][0] == 1200
    assert "response_format" not in calls[0][1]


def test_generate_compact_omits_response_format(monkeypatch):
    monkeypatch.delenv("DHARA_METADATA_COMPACT_MAX_TOKENS", raising=False)
    seen = {}

    def complete_fn(prompt, max_tokens, **kwargs):
        seen["kwargs"] = kwargs
        seen["max_tokens"] = max_tokens
        return '{"description":"ok","key_statistics":"1","remarks":"note"}'

    generate_metadata_with_llm(
        {"sheets": []},
        kyds={"department": "Health", "datasetName": "Births"},
        complete_fn=complete_fn,
        compact=True,
    )
    assert "response_format" not in seen["kwargs"]
    assert seen["max_tokens"] == 400


def test_shrink_facts_for_compact_caps_and_slims_bilingual():
    facts = {
        "filename": "report.xlsx",
        "sheets": [{
            "sheet_name": "S1",
            "tables": [{
                "title_context": "Births",
                "table_name": "Births",
                "column_names": [f"c{i}" for i in range(40)],
                "sample_rows": [
                    {f"c{i}": f"हिन्दी - Latin{i}" for i in range(40)},
                    {f"c{i}": f"row2-{i}" for i in range(40)},
                    {f"c{i}": f"row3-{i}" for i in range(40)},
                ],
                "periods": ["2020", "2021", "2022", "2023", "2024"],
            }],
        }],
    }
    slim = shrink_facts_for_compact_llm(facts)
    tbl = slim["sheets"][0]["tables"][0]
    assert len(tbl["column_names"]) == 15
    assert len(tbl["sample_rows"]) == 2
    assert "periods" not in tbl
    cell = tbl["sample_rows"][0]["c0"]
    assert "हिन्दी" not in str(cell)
    assert "Latin" in str(cell)

    kyds = prepare_kyds_for_compact_llm({
        "datasetName": "Vital",
        "department": "Health",
        "description": "long unused",
        "notes": "x" * 200,
        "modality": "file",
    })
    assert set(kyds.keys()) == {"dataset_name", "department", "notes"}
    assert kyds["dataset_name"] == "Vital"
    assert len(kyds["notes"]) <= 120


def test_compact_parse_failure_still_fills_via_fallbacks(monkeypatch):
    """Broken prose JSON must not leave the group empty on compact path."""
    monkeypatch.setenv("DHARA_METADATA_COMPACT", "1")

    class _BadJsonExtractor(_FakeExtractor):
        def _complete(self, prompt, max_tokens, **kwargs):
            self.calls += 1
            return "not-json-at-all"

    groups = [_blank_group()]
    extractor = _BadJsonExtractor(self_hosted=True)
    skipped, errors = _fill_empty_group_metadata(
        groups, {}, {"department": "Department of Health", "datasetName": "Vital stats"}, extractor,
    )
    assert skipped is False
    assert errors == []
    assert extractor.calls == 1
    meta = groups[0]["metadata"]
    assert meta.get("product")
    assert meta.get("data_source") == "Department of Health"
    assert meta.get("description")
    assert meta.get("key_statistics") or meta.get("remarks")
    assert not meta.get("time_period")
    monkeypatch.delenv("DHARA_METADATA_COMPACT", raising=False)


def test_compact_prefill_does_not_set_time_period_from_periods_dict():
    meta = _prefill_structural_metadata(
        {"title": "Transport", "time_period": "", "geography": ""},
        group=_blank_group(title="Transport"),
        facts={
            "sheets": [{
                "tables": [{
                    "title_context": "Report — North",
                    "periods": {
                        "years": ["2020", "2021"],
                        "year_ranges": ["2019-20"],
                    },
                    "geography": ["URBAN", "RURAL"],
                    "column_names": ["Age"],
                    "sample_rows": [],
                }],
            }],
        },
        kyds={"datasetName": "Transport", "department": "Transport"},
    )
    assert not meta.get("time_period")
    # Urban/Rural from facts geography is allowed; period dumps are not.
    geo = (meta.get("geography") or "").casefold()
    assert "urban" in geo or "rural" in geo or "north" in geo


def test_compact_prefill_rejects_activity_caption_geography():
    group = _blank_group(
        title="Activities Of Delhi Inte",
        table_title="10.2 (C) Activities Of Delhi Metro Rai",
    )
    facts = {
        "sheets": [{
            "tables": [{
                "title_context": "10.2 (C) Activities Of Delhi Metro Rai",
                "column_names": ["Year", "Trips"],
                "sample_rows": [{"Year": "2023", "Trips": "10"}],
                "geography": [],
            }],
        }],
    }
    geo = _compact_prefill_geography(group=group, facts=facts, meta=group["metadata"])
    assert not geo
    pref = _prefill_structural_metadata(
        dict(group["metadata"]),
        group=group,
        facts=facts,
        kyds={},
    )
    assert not pref.get("geography")
    assert not pref.get("time_period")


def test_clear_caption_like_geography_drops_truncated_titles():
    out = _clear_caption_like_geography(
        {"geography": "Activities Of Delhi Inte"}
    )
    assert not out.get("geography")
    out2 = _clear_caption_like_geography(
        {"geography": "10.2 (C) Activities Of Delhi Metro Rai"}
    )
    assert not out2.get("geography")
    kept = _clear_caption_like_geography({"geography": "North, Delhi"})
    assert "north" in (kept.get("geography") or "").casefold()


def test_sanitize_compact_prose_rejects_json_junk():
    assert _looks_like_json_junk("[]")
    assert _looks_like_json_junk("{'years': ['2020'], 'year_ranges': []}")
    assert _looks_like_json_junk(["a", "b"])
    assert _looks_like_json_junk({"years": ["2020"]})
    assert not _looks_like_json_junk("Highest ridership: 1.2m trips.")
    cleaned = _sanitize_compact_prose_values({
        "description": "[]",
        "key_statistics": "{'years': []}",
        "remarks": "Coverage follows source tables.",
        "geography": "Delhi",
        "time_period": "2023",
    })
    assert set(cleaned.keys()) == {"description", "key_statistics", "remarks"}
    assert cleaned["description"] is None
    assert cleaned["key_statistics"] is None
    assert cleaned["remarks"] == "Coverage follows source tables."


def test_compact_llm_junk_sanitized_and_time_period_stays_blank(monkeypatch):
    """Extra keys / [] / period dict from the model must not pollute catalogue fields."""
    monkeypatch.setenv("DHARA_METADATA_COMPACT", "1")

    class _JunkExtractor(_FakeExtractor):
        def _complete(self, prompt, max_tokens, **kwargs):
            self.calls += 1
            return json.dumps({
                "description": "[]",
                "key_statistics": {"years": ["2020"], "year_ranges": []},
                "remarks": "[]",
                "geography": "Activities Of Delhi Inte",
                "time_period": "{'years': ['2020'], 'year_ranges': []}",
            })

    groups = [_blank_group(
        title="Transport",
        table_title="10.2 (C) Activities Of Delhi Metro Rai",
    )]
    extractor = _JunkExtractor(self_hosted=True)
    skipped, errors = _fill_empty_group_metadata(
        groups,
        {},
        {"department": "Transport", "datasetName": "Metro"},
        extractor,
    )
    assert skipped is False
    assert errors == []
    meta = groups[0]["metadata"]
    assert not meta.get("time_period")
    geo = (meta.get("geography") or "").casefold()
    assert "activities" not in geo
    assert "10.2" not in geo
    # Fallbacks still complete prose when the model returns junk.
    assert meta.get("description")
    assert "[]" not in str(meta.get("description"))
    assert meta.get("remarks")
    assert "[]" not in str(meta.get("remarks"))
    monkeypatch.delenv("DHARA_METADATA_COMPACT", raising=False)


def test_ollama_keep_alive_default_off(monkeypatch):
    monkeypatch.delenv("DHARA_OLLAMA_KEEP_ALIVE", raising=False)
    assert ollama_keep_alive() is None
    monkeypatch.setenv("DHARA_OLLAMA_KEEP_ALIVE", "30m")
    assert ollama_keep_alive() == "30m"


def test_complete_passes_keep_alive_extra_body(monkeypatch):
    monkeypatch.setenv("DHARA_OLLAMA_KEEP_ALIVE", "30m")
    clear_format_level_cache()
    ex = TableExtractor(
        api_key="ollama",
        provider="self-hosted",
        base_url="http://127.0.0.1:11434/v1",
        model="gemma3:1b",
    )
    seen = []

    def fake_create(**kwargs):
        seen.append(kwargs.get("extra_body"))
        return MagicMock(
            choices=[MagicMock(message=MagicMock(content="{}"), finish_reason="stop")],
            usage=MagicMock(prompt_tokens=10, completion_tokens=5),
        )

    client = MagicMock()
    client.chat.completions.create.side_effect = fake_create
    with patch.object(ex, "_openai_client_for_timeout", return_value=client):
        ex._complete(
            "hi",
            50,
            response_format=METADATA_RESPONSE_FORMAT,
            deadline_monotonic=__import__("time").monotonic() + 60,
        )
    assert seen and seen[0] == {"keep_alive": "30m"}
    assert ex._last_complete_stats.get("format_level") in (
        "json_schema", "json_object", "none",
    )
    clear_format_level_cache()
    monkeypatch.delenv("DHARA_OLLAMA_KEEP_ALIVE", raising=False)


def test_cancel_check_preserves_completed_groups():
    """Cancel mid-run skips remaining groups; earlier fills stay merged."""
    calls = {"n": 0}

    class _CountingExtractor(_FakeExtractor):
        def _complete(self, prompt, max_tokens, **kwargs):
            calls["n"] += 1
            self.calls += 1
            return json.dumps({
                "title": "Births",
                "product": f"Product {calls['n']}",
                "category": "Health",
                "geography": "Delhi",
                "frequency": "Annual",
                "time_period": "2023",
                "data_source": "Department of Health",
                "description": "Registered births.",
                "last_updated": None,
                "future_release": None,
                "key_statistics": "1,200 births",
                "remarks": None,
            })

    groups = [_blank_group(), _blank_group(), _blank_group()]
    groups[1]["file_name"] = "Deaths"
    groups[1]["metadata"]["title"] = "Deaths"
    groups[2]["file_name"] = "Marriages"
    groups[2]["metadata"]["title"] = "Marriages"
    extractor = _CountingExtractor()

    def cancel_after_first():
        return calls["n"] >= 1

    skipped, errors = _fill_empty_group_metadata(
        groups,
        {},
        {"department": "Department of Health"},
        extractor,
        cancel_check=cancel_after_first,
    )
    assert skipped is False
    assert groups[0]["metadata"]["product"] == "Product 1"
    assert extractor.calls == 1
    assert any(e.get("cancelled") for e in errors)


def test_recently_warmed_gate(monkeypatch):
    monkeypatch.setattr(mf, "_LAST_WARM_MONOTONIC", 0.0)
    assert recently_warmed() is False
    mark_metadata_warmed()
    assert recently_warmed() is True
    monkeypatch.setattr(mf, "_LAST_WARM_MONOTONIC", 0.0)
    assert recently_warmed() is False


def test_stage4_warmup_skipped_when_recent(monkeypatch):
    monkeypatch.setenv("DHARA_METADATA_WARMUP", "1")
    mark_metadata_warmed()
    groups = [_blank_group()]
    extractor = _FakeExtractor(self_hosted=True)
    with patch("app.services.metadata.metadata_fill._pdf_or_nco_busy", return_value=False):
        skipped, errors = _fill_empty_group_metadata(groups, {}, {}, extractor)
    assert skipped is False
    assert errors == []
    # Only the real metadata complete — no warm-up ping.
    assert extractor.calls == 1
    monkeypatch.delenv("DHARA_METADATA_WARMUP", raising=False)
    monkeypatch.setattr(mf, "_LAST_WARM_MONOTONIC", 0.0)
