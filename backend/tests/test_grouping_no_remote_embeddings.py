"""Grouping must never call remote OpenAI embeddings; untitled stay singletons."""

from app.services.grouping.embeddings import embed_texts, suggest_untitled_merges
from app.services.grouping.matching import _base_title
from app.services.grouping.pdf_grouping import propose_groups_from_table_dicts


def test_embed_texts_never_needs_api_key_and_returns_pseudo():
    vecs = embed_texts(["Birth rate urban", "Birth rate rural"], api_key="sk-fake")
    assert len(vecs) == 2
    assert len(vecs[0]) == len(vecs[1]) > 0


def test_untitled_stay_singletons_no_embed_merge():
    tables = [
        {"id": "a", "title": "", "domain": "health", "entity": "state", "table_type": "indicator"},
        {"id": "b", "title": "", "domain": "health", "entity": "state", "table_type": "indicator"},
        {"id": "c", "title": "Births URBAN", "domain": "health", "entity": "state", "table_type": "indicator"},
        {"id": "d", "title": "Births RURAL", "domain": "health", "entity": "state", "table_type": "indicator"},
    ]
    result = propose_groups_from_table_dicts(tables, api_key="ollama")
    assert "embed" not in (result.get("method") or "")
    untitled = [
        g for g in result["groups"]
        if (g.get("name") or "").startswith("Untitled (")
    ]
    assert len(untitled) == 2
    assert all(len(g["tables"]) == 1 for g in untitled)

    suggestions = result.get("suggested_merges") or []
    assert len(suggestions) == 1
    assert set(suggestions[0]["table_ids"]) == {"a", "b"}


def test_suggest_untitled_requires_all_cues():
    tables = [
        {"id": "a", "title": "", "domain": "health", "entity": "", "table_type": "indicator"},
        {"id": "b", "title": "", "domain": "health", "entity": "", "table_type": "indicator"},
    ]
    assert suggest_untitled_merges(tables) == []


def test_marriage_report_titles_share_one_base_title():
    expected = "ACT WISE MARRIAGE REGISTRATION REPORT"
    assert _base_title("Act Wise Marriage Registration Report") == expected
    assert _base_title("Act Wise Marriage Registration Report — Central") == expected
    assert _base_title("Act Wise Marriage Registration Report — Central North") == expected
    assert _base_title("Act Wise Marriage Registration Report - West") == expected
    assert _base_title("Act Wise Marriage Registration Report — All Districts") == expected


def test_marriage_report_district_variants_group_together_without_llm():
    tables = [
        {"id": "a", "title": "Act Wise Marriage Registration Report", "columns": []},
        {"id": "b", "title": "Act Wise Marriage Registration Report — Central", "columns": []},
        {"id": "c", "title": "Act Wise Marriage Registration Report — West", "columns": []},
        {"id": "d", "title": "Act Wise Marriage Registration Report — Central North", "columns": []},
    ]
    result = propose_groups_from_table_dicts(tables, api_key=None)
    assert result["method"] == "title_base"
    assert len(result["groups"]) == 1
    group = result["groups"][0]
    assert group["name"] == "Act Wise Marriage Registration Report"
    assert {t["id"] for t in group["tables"]} == {"a", "b", "c", "d"}


def test_non_marriage_dash_titles_stay_distinct_and_parenthetical_strip_still_works():
    assert _base_title("Births by Sex — Rural") == "BIRTHS BY SEX — RURAL"
    assert _base_title("Births by Sex (RURAL)") == "BIRTHS BY SEX"
    tables = [
        {"id": "a", "title": "No. of Working Factories", "columns": []},
        {"id": "b", "title": "Table 6.1 — No. of Working Factories", "columns": []},
    ]
    result = propose_groups_from_table_dicts(tables, api_key=None)
    assert len(result["groups"]) == 2
