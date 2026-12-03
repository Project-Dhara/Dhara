"""Title-place mining + Delhi short-form expansion for Suggest LGD."""
from __future__ import annotations

from app.services.classification.title_places import (
    expand_delhi_area_query,
    extract_title_place_names,
    is_delhi_area_short_form,
)


def test_extract_places_from_marriage_report_titles():
    titles = [
        "Act Wise Marriage Registration Report — West",
        "Act Wise Marriage Registration Report — Central",
        "Act Wise Marriage Registration Report — East",
        "Act Wise Marriage Registration Report — New Delhi",
        "Act Wise Marriage Registration Report — North East",
        "Act Wise Marriage Registration Report",  # All Districts omitted from title
        "Act Wise Marriage Registration Report — All Districts",
        "Some other table",
    ]
    places = extract_title_place_names(titles)
    assert places == ["West", "Central", "East", "New Delhi", "North East"]
    assert "All Districts" not in places


def test_short_title_only_district():
    assert extract_title_place_names(["West", "East"]) == ["West", "East"]


def test_delhi_short_form_detect():
    assert is_delhi_area_short_form("West")
    assert is_delhi_area_short_form("North East")
    assert is_delhi_area_short_form("New Delhi")
    assert not is_delhi_area_short_form("All Districts")
    assert not is_delhi_area_short_form("Marriage Act")


def test_expand_delhi_suffix():
    assert expand_delhi_area_query("West") == "West Delhi"
    assert expand_delhi_area_query("East") == "East Delhi"
    assert expand_delhi_area_query("North East") == "North East Delhi"
    assert expand_delhi_area_query("New Delhi") == "New Delhi"
    assert expand_delhi_area_query("Old Delhi") == "Old Delhi"
    assert expand_delhi_area_query("Marriage Act") == "Marriage Act"


def test_transport_table_caption_not_treated_as_place():
    """Table10.4-style captions must not trigger the title-place LGD banner."""
    assert extract_title_place_names(["Roads in Delhi (As on March)"]) == []
    assert extract_title_place_names(["Roads in Delhi"]) == []
    assert extract_title_place_names(["10.4 Roads in Delhi (As on March)"]) == []
    assert extract_title_place_names(["Activities of Local Bodies in Delhi"]) == []
    # Marriage district tails still count.
    assert extract_title_place_names(
        ["Act Wise Marriage Registration Report — North"]
    ) == ["North"]
    assert extract_title_place_names(
        ["Act Wise Marriage Registration Report — West"]
    ) == ["West"]


def test_factory_measure_titles_not_treated_as_places():
    """Labour/factory table titles must not trigger the title-place LGD banner."""
    titles = [
        "No. of Estimated Workers Employed",
        "No. of Working Factories",
        "Table 6.1 — No. of Estimated Workers Employed",
        "6.chap6c — No. of Working Factories",
        "Act Wise Marriage Registration Report — West",
        "Act Wise Marriage Registration Report — Shahdara",
    ]
    places = extract_title_place_names(titles)
    assert places == ["West", "Shahdara"]
    assert "No. of Estimated Workers Employed" not in places
    assert "No. of Working Factories" not in places
