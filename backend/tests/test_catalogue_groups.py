"""Unit tests for catalogue group shaping and table code/definition append."""
from __future__ import annotations

from io import BytesIO

import openpyxl

from app.db.repositories.catalogue import _shape_group_row
from app.services.catalogue.group_export import (
    _dataset_export_table,
    _leaf_names_from_schema_columns,
    append_code_definition_columns,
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
        "Definition",
    ]
    assert new_rows[0]["NCO 2015 codes"] == "23"
    assert new_rows[0]["Definition"] == "Teaching professionals"
    assert new_rows[1]["NCO 2015 codes"] == "22"  # case-insensitive match
    assert new_rows[2]["NCO 2015 codes"] == ""
    assert new_rows[2]["Definition"] == ""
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
    assert new_cols == ["District", "Count", "LGD codes", "Definition"]
    assert new_rows[0]["LGD codes"] == "07"
    assert new_rows[0]["Definition"] == "South Delhi"


def test_append_generic_code_at_end():
    columns = ["Sex", "Count"]
    rows = [{"Sex": "Male", "Count": 1}]
    classifications = {
        "Sex": [{"value": "Male", "code": "1", "definition": "Male"}],
    }
    new_cols, new_rows = append_code_definition_columns(columns, rows, classifications)
    assert new_cols == ["Sex", "Count", "Code", "Definition"]
    assert new_rows[0]["Code"] == "1"
    assert new_rows[0]["Definition"] == "Male"


def test_append_is_idempotent_when_already_present():
    columns = ["Sex", "Code", "Definition"]
    rows = [{"Sex": "Male", "Code": "M", "Definition": "Male"}]
    classifications = {
        "Sex": [{"value": "Male", "code": "1", "definition": "M"}],
    }
    new_cols, new_rows = append_code_definition_columns(columns, rows, classifications)
    assert new_cols == columns
    assert new_rows[0]["Code"] == "M"


def test_append_is_idempotent_when_end_nco_present():
    columns = ["Occupation", "Count", "NCO 2015 codes", "Definition"]
    rows = [
        {
            "Occupation": "Teacher",
            "Count": 1,
            "NCO 2015 codes": "23",
            "Definition": "Teaching",
        }
    ]
    classifications = {
        "Occupation": [{"value": "Teacher", "code": "99", "definition": "Other"}],
    }
    new_cols, new_rows = append_code_definition_columns(columns, rows, classifications)
    assert new_cols == columns
    assert new_rows[0]["NCO 2015 codes"] == "23"


def test_append_second_classified_column_disambiguates():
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
        "Definition",
        "Code",
        "Definition (2)",
    ]
    assert new_rows[0]["NCO 2015 codes"] == "23"
    assert new_rows[0]["Definition"] == "Teaching"
    assert new_rows[0]["Code"] == "1"
    assert new_rows[0]["Definition (2)"] == "Male"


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
    assert new_leaf[4:] == ["LGD codes", "Definition"]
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
    assert new_rows[0]["Definition"] == "Delhi"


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
