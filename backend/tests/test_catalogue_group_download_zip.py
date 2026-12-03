"""Catalogue group ZIP must include every dataset in the release."""
from __future__ import annotations

import zipfile
from io import BytesIO
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).parent.parent))

from app.services.catalogue.group_export import (
    build_group_download_zip,
    build_groups_download_zip,
)
from app.services.grouping.matching import _groups_without_metadata
from app.services.ingestion.wizard.table_export import (
    content_disposition_attachment,
    safe_download_stem,
    safe_zip_download_stem,
    safe_zip_entry_stem,
)


class _FakeCursor:
    def __init__(self, groups_by_id, datasets_by_mid, by_id):
        self._groups_by_id = groups_by_id
        self._datasets_by_mid = datasets_by_mid
        self._by_id = by_id
        self._result = []
        self._mode = None

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def execute(self, sql, params=None):
        q = " ".join(str(sql).lower().split())
        mid = params[0] if params else None
        if "from metadata_groups" in q:
            self._mode = "group"
            group = self._groups_by_id.get(mid) if mid else None
            self._result = [group] if group else []
        elif "dataset_id = any" in q:
            ids = list(params[0]) if params else []
            self._mode = "by_id"
            self._result = [self._by_id[i] for i in ids if i in self._by_id]
        elif "from datasets" in q and "metadata_id" in q:
            self._mode = "datasets"
            self._result = list(self._datasets_by_mid.get(mid, []))
        else:
            self._mode = None
            self._result = []

    def fetchone(self):
        return self._result[0] if self._result else None

    def fetchall(self):
        return list(self._result)


class _FakeConn:
    def __init__(self, groups_by_id, datasets_by_mid, by_id=None):
        self._groups_by_id = groups_by_id
        self._datasets_by_mid = datasets_by_mid
        self._by_id = by_id or {}

    def cursor(self, cursor_factory=None):
        return _FakeCursor(self._groups_by_id, self._datasets_by_mid, self._by_id)


def _empty_group(metadata_id: str, title: str, table_ids: list[str]) -> dict:
    return {
        "metadata_id": metadata_id,
        "title": title,
        "description": "",
        "product": "",
        "category": "",
        "geography": "",
        "frequency": "",
        "time_period": "",
        "data_source": "",
        "last_updated_date": None,
        "future_release": "",
        "key_statistics": "",
        "remarks": "",
        "sector": "",
        "theme": "",
        "classifications": {},
        "nmds_concepts": [],
        "table_ids": table_ids,
    }


def test_build_group_download_zip_includes_all_datasets():
    group = _empty_group("META-1", "Transport chapter", ["DS_1", "DS_2", "DS_3"])
    datasets = [
        {"dataset_id": "DS_1", "title": "Table A", "table_id": "T1", "classifications": {}},
        {"dataset_id": "DS_2", "title": "Table A", "table_id": "T2", "classifications": {}},
        {"dataset_id": "DS_3", "title": "Table C", "table_id": "T3", "classifications": {}},
    ]
    rows_by_ds = {
        "DS_1": [{"col": "x", "n": 1}],
        "DS_2": [{"col": "y", "n": 2}],
        "DS_3": [{"col": "z", "n": 3}],
    }

    real_columns = build_group_download_zip.__globals__["_columns_and_rows_from_dataset"]

    def _fake_rows(conn, dataset_id):
        rows = rows_by_ds[dataset_id]
        cols = list(rows[0].keys())
        return cols, rows

    build_group_download_zip.__globals__["_columns_and_rows_from_dataset"] = _fake_rows
    try:
        payload, name = build_group_download_zip(
            _FakeConn({"META-1": group}, {"META-1": datasets}),
            "META-1",
        )
    finally:
        build_group_download_zip.__globals__["_columns_and_rows_from_dataset"] = real_columns

    assert name.endswith("_tables.zip")
    with zipfile.ZipFile(BytesIO(payload), "r") as zf:
        names = zf.namelist()
    assert len(names) == 3
    assert len(set(names)) == 3
    assert all(n.endswith(".xlsx") for n in names)
    assert all("/" not in n for n in names)


def test_build_groups_download_zip_includes_all_groups():
    group_a = _empty_group("META-A", "Group A", ["DS_A1", "DS_A2"])
    group_b = _empty_group("META-B", "Group B", ["DS_B1"])
    datasets_a = [
        {"dataset_id": "DS_A1", "title": "Alpha", "table_id": "TA1", "classifications": {}},
        {"dataset_id": "DS_A2", "title": "Beta", "table_id": "TA2", "classifications": {}},
    ]
    datasets_b = [
        {"dataset_id": "DS_B1", "title": "Gamma", "table_id": "TB1", "classifications": {}},
    ]
    rows_by_ds = {
        "DS_A1": [{"col": "a", "n": 1}],
        "DS_A2": [{"col": "b", "n": 2}],
        "DS_B1": [{"col": "c", "n": 3}],
    }

    real_columns = build_groups_download_zip.__globals__["_columns_and_rows_from_dataset"]

    def _fake_rows(conn, dataset_id):
        rows = rows_by_ds[dataset_id]
        return list(rows[0].keys()), rows

    build_groups_download_zip.__globals__["_columns_and_rows_from_dataset"] = _fake_rows
    try:
        payload, name = build_groups_download_zip(
            _FakeConn(
                {"META-A": group_a, "META-B": group_b},
                {"META-A": datasets_a, "META-B": datasets_b},
            ),
            ["META-A", "META-B", "META-A"],  # dedupe
        )
    finally:
        build_groups_download_zip.__globals__["_columns_and_rows_from_dataset"] = real_columns

    assert name.endswith("_all_tables.zip")
    with zipfile.ZipFile(BytesIO(payload), "r") as zf:
        names = zf.namelist()
    assert len(names) == 3
    assert all(n.endswith(".xlsx") for n in names)
    assert all("/" in n for n in names)
    folders = {n.split("/")[0] for n in names}
    assert folders == {"Group_A", "Group_B"}
    assert any(n.endswith("/Alpha.xlsx") for n in names)
    assert any(n.endswith("/Gamma.xlsx") for n in names)


def test_excel_without_metadata_groups_by_workbook():
    tables = [
        {"id": "a", "title": "Left", "source_type": "xlsx", "source_file": "chap10.xls", "sheet": "10.2a"},
        {"id": "b", "title": "Right", "source_type": "xlsx", "source_file": "chap10.xls", "sheet": "10.2a"},
        {"id": "c", "title": "Other", "source_type": "xlsx", "source_file": "other.xls", "sheet": "1"},
    ]
    result = _groups_without_metadata(tables)
    assert result["method"] == "workbook"
    assert len(result["groups"]) == 2
    by_file = {g["file_name"]: g for g in result["groups"]}
    assert len(by_file["chap10.xls"]["matched_tables"]) == 2
    assert len(by_file["other.xls"]["matched_tables"]) == 1


def test_safe_download_stem_ascii_and_hindi_fallback():
    assert safe_download_stem({"title": "Transport chapter"}, fallback="META") == "Transport_chapter"
    # Pure Devanagari → fall back to table_id / id.
    assert safe_download_stem(
        {"title": "परिवहन एवं संचार", "table_id": "T-10.2", "id": "DS_1"},
        fallback="META-1",
    ) == "T-10.2"
    assert safe_download_stem(
        {"title": "परिवहन एवं संचार"},
        fallback="META-HINDI-1",
    ) == "META-HINDI-1"
    # Bilingual: keep ASCII residue from the English half.
    stem = safe_download_stem(
        {"title": "X. परिवहन - Transport activities", "id": "DS_9"},
        fallback="META",
    )
    assert stem.isascii()
    assert "Transport" in stem
    assert len(stem) <= 40


def test_safe_download_stem_caps_long_titles():
    long_title = "Activities Of Delhi Metro Rail Corporation Limited And More Text Here"
    stem = safe_download_stem({"title": long_title, "table_id": "T-metro"}, fallback="META")
    assert stem.isascii()
    assert len(stem) <= 40
    # Title still preferred when using safe_download_stem (first candidate).
    assert stem.startswith("Activities")


def test_safe_zip_entry_stem_prefers_short_id():
    long_title = (
        "10.2 (C) Activities Of Delhi Metro Rail Corporation Limited Transport"
    )
    stem = safe_zip_entry_stem(
        {"title": long_title, "table_id": "T-metro", "id": "DS_LONG"},
        fallback="META-1",
    )
    assert stem == "T-metro"


def test_safe_zip_download_stem_uses_id_when_title_long():
    long_title = (
        "X. Transport And Communication Chapter With A Very Long English Title"
    )
    assert safe_zip_download_stem(long_title, "META-HI") == "META-HI"
    assert safe_zip_download_stem("Transport", "META-HI") == "Transport"


def test_content_disposition_attachment_latin1_safe():
    header = content_disposition_attachment(
        "META-1_tables.zip",
        display_filename="परिवहन_tables.zip",
    )
    header.encode("latin-1")  # must not raise
    assert 'filename="META-1_tables.zip"' in header
    assert "filename*=UTF-8''" in header

    ascii_only = content_disposition_attachment("Transport_tables.zip")
    ascii_only.encode("latin-1")
    assert 'filename="Transport_tables.zip"' in ascii_only
    assert "filename*=" not in ascii_only


def test_build_group_download_zip_hindi_titles_ascii_entries():
    """Hindi titles must not break ZIP; entry names stay ASCII; xlsx still builds."""
    group = _empty_group(
        "META-HI",
        "X. परिवहन एवं संचार - Transport",
        ["DS_HI_1", "DS_HI_2"],
    )
    datasets = [
        {
            "dataset_id": "DS_HI_1",
            "title": "दिल्ली मेट्रो की गतिविधियां",
            "table_id": "T-metro",
            "classifications": {},
        },
        {
            "dataset_id": "DS_HI_2",
            "title": "Activities Of DIMTS",
            "table_id": "T-dimts",
            "classifications": {},
        },
    ]
    rows_by_ds = {
        "DS_HI_1": [{"जिला": "पूर्व", "n": 1}],
        "DS_HI_2": [{"District": "East", "n": 2}],
    }

    real_columns = build_group_download_zip.__globals__["_columns_and_rows_from_dataset"]

    def _fake_rows(conn, dataset_id):
        rows = rows_by_ds[dataset_id]
        return list(rows[0].keys()), rows

    build_group_download_zip.__globals__["_columns_and_rows_from_dataset"] = _fake_rows
    try:
        payload, name = build_group_download_zip(
            _FakeConn({"META-HI": group}, {"META-HI": datasets}),
            "META-HI",
        )
    finally:
        build_group_download_zip.__globals__["_columns_and_rows_from_dataset"] = real_columns

    assert name.isascii()
    assert name.endswith("_tables.zip")
    # Short group title "Transport" fits; stem before suffix ≤ 40.
    assert len(name.replace("_tables.zip", "")) <= 40
    content_disposition_attachment(name).encode("latin-1")

    with zipfile.ZipFile(BytesIO(payload), "r") as zf:
        names = zf.namelist()
        assert len(names) == 2
        assert all(n.isascii() for n in names)
        assert all(n.endswith(".xlsx") for n in names)
        assert all(len(Path(n).stem) <= 40 for n in names)
        # Workbook bytes are valid xlsx (ZIP-of-xml); naming-only change.
        for n in names:
            data = zf.read(n)
            assert data[:2] == b"PK"
            with zipfile.ZipFile(BytesIO(data), "r") as xlsx:
                assert "[Content_Types].xml" in xlsx.namelist()


def test_build_group_download_zip_long_title_uses_short_paths():
    """Long English titles must not produce overlong ZIP / entry names."""
    long_group = (
        "10. Transport And Communication Activities Of Delhi Metro And DIMTS Chapter"
    )
    long_table = (
        "10.2 (C) Activities Of Delhi Metro Rail Corporation Limited Passenger Trips"
    )
    group = _empty_group("META-LONG", long_group, ["DS_L1", "DS_L2"])
    datasets = [
        {
            "dataset_id": "DS_L1",
            "title": long_table,
            "table_id": "T-10.2c",
            "classifications": {},
        },
        {
            "dataset_id": "DS_L2",
            "title": "Activities Of DIMTS Bus Corridor Operations Report",
            "table_id": "T-dimts",
            "classifications": {},
        },
    ]
    rows_by_ds = {
        "DS_L1": [{"District": "East", "n": 1}],
        "DS_L2": [{"District": "West", "n": 2}],
    }
    real_columns = build_group_download_zip.__globals__["_columns_and_rows_from_dataset"]

    def _fake_rows(conn, dataset_id):
        rows = rows_by_ds[dataset_id]
        return list(rows[0].keys()), rows

    build_group_download_zip.__globals__["_columns_and_rows_from_dataset"] = _fake_rows
    try:
        payload, name = build_group_download_zip(
            _FakeConn({"META-LONG": group}, {"META-LONG": datasets}),
            "META-LONG",
        )
    finally:
        build_group_download_zip.__globals__["_columns_and_rows_from_dataset"] = real_columns

    assert name == "META-LONG_tables.zip"
    with zipfile.ZipFile(BytesIO(payload), "r") as zf:
        stems = [Path(n).stem for n in zf.namelist()]
        assert all(len(s) <= 40 for s in stems)
        assert "T-10.2c" in stems
        assert "T-dimts" in stems
