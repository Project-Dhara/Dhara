"""Builds a single-sheet .xlsx from an extracted table so downloads match
Preview: multi-level column headers (header_path / raw_header_rows) with
merged group bands, then one data row per record.

Supports both Excel-pipeline tables (columns: list[str], rows: list[dict],
optional raw_header_rows) and PDF-pipeline tables (columns: list[{name,
header_path, …}], rows: list[list]).
"""

from __future__ import annotations

import re
import unicodedata
from io import BytesIO
from typing import Any, Optional
from urllib.parse import quote

import openpyxl
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter


# Catalogue enrichment headers (group_export) — mild highlight so stewards spot them.
_STANDARD_CODE_HEADERS = frozenset({"NCO 2015 codes", "LGD codes"})
_STANDARD_CODE_HEADER_FILL = PatternFill(
    start_color="DDEBF7",
    end_color="DDEBF7",
    fill_type="solid",
)
_STANDARD_CODE_HEADER_FONT = Font(bold=True)


_BANNER_ROOT_RE = re.compile(
    r"^(?:table|statement|annex(?:ure)?)\s*[:.\-–—]?\s*\S",
    re.IGNORECASE,
)

# Synthetic leaf headers from layout/PDF extractors — blank in download Excel.
_PLACEHOLDER_HEADER_RE = re.compile(
    r"^(?:col_[A-Za-z]+|Col_\d+|unnamed(?:[:\s._-]*\d+)?)$",
    re.IGNORECASE,
)


def is_placeholder_header_label(label: Any) -> bool:
    s = str(label or "").strip()
    return (not s) or bool(_PLACEHOLDER_HEADER_RE.match(s))


def display_header_label(label: Any) -> str:
    """Empty string for blank / Col_1 / col_A placeholders; otherwise the label."""
    s = str(label or "").strip()
    if is_placeholder_header_label(s):
        return ""
    return s


def build_columns_schema(table: dict) -> dict[str, Any]:
    """Ordered column objects + optional raw_header_rows for catalogue download.

    Stores full ``header_path`` so ZIP export can rebuild Preview multi-level
    merges without relying on JSONB row key order.
    """
    columns = table.get("columns") or []
    col_objs: list[dict[str, Any]] = []
    names: list[str] = []
    for i, col in enumerate(columns):
        if isinstance(col, str):
            name = col or f"column_{i + 1}"
            path = [name] if name else []
            group = None
        elif isinstance(col, dict):
            name = str(col.get("name") or f"column_{i + 1}")
            raw_path = col.get("header_path")
            if isinstance(raw_path, (list, tuple)) and raw_path:
                path = [str(p).strip() for p in raw_path if str(p).strip()]
            else:
                path = []
            group = col.get("header_group")
            if group is not None:
                group = str(group).strip() or None
        else:
            name = f"column_{i + 1}"
            path = [name]
            group = None
        names.append(name)
        if not path:
            path = [name]
        col_objs.append({
            "name": name,
            "header_path": path,
            "header_group": group,
        })

    raw = table.get("raw_header_rows")
    raw_rows = raw if isinstance(raw, list) else None
    if raw_rows and names:
        from_raw = _paths_from_raw_header_rows(raw_rows, names)
        if from_raw is not None:
            for i, path in enumerate(from_raw):
                if i >= len(col_objs):
                    break
                col_objs[i]["header_path"] = path
                if len(path) >= 2 and not col_objs[i].get("header_group"):
                    col_objs[i]["header_group"] = path[0]

    payload: dict[str, Any] = {"columns": col_objs}
    if raw_rows:
        payload["raw_header_rows"] = raw_rows
    return payload


def _column_names(table: dict) -> list[str]:
    columns = table.get("columns") or []
    names: list[str] = []
    for i, col in enumerate(columns):
        if isinstance(col, str):
            names.append(col or f"Col_{i + 1}")
        elif isinstance(col, dict):
            names.append(str(col.get("name") or f"Col_{i + 1}"))
        else:
            names.append(f"Col_{i + 1}")
    return names


def _iter_row_values(row: Any, col_names: list[str]) -> list[Any]:
    if isinstance(row, dict):
        return [row.get(c) for c in col_names]
    if isinstance(row, (list, tuple)):
        vals = list(row[: len(col_names)])
        while len(vals) < len(col_names):
            vals.append(None)
        return vals
    return [None] * len(col_names)


def _safe_sheet_title(name: Any) -> str:
    """Excel forbids \\ / ? * [ ] : in worksheet titles (max 31 chars)."""
    cleaned = re.sub(r'[:\\/?*\[\]]+', ' ', str(name or 'Table'))
    cleaned = re.sub(r'\s+', ' ', cleaned).strip(" '") or 'Table'
    return cleaned[:31] or 'Table'


def _cell_str(value: Any) -> str:
    if value is None:
        return ""
    s = str(value).strip()
    return s


def _forward_fill_row(row: list[Any], n_cols: int) -> list[str]:
    filled: list[str] = []
    last = ""
    for i in range(n_cols):
        raw = _cell_str(row[i]) if i < len(row) else ""
        if raw:
            last = raw
            filled.append(raw)
        else:
            filled.append(last)
    return filled


def _collapse_consecutive(parts: list[str]) -> list[str]:
    out: list[str] = []
    for p in parts:
        s = (p or "").strip()
        if not s:
            continue
        if out and out[-1].lower() == s.lower():
            continue
        out.append(s)
    return out


def _filter_banner_roots(path: list[str]) -> list[str]:
    if not path:
        return path
    filtered = [
        p for i, p in enumerate(path)
        if i == len(path) - 1 or not _BANNER_ROOT_RE.match(p)
    ]
    return filtered or path[-1:]


def _column_header_path(col: Any) -> list[str]:
    """Mirror frontend columnHeaderPath — display path, not uniquified name."""
    if isinstance(col, str):
        name = col.strip()
        parts = [p.strip() for p in re.split(r"\s*/\s*", name) if p.strip()]
        return parts if parts else ([name] if name else [""])

    if not isinstance(col, dict):
        return [""]

    raw = col.get("header_path")
    if isinstance(raw, (list, tuple)) and len(raw) > 0:
        path = _collapse_consecutive([_cell_str(p) for p in raw if _cell_str(p)])
        if path:
            return _filter_banner_roots(path)

    name = _cell_str(col.get("name"))
    group = _cell_str(col.get("header_group"))
    if group and group.lower() != name.lower() and not _BANNER_ROOT_RE.match(group):
        return [group, name] if name else [group]
    if name:
        parts = [p.strip() for p in re.split(r"\s*/\s*", name) if p.strip()]
        return parts if len(parts) >= 2 else [name]
    return [""]


def _paths_from_raw_header_rows(
    raw_header_rows: list,
    col_names: list[str],
) -> Optional[list[list[str]]]:
    n_cols = len(col_names)
    if n_cols <= 0:
        return None
    matrix = [
        r for r in (raw_header_rows or [])
        if isinstance(r, (list, tuple)) and any(_cell_str(v) for v in r)
    ]
    if len(matrix) < 2:
        return None
    filled = [_forward_fill_row(list(r), n_cols) for r in matrix]
    paths: list[list[str]] = []
    for i, name in enumerate(col_names):
        path = _collapse_consecutive([row[i] for row in filled])
        paths.append(_filter_banner_roots(path) if path else [name])
    return paths


def _header_paths_for_table(table: dict, col_names: list[str]) -> list[list[str]]:
    """Build per-column header paths matching Preview rendering."""
    if not col_names:
        return []

    from_raw = _paths_from_raw_header_rows(table.get("raw_header_rows") or [], col_names)
    if from_raw is not None:
        return from_raw

    columns = table.get("columns") or []
    if columns and all(isinstance(c, dict) for c in columns):
        paths = [_column_header_path(c) for c in columns]
        # Pad / trim to col_names length
        while len(paths) < len(col_names):
            paths.append([col_names[len(paths)]])
        return paths[: len(col_names)]

    return [_column_header_path(name) for name in col_names]


def _place_header_path(path: list[str], depth: int) -> list[Optional[dict]]:
    """Place a column path into a depth-tall grid (frontend placeHeaderPath)."""
    cells: list[Optional[dict]] = [None] * depth
    if not path:
        return cells
    extra = max(0, depth - len(path))
    row = 0
    for i, label in enumerate(path):
        row_span = (1 + extra) if i == 0 else 1
        prefix = "\0".join(path[: i + 1])
        cells[row] = {"label": label, "row_span": row_span, "prefix": prefix}
        for k in range(1, row_span):
            if row + k < depth:
                cells[row + k] = {"covered": True}
        row += row_span
    return cells


def _build_header_segments(paths: list[list[str]]) -> tuple[int, list[list[dict]]]:
    """Build N header rows of visible segments with colspan/rowspan."""
    if not paths:
        return 1, []
    depth = max(1, max((len(p) for p in paths), default=1))
    grid = [_place_header_path(p, depth) for p in paths]
    rows: list[list[dict]] = []
    n_cols = len(paths)
    for r in range(depth):
        segs: list[dict] = []
        c = 0
        while c < n_cols:
            cell = grid[c][r]
            if not cell or cell.get("covered"):
                c += 1
                continue
            col_span = 1
            while (
                c + col_span < n_cols
                and grid[c + col_span][r]
                and not grid[c + col_span][r].get("covered")
                and grid[c + col_span][r].get("prefix") == cell.get("prefix")
                and grid[c + col_span][r].get("row_span") == cell.get("row_span")
            ):
                col_span += 1
            segs.append({
                "label": cell["label"],
                "col_span": col_span,
                "row_span": int(cell["row_span"]),
                "start": c,
            })
            c += col_span
        rows.append(segs)
    return depth, rows


def _apply_standard_code_header_style(cell) -> None:
    """Bold + soft fill when leaf header is NCO 2015 codes or LGD codes."""
    if cell.value in _STANDARD_CODE_HEADERS:
        cell.font = _STANDARD_CODE_HEADER_FONT
        cell.fill = _STANDARD_CODE_HEADER_FILL


def _write_multi_level_headers(ws, paths: list[list[str]]) -> int:
    """Write Preview-matching header rows with merges. Returns header row count."""
    depth, rows = _build_header_segments(paths)
    if not paths:
        return 0

    header_font = Font(bold=True)
    center = Alignment(horizontal="center", vertical="center", wrap_text=True)
    left = Alignment(horizontal="left", vertical="center", wrap_text=True)

    for r, segs in enumerate(rows):
        excel_row = r + 1
        for seg in segs:
            start_col = seg["start"] + 1
            end_col = seg["start"] + seg["col_span"]
            end_row = excel_row + seg["row_span"] - 1
            cell = ws.cell(
                row=excel_row,
                column=start_col,
                value=display_header_label(seg["label"]),
            )
            cell.font = header_font
            _apply_standard_code_header_style(cell)
            is_group = seg["col_span"] > 1 or (
                depth > 1 and excel_row + seg["row_span"] - 1 < depth
            )
            cell.alignment = center if is_group or seg["col_span"] > 1 else left
            if end_col > start_col or end_row > excel_row:
                ws.merge_cells(
                    start_row=excel_row,
                    start_column=start_col,
                    end_row=end_row,
                    end_column=end_col,
                )
    return depth


def _append_field_value_sheet(wb, title: str, rows: list[tuple[Any, Any]]) -> None:
    """Add a two-column Field / Value worksheet (creates headers even if empty)."""
    ws = wb.create_sheet(title=_safe_sheet_title(title))
    ws.append(["Field", "Value"])
    for field, value in rows or []:
        ws.append([field, "" if value is None else value])
    ws.column_dimensions["A"].width = 28
    ws.column_dimensions["B"].width = 56


def table_to_excel_bytes(
    table: dict,
    *,
    metadata_pairs: Optional[list[tuple[Any, Any]]] = None,
    nmds_pairs: Optional[list[tuple[Any, Any]]] = None,
) -> bytes:
    """Build .xlsx for a table. Optionally append Metadata and NMDS sheets."""
    wb = openpyxl.Workbook()
    ws = wb.active
    sheet_name = table.get("sheet") or table.get("title") or table.get("table_id") or "Table"
    ws.title = _safe_sheet_title(sheet_name)

    col_names = _column_names(table)
    rows = table.get("rows") or []
    paths = _header_paths_for_table(table, col_names)

    header_depth = 0
    if paths:
        header_depth = _write_multi_level_headers(ws, paths)
    elif col_names:
        for i, name in enumerate(col_names, start=1):
            cell = ws.cell(row=1, column=i, value=display_header_label(name))
            _apply_standard_code_header_style(cell)
        header_depth = 1

    for row in rows:
        ws.append(_iter_row_values(row, col_names))

    # Modest column widths so multi-line headers stay readable
    for i in range(1, len(col_names) + 1):
        letter = get_column_letter(i)
        ws.column_dimensions[letter].width = min(28, max(10, len(str(paths[i - 1][-1] if paths else col_names[i - 1])) + 2))

    if header_depth > 1:
        for r in range(1, header_depth + 1):
            ws.row_dimensions[r].height = 18

    if metadata_pairs is not None:
        _append_field_value_sheet(wb, "Metadata", metadata_pairs)
    if nmds_pairs is not None:
        _append_field_value_sheet(wb, "NMDS", nmds_pairs)

    buf = BytesIO()
    wb.save(buf)
    return buf.getvalue()


_ASCII_STEM_RE = re.compile(r"[^A-Za-z0-9._\-]+")
# Keep ZIP/Temp extract paths under Windows MAX_PATH (~260).
_DEFAULT_STEM_MAX_LEN = 40


def _try_ascii_stem(raw: Any, *, max_len: Optional[int] = _DEFAULT_STEM_MAX_LEN) -> str:
    """NFKD → ASCII-only → [A-Za-z0-9._-]. Empty string if no ASCII residue.

    ``max_len=None`` leaves the stem uncapped (for length checks before choosing
    a shorter id). Default 40 keeps Windows Explorer ZIP extract reliable.
    """
    text = str(raw or "").strip()
    if not text:
        return ""
    normalized = unicodedata.normalize("NFKD", text)
    ascii_text = normalized.encode("ascii", "ignore").decode("ascii")
    stem = _ASCII_STEM_RE.sub("_", ascii_text).strip("._")
    if max_len is not None:
        stem = stem[: max(1, int(max_len))]
    return stem


def _ascii_stem_from_text(
    raw: Any,
    *,
    fallback: str = "table",
    max_len: Optional[int] = _DEFAULT_STEM_MAX_LEN,
) -> str:
    """Like ``_try_ascii_stem`` but never empty — uses ``fallback`` then ``table``."""
    stem = _try_ascii_stem(raw, max_len=max_len)
    if stem:
        return stem
    stem = _try_ascii_stem(fallback, max_len=max_len)
    return stem or "table"


def safe_download_stem(
    table: dict,
    fallback: str = "table",
    *,
    max_len: int = _DEFAULT_STEM_MAX_LEN,
) -> str:
    """ASCII filesystem-safe basename (no extension) for ZIP/HTTP downloads.

    Pure Hindi / non-ASCII titles fall back to table_id / id / ``fallback`` so
    Content-Disposition and Windows unzip stay reliable. Workbook *content* is
    unchanged — only archive entry and download filenames use this stem.
    """
    table = table if isinstance(table, dict) else {}
    for raw in (
        table.get("title"),
        table.get("table_id"),
        table.get("id"),
        fallback,
    ):
        stem = _try_ascii_stem(raw, max_len=max_len)
        if stem:
            return stem
    return _ascii_stem_from_text(fallback, fallback="table", max_len=max_len)


def safe_zip_entry_stem(
    table: dict,
    fallback: str = "table",
    *,
    max_len: int = _DEFAULT_STEM_MAX_LEN,
) -> str:
    """ZIP entry stem: short title when it fits, else table_id / id / fallback.

    Long bilingual titles lose to short ``table_id`` values so nested ZIP
    extract paths stay under Windows MAX_PATH.
    """
    table = table if isinstance(table, dict) else {}
    title_full = _try_ascii_stem(table.get("title"), max_len=None)
    if title_full and len(title_full) <= max_len:
        return title_full
    for raw in (table.get("table_id"), table.get("id"), fallback):
        stem = _try_ascii_stem(raw, max_len=max_len)
        if stem:
            return stem
    return _ascii_stem_from_text(fallback, fallback="table", max_len=max_len)


def safe_zip_download_stem(
    title: str,
    metadata_id: str,
    *,
    max_len: int = _DEFAULT_STEM_MAX_LEN,
) -> str:
    """Outer ZIP basename: short title when it fits, else metadata id."""
    title_full = _try_ascii_stem(title, max_len=None)
    if title_full and len(title_full) <= max_len:
        return title_full
    return _ascii_stem_from_text(metadata_id, fallback="release", max_len=max_len)


def _ascii_download_filename(filename: str, *, fallback: str = "download") -> str:
    """ASCII-only download basename, preserving a simple extension when present."""
    raw_name = str(filename or "").strip() or fallback
    leaf = raw_name.replace("\\", "/").rsplit("/", 1)[-1]
    if "." in leaf:
        stem_part, ext = leaf.rsplit(".", 1)
        ext_ascii = _ASCII_STEM_RE.sub("", ext) or "bin"
        stem_ascii = _ascii_stem_from_text(stem_part, fallback=fallback)
        return f"{stem_ascii}.{ext_ascii}"
    return _ascii_stem_from_text(leaf, fallback=fallback)


def content_disposition_attachment(
    filename: str,
    *,
    display_filename: Optional[str] = None,
) -> str:
    """Latin-1-safe Content-Disposition for Starlette/uvicorn.

    Always includes an ASCII ``filename=``. Adds RFC 5987
    ``filename*=UTF-8''…`` when the display name is non-ASCII so browsers can
    still show a nicer name while the header stays latin-1-encodable.
    """
    ascii_quoted = _ascii_download_filename(filename).replace("\\", "_").replace('"', "_")
    header = f'attachment; filename="{ascii_quoted}"'

    display = str(display_filename or filename or ascii_quoted).strip() or ascii_quoted
    try:
        display.encode("ascii")
    except UnicodeEncodeError:
        header = f"{header}; filename*=UTF-8''{quote(display, safe='')}"
    return header
