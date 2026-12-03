"""Unit tests for catalogue group shaping and table code/definition append."""
from __future__ import annotations

from io import BytesIO

import openpyxl

from app.db.repositories.catalogue import _shape_group_row
from app.services.catalogue.group_export import (
    _dataset_export_table,
    _leaf_names_from_schema_columns,
    _merge_classifications,
    _union_filled_dataset_classifications,
    append_code_definition_columns,
    inject_title_place_column,
    resolve_export_title_place,
)
from app.services.catalogue.summary import (
    catalogue_display_summary,
    is_usable_catalogue_description,
    synthesize_catalogue_summary,
)
from app.services.ingestion.wizard.table_export import (
    build_columns_schema,
    table_to_excel_bytes,
)


def test_shape_group_row_includes_tables():
    shaped = _shape_group_row(
        {
            "metadata_id": "META-1",
            "title": "Vital statistics release",
            "description": "Group narrative covering births in Delhi.",
            "product": "SDA",
            "category": "Vital",
            "geography": "Delhi",
            "frequency": "Annual",
            "time_period": "2020",
            "data_source": "DES",
            "classifications": {
                "Occupation": [{"value": "Teacher", "code": "23", "definition": "Teaching"}],
            },
            "sector": "Health",
            "theme": "Births",
            "catalogue_product": "SDA",
            "nmds_concepts": [{"concept": "Geography", "details": "NCT"}],
            "last_updated_date": None,
        },
        tables=[
            {"id": "DS_1", "dataset_id": "DS_1", "title": "Live births", "table_id": "DS_1", "row_count": 12},
            {"id": "DS_2", "dataset_id": "DS_2", "title": "Still births", "table_id": "DS_2", "row_count": 3},
        ],
    )
    assert shaped["kind"] == "group"
    assert shaped["id"] == "META-1"
    assert shaped["metadata_id"] == "META-1"
    assert shaped["table_count"] == 2
    assert shaped["row_count"] == 15
    assert shaped["rows"] == "15"
    assert len(shaped["tables"]) == 2
    assert "ds_1" in shaped["keywords"]
    assert "Occupation" in shaped["classifications"]
    assert shaped["nmds_concepts"][0]["concept"] == "Geography"
    assert shaped["summary"] == "Group narrative covering births in Delhi."


def test_catalogue_summary_rejects_gibberish_and_synthesizes():
    assert not is_usable_catalogue_description(
        "Age: 0-1; Count: 10; Age: 1-2; Count: 12; Age: 2-3; Count: 8; "
        "Age: 3-4; Count: 9; Age: 4-5; Count: 11"
    )
    assert not is_usable_catalogue_description('{"title": "x", "rows": [1,2,3]}')
    blurb = synthesize_catalogue_summary(
        title="Vital statistics",
        category="Health",
        geography="Delhi",
        frequency="Annual",
        time_period="2023",
        table_titles=["Live births", "Still births"],
    )
    assert "Vital statistics" in blurb
    assert "Delhi" in blurb
    assert "Live births" in blurb
    assert len(blurb) < 400

    display = catalogue_display_summary(
        {
            "title": "Vital statistics",
            "description": "ColA: 1 | ColB: 2 | ColC: 3 | ColD: 4",
            "category": "Health",
            "geography": "Delhi",
            "frequency": "Annual",
            "time_period": "2023",
        },
        tables=[{"title": "Live births"}, {"title": "Still births"}],
    )
    assert "Delhi" in display
    assert "|" not in display


def test_append_code_definition_after_classified_column():
    columns = ["State", "Occupation", "Count"]
    rows = [
        {"State": "Delhi", "Occupation": "Teacher", "Count": 10},
        {"State": "Delhi", "Occupation": "Nurse", "Count": 4},
        {"State": "Delhi", "Occupation": "Unknown", "Count": 1},
    ]
    classifications = {
        "Occupation": [
            {"value": "Teacher", "code": "23", "definition": "Teaching professionals"},
            {"value": "nurse", "code": "22", "definition": "Nursing professionals"},
        ],
        "Sex": [  # not present in this table — ignored
            {"value": "Male", "code": "M", "definition": "Male"},
        ],
    }
    new_cols, new_rows = append_code_definition_columns(columns, rows, classifications)
    assert new_cols == [
        "State",
        "Occupation",
        "Count",
        "NCO 2015 codes",
        "NCO definition",
    ]
    assert new_rows[0]["NCO 2015 codes"] == "23"
    assert new_rows[0]["NCO definition"] == "Teaching professionals"
    assert new_rows[1]["NCO 2015 codes"] == "22"  # case-insensitive match
    assert new_rows[2]["NCO 2015 codes"] == ""
    assert new_rows[2]["NCO definition"] == ""
    # Original columns untouched
    assert new_rows[0]["Occupation"] == "Teacher"
    assert new_rows[0]["Count"] == 10


def test_append_lgd_column_at_end():
    columns = ["District", "Count"]
    rows = [{"District": "South", "Count": 3}]
    classifications = {
        "District": [{"value": "South", "code": "07", "definition": "South Delhi"}],
    }
    new_cols, new_rows = append_code_definition_columns(columns, rows, classifications)
    assert new_cols == ["District", "Count", "LGD codes", "LGD definition"]
    assert new_rows[0]["LGD codes"] == "07"
    assert new_rows[0]["LGD definition"] == "South Delhi"


def test_title_place_inject_then_append_lgd():
    """Title-only West (no District leaf) still gets District + LGD in download."""
    columns = ["Marriage Act", "Count"]
    rows = [
        {"Marriage Act": "Hindu", "Count": 10},
        {"Marriage Act": "Special", "Count": 2},
    ]
    classifications = {
        "District": [
            {"value": "West", "code": "9", "definition": "West"},
            {"value": "East", "code": "78", "definition": "East"},
        ],
    }
    title = "Act Wise Marriage Registration Report — West"
    leaf, body, _cls = inject_title_place_column(columns, rows, classifications, title)
    assert leaf == ["Marriage Act", "Count", "District"]
    assert body[0]["District"] == "West"
    assert body[1]["District"] == "West"
    new_cols, new_rows = append_code_definition_columns(leaf, body, classifications)
    assert new_cols == ["Marriage Act", "Count", "District", "LGD codes", "LGD definition"]
    assert new_rows[0]["LGD codes"] == "9"
    assert new_rows[0]["LGD definition"] == "West"
    assert new_rows[1]["LGD codes"] == "9"


def test_union_sibling_district_fills_other_table_export():
    """District filled only on dataset A still enriches table B in the same folder."""
    datasets = [
        {
            "dataset_id": "A",
            "classifications": {
                "District": [{"value": "East", "code": "78", "definition": "East"}],
            },
        },
        {
            "dataset_id": "B",
            "classifications": {
                "Marriage Act": [
                    {"value": "Hindu", "code": "HMA", "definition": "Hindu Marriage Act"},
                ],
            },
        },
    ]
    group_cls = {}
    group_export_cls = _merge_classifications(
        _union_filled_dataset_classifications(datasets),
        group_cls,
    )
    # Table B merge: sees District from sibling union.
    b_cls = _merge_classifications(datasets[1]["classifications"], group_export_cls)
    group = {"title": "East", "geography": "East Delhi"}
    leaf, body, cls = inject_title_place_column(
        ["Marriage Act", "Count"],
        [{"Marriage Act": "Hindu", "Count": 1}],
        b_cls,
        "Act Wise Marriage Registration Report",
        group=group,
    )
    assert "District" in leaf
    assert body[0]["District"] == "East"
    new_cols, new_rows = append_code_definition_columns(leaf, body, cls)
    assert "LGD codes" in new_cols
    assert "Code (Marriage Act)" in new_cols
    assert new_rows[0]["LGD codes"] == "78"
    assert new_rows[0]["Code (Marriage Act)"] == "HMA"


def test_east_folder_title_geography_injects_lgd():
    columns = ["Marriage Act"]
    rows = [{"Marriage Act": "Hindu"}]
    classifications = {
        "District": [{"value": "East", "code": "78", "definition": "East"}],
    }
    group = {"title": "East", "geography": "East Delhi"}
    place = resolve_export_title_place(
        "Act Wise Marriage Registration Report", group, classifications,
    )
    assert place == "East"
    leaf, body, cls = inject_title_place_column(
        columns, rows, classifications, "Act Wise Marriage Registration Report", group=group,
    )
    assert leaf[-1] == "District"
    _, new_rows = append_code_definition_columns(leaf, body, cls)
    assert new_rows[0]["LGD codes"] == "78"


def test_merge_classifications_keeps_filled_group_over_empty_dataset_seeds():
    group = {
        "District": [{"value": "West", "code": "9", "definition": "West"}],
        "Marriage_Act": [
            {"value": "Hindu", "code": "HMA", "definition": "Hindu Marriage Act"},
        ],
    }
    dataset = {
        "District": [{"value": "West", "code": "", "definition": ""}],
        "Marriage Act": [{"value": "Hindu", "code": "", "definition": ""}],
    }
    merged = _merge_classifications(dataset, group)
    by_norm = {
        name.lower().replace("_", "").replace(" ", ""): ents
        for name, ents in merged.items()
    }
    assert by_norm["district"][0]["code"] == "9"
    assert by_norm["marriageact"][0]["code"] == "HMA"
    assert len(merged) == 2


def test_merge_classifications_dataset_filled_wins_over_group():
    group = {
        "Sex": [{"value": "Male", "code": "G", "definition": "Group"}],
    }
    dataset = {
        "Sex": [{"value": "Male", "code": "D", "definition": "Dataset"}],
    }
    merged = _merge_classifications(dataset, group)
    assert merged["Sex"][0]["code"] == "D"


def test_export_both_ai_code_and_lgd_despite_empty_dataset_seeds():
    """Empty per-dataset seeds must not wipe group AI + LGD → both pairs export."""
    columns = ["Marriage Act", "Count"]
    rows = [{"Marriage Act": "Hindu", "Count": 10}]
    group_cls = {
        "District": [{"value": "West", "code": "9", "definition": "West"}],
        "Marriage_Act": [
            {"value": "Hindu", "code": "HMA", "definition": "Hindu Marriage Act"},
        ],
    }
    dataset_cls = {
        "District": [{"value": "West", "code": "", "definition": ""}],
        "Marriage Act": [{"value": "Hindu", "code": "", "definition": ""}],
    }
    classifications = _merge_classifications(dataset_cls, group_cls)
    leaf, body, cls = inject_title_place_column(
        columns,
        rows,
        classifications,
        "Act Wise Marriage Registration Report — West",
    )
    assert "District" in leaf
    new_cols, new_rows = append_code_definition_columns(leaf, body, cls)
    assert "Code (Marriage Act)" in new_cols
    assert "Definition (Marriage Act)" in new_cols
    assert "LGD codes" in new_cols
    assert "LGD definition" in new_cols
    assert new_rows[0]["Code (Marriage Act)"] == "HMA"
    assert new_rows[0]["Definition (Marriage Act)"] == "Hindu Marriage Act"
    assert new_rows[0]["LGD codes"] == "9"
    assert new_rows[0]["LGD definition"] == "West"


def test_title_place_inject_skips_when_district_already_present():
    columns = ["District", "Count"]
    rows = [{"District": "South", "Count": 1}]
    classifications = {
        "District": [{"value": "West", "code": "9", "definition": "West"}],
    }
    leaf, body, _cls = inject_title_place_column(
        columns, rows, classifications, "Act Wise Marriage Registration Report — West",
    )
    assert leaf == columns
    assert body[0]["District"] == "South"


def test_title_place_skips_when_classification_codes_empty():
    """Empty District codes → no inject (steward must Suggest LGD / Save)."""
    columns = ["Marriage Act"]
    rows = [{"Marriage Act": "Hindu"}]
    classifications = {
        "District": [{"value": "West", "code": "", "definition": ""}],
    }
    leaf, body, _cls = inject_title_place_column(
        columns, rows, classifications, "Act Wise Marriage Registration Report — West",
    )
    assert leaf == columns
    assert "District" not in body[0]


def test_title_place_from_group_title_when_table_title_generic():
    """Per-district folder: generic table title + group title West → District LGD."""
    columns = ["Marriage Act", "Count"]
    rows = [{"Marriage Act": "Hindu", "Count": 10}]
    classifications = {
        "District": [
            {"value": "West", "code": "9", "definition": "West"},
            {"value": "East", "code": "78", "definition": "East"},
        ],
    }
    group = {"title": "West — Marriage Registration Oct 2026", "geography": ""}
    leaf, body, _cls = inject_title_place_column(
        columns,
        rows,
        classifications,
        "Act Wise Marriage Registration Report",
        group=group,
    )
    assert leaf == ["Marriage Act", "Count", "District"]
    assert body[0]["District"] == "West"
    new_cols, new_rows = append_code_definition_columns(leaf, body, classifications)
    assert new_rows[0]["LGD codes"] == "9"
    assert "LGD codes" in new_cols


def test_title_place_from_group_geography():
    columns = ["Marriage Act"]
    rows = [{"Marriage Act": "Hindu"}]
    classifications = {
        "District": [
            {"value": "North", "code": "80", "definition": "North"},
            {"value": "South", "code": "07", "definition": "South"},
        ],
    }
    group = {"title": "Marriage Registration", "geography": "North"}
    place = resolve_export_title_place(
        "Act Wise Marriage Registration Report", group, classifications,
    )
    assert place == "North"
    leaf, body, _cls = inject_title_place_column(
        columns, rows, classifications, "Act Wise Marriage Registration Report", group=group,
    )
    assert body[0]["District"] == "North"


def test_title_place_single_district_classification_fallback():
    """One filled District on the group → all tables get that place."""
    columns = ["Marriage Act"]
    rows = [{"Marriage Act": "Hindu"}]
    classifications = {
        "District": [{"value": "East", "code": "78", "definition": "East"}],
    }
    group = {"title": "Marriage Registration Oct 2026", "geography": "Delhi"}
    place = resolve_export_title_place(
        "Act Wise Marriage Registration Report", group, classifications,
    )
    assert place == "East"
    leaf, body, _cls = inject_title_place_column(
        columns,
        rows,
        classifications,
        "Act Wise Marriage Registration Report",
        group=group,
    )
    assert leaf[-1] == "District"
    assert body[0]["District"] == "East"
    _, new_rows = append_code_definition_columns(leaf, body, classifications)
    assert new_rows[0]["LGD codes"] == "78"


def test_title_place_no_guess_when_multiple_districts_and_generic_titles():
    columns = ["Marriage Act"]
    rows = [{"Marriage Act": "Hindu"}]
    classifications = {
        "District": [
            {"value": "West", "code": "9", "definition": "West"},
            {"value": "East", "code": "78", "definition": "East"},
        ],
    }
    group = {"title": "Marriage Registration", "geography": "Delhi"}
    assert resolve_export_title_place(
        "Act Wise Marriage Registration Report", group, classifications,
    ) is None
    leaf, body, _cls = inject_title_place_column(
        columns,
        rows,
        classifications,
        "Act Wise Marriage Registration Report",
        group=group,
    )
    assert leaf == columns
    assert "District" not in body[0]


def test_title_place_per_district_folder_without_saved_classifications():
    """Empty classifications → no District/LGD invent at download."""
    columns = ["Marriage Act", "Count"]
    rows = [{"Marriage Act": "Hindu", "Count": 3}]
    group = {"title": "Central", "geography": ""}
    leaf, body, cls = inject_title_place_column(
        columns, rows, {}, "Central", group=group,
    )
    assert leaf == columns
    assert "District" not in body[0]
    assert cls == {}


def test_append_generic_code_at_end():
    columns = ["Sex", "Count"]
    rows = [{"Sex": "Male", "Count": 1}]
    classifications = {
        "Sex": [{"value": "Male", "code": "1", "definition": "Male"}],
    }
    new_cols, new_rows = append_code_definition_columns(columns, rows, classifications)
    assert new_cols == ["Sex", "Count", "Code (Sex)", "Definition (Sex)"]
    assert new_rows[0]["Code (Sex)"] == "1"
    assert new_rows[0]["Definition (Sex)"] == "Male"


def test_append_is_idempotent_when_already_present():
    columns = ["Sex", "Code (Sex)", "Definition (Sex)"]
    rows = [{"Sex": "Male", "Code (Sex)": "M", "Definition (Sex)": "Male"}]
    classifications = {
        "Sex": [{"value": "Male", "code": "1", "definition": "M"}],
    }
    new_cols, new_rows = append_code_definition_columns(columns, rows, classifications)
    assert new_cols == columns
    assert new_rows[0]["Code (Sex)"] == "M"


def test_append_is_idempotent_legacy_col_prefixed_headers():
    columns = ["Sex", "Sex Code", "Sex Definition"]
    rows = [{"Sex": "Male", "Sex Code": "M", "Sex Definition": "Male"}]
    classifications = {
        "Sex": [{"value": "Male", "code": "1", "definition": "M"}],
    }
    new_cols, new_rows = append_code_definition_columns(columns, rows, classifications)
    assert new_cols == columns
    assert new_rows[0]["Sex Code"] == "M"


def test_append_is_idempotent_when_end_nco_present():
    columns = ["Occupation", "Count", "NCO 2015 codes", "NCO definition"]
    rows = [
        {
            "Occupation": "Teacher",
            "Count": 1,
            "NCO 2015 codes": "23",
            "NCO definition": "Teaching",
        }
    ]
    classifications = {
        "Occupation": [{"value": "Teacher", "code": "99", "definition": "Other"}],
    }
    new_cols, new_rows = append_code_definition_columns(columns, rows, classifications)
    assert new_cols == columns
    assert new_rows[0]["NCO 2015 codes"] == "23"


def test_append_second_classified_column_disambiguates():
    """One standard + one generic → branded NCO + bare Code/Definition."""
    columns = ["Occupation", "Sex"]
    rows = [
        {"Occupation": "Teacher", "Sex": "Male"},
    ]
    classifications = {
        "Occupation": [{"value": "Teacher", "code": "23", "definition": "Teaching"}],
        "Sex": [{"value": "Male", "code": "1", "definition": "Male"}],
    }
    new_cols, new_rows = append_code_definition_columns(columns, rows, classifications)
    assert new_cols == [
        "Occupation",
        "Sex",
        "NCO 2015 codes",
        "NCO definition",
        "Code (Sex)",
        "Definition (Sex)",
    ]
    assert new_rows[0]["NCO 2015 codes"] == "23"
    assert new_rows[0]["NCO definition"] == "Teaching"
    assert new_rows[0]["Code (Sex)"] == "1"
    assert new_rows[0]["Definition (Sex)"] == "Male"


def test_append_two_generic_columns_use_brackets():
    """Two manual/AI columns → Code (col) / Definition (col); both values filled."""
    columns = ["Marriage Act", "Sex"]
    rows = [{"Marriage Act": "Hindu", "Sex": "Male"}]
    classifications = {
        "Marriage Act": [
            {"value": "Hindu", "code": "HMA", "definition": "Hindu Marriage Act"},
        ],
        "Sex": [{"value": "Male", "code": "1", "definition": "Male"}],
    }
    new_cols, new_rows = append_code_definition_columns(columns, rows, classifications)
    assert new_cols == [
        "Marriage Act",
        "Sex",
        "Code (Marriage Act)",
        "Definition (Marriage Act)",
        "Code (Sex)",
        "Definition (Sex)",
    ]
    assert new_rows[0]["Code (Marriage Act)"] == "HMA"
    assert new_rows[0]["Definition (Marriage Act)"] == "Hindu Marriage Act"
    assert new_rows[0]["Code (Sex)"] == "1"
    assert new_rows[0]["Definition (Sex)"] == "Male"


def test_append_lgd_and_other_column_pairs_separately():
    """One generic + LGD → Code (col) + branded LGD (underscore key)."""
    columns = ["Marriage Act", "District", "Count"]
    rows = [{"Marriage Act": "Hindu", "District": "West", "Count": 2}]
    classifications = {
        "District": [{"value": "West", "code": "85", "definition": "West"}],
        "Marriage_Act": [
            {"value": "Hindu", "code": "HMA", "definition": "Hindu Marriage Act"},
        ],
    }
    new_cols, new_rows = append_code_definition_columns(columns, rows, classifications)
    assert new_cols == [
        "Marriage Act",
        "District",
        "Count",
        "Code (Marriage Act)",
        "Definition (Marriage Act)",
        "LGD codes",
        "LGD definition",
    ]
    assert new_rows[0]["LGD codes"] == "85"
    assert new_rows[0]["LGD definition"] == "West"
    assert new_rows[0]["Code (Marriage Act)"] == "HMA"
    assert new_rows[0]["Definition (Marriage Act)"] == "Hindu Marriage Act"


def test_append_matches_underscore_classification_key():
    columns = ["Marriage Act"]
    rows = [{"Marriage Act": "Special Marriage Act"}]
    classifications = {
        "Marriage_Act": [
            {
                "value": "Special Marriage Act",
                "code": "SMA",
                "definition": "Civil marriage",
            },
        ],
    }
    new_cols, new_rows = append_code_definition_columns(columns, rows, classifications)
    assert new_cols == ["Marriage Act", "Code (Marriage Act)", "Definition (Marriage Act)"]
    assert new_rows[0]["Code (Marriage Act)"] == "SMA"
    assert new_rows[0]["Definition (Marriage Act)"] == "Civil marriage"


def test_append_bracketed_pairs_idempotent():
    columns = [
        "Marriage Act",
        "Sex",
        "Code (Marriage Act)",
        "Definition (Marriage Act)",
        "Code (Sex)",
        "Definition (Sex)",
    ]
    rows = [
        {
            "Marriage Act": "Hindu",
            "Sex": "Male",
            "Code (Marriage Act)": "HMA",
            "Definition (Marriage Act)": "Hindu",
            "Code (Sex)": "1",
            "Definition (Sex)": "Male",
        }
    ]
    classifications = {
        "Marriage Act": [{"value": "Hindu", "code": "X", "definition": "Y"}],
        "Sex": [{"value": "Male", "code": "9", "definition": "Z"}],
    }
    new_cols, new_rows = append_code_definition_columns(columns, rows, classifications)
    assert new_cols == columns
    assert new_rows[0]["Code (Marriage Act)"] == "HMA"
    assert new_rows[0]["Code (Sex)"] == "1"


def test_append_skips_empty_code_definition_lists():
    columns = ["Sex", "Count"]
    rows = [{"Sex": "Male", "Count": 1}]
    classifications = {
        "Sex": [
            {"value": "Male", "code": "", "definition": ""},
            {"value": "Female", "code": "", "definition": None},
        ],
    }
    new_cols, new_rows = append_code_definition_columns(columns, rows, classifications)
    assert new_cols == columns
    assert "Code" not in new_rows[0]


def test_build_columns_schema_preserves_header_path_order():
    table = {
        "columns": [
            {"name": "State", "header_path": ["State"]},
            {"name": "Male", "header_path": ["URBAN", "Male"]},
            {"name": "Female", "header_path": ["URBAN", "Female"]},
            {"name": "col_A", "header_path": ["col_A"]},
        ],
        "rows": [["01", "10", "20", ""]],
    }
    schema = build_columns_schema(table)
    names = [c["name"] for c in schema["columns"]]
    assert names == ["State", "Male", "Female", "col_A"]
    assert schema["columns"][1]["header_path"] == ["URBAN", "Male"]


def test_export_from_schema_keeps_order_multilevel_and_blanks_placeholders():
    """Simulate catalogue ZIP: schema order + enrichment appended on the right."""
    schema = {
        "columns": [
            {"name": "State", "header_path": ["State"]},
            {"name": "Male", "header_group": "URBAN", "header_path": ["URBAN", "Male"]},
            {"name": "Female", "header_group": "URBAN", "header_path": ["URBAN", "Female"]},
            {"name": "col_J", "header_path": ["col_J"]},
        ],
    }
    rows = [
        {"State": "01", "Male": "10", "Female": "20", "col_J": "x"},
    ]
    leaf = _leaf_names_from_schema_columns(schema["columns"])
    # JSONB key-walk would reverse / scramble; schema order must win.
    classifications = {
        "State": [{"value": "01", "code": "DL", "definition": "Delhi"}],
        "SkippedDim": [{"value": "a", "code": "", "definition": ""}],
    }
    new_leaf, new_rows = append_code_definition_columns(leaf, rows, classifications)
    assert new_leaf[:4] == leaf
    assert new_leaf[4:] == ["LGD codes", "LGD definition"]
    assert "SkippedDim" not in "".join(new_leaf)

    export_columns = list(schema["columns"])
    for name in new_leaf[len(leaf):]:
        export_columns.append({"name": name, "header_path": [name]})
    table = {
        "title": "Parity",
        "columns": export_columns,
        "rows": new_rows,
    }
    wb = openpyxl.load_workbook(BytesIO(table_to_excel_bytes(table)))
    ws = wb.active
    # Multi-level URBAN band
    assert ws.cell(1, 2).value == "URBAN"
    assert ws.cell(2, 2).value == "Male"
    assert ws.cell(2, 3).value == "Female"
    assert "B1:C1" in {str(r) for r in ws.merged_cells.ranges}
    # Placeholder leaf blanked (depth-2 grid: leaf on row 2)
    assert ws.cell(2, 4).value in (None, "")
    # Body still present under placeholder column
    assert ws.cell(3, 4).value == "x"
    # Enrichment on the right (single-level path spans header depth)
    assert ws.cell(1, 5).value == "LGD codes"
    assert new_rows[0]["LGD codes"] == "DL"
    assert new_rows[0]["LGD definition"] == "Delhi"


def test_dataset_export_table_uses_columns_schema(monkeypatch):
    """_dataset_export_table prefers columns_schema over row key order."""
    fake_rows = [
        # Deliberately reverse-looking key order in the dict
        {"Female": "20", "Male": "10", "State": "01"},
    ]

    class _Cur:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def execute(self, *a, **k):
            return None

        def fetchall(self):
            return [{"row_data": fake_rows[0]}]

    class _Conn:
        def cursor(self, cursor_factory=None):
            return _Cur()

    monkeypatch.setattr(
        "app.services.catalogue.group_export._rows_from_dataset",
        lambda conn, dataset_id: fake_rows,
    )
    ds = {
        "dataset_id": "DS1",
        "title": "T",
        "table_id": "T1",
        "columns_schema": {
            "columns": [
                {"name": "State", "header_path": ["State"]},
                {"name": "Male", "header_path": ["URBAN", "Male"]},
                {"name": "Female", "header_path": ["URBAN", "Female"]},
            ],
        },
    }
    table = _dataset_export_table(_Conn(), ds)
    names = [c["name"] for c in table["columns"]]
    assert names == ["State", "Male", "Female"]
    assert table["columns"][1]["header_path"] == ["URBAN", "Male"]
