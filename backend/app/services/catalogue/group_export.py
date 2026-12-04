"""Build a downloadable ZIP for one published metadata group (release).

Each linked table is exported as .xlsx with Code and Definition columns
appended at the end for every classified / harmonised dimension column —
looked up from the steward code lists on the dataset (falling back to the
group). LGD / NCO columns use standard-aware code headers. Each workbook
also includes Metadata and NMDS sheets for the release.
"""
from __future__ import annotations

import json
import re
import zipfile
from io import BytesIO
from typing import Any, Optional

import psycopg2.extras

from app.services.classification.classifications import _normalize_classification_values
from app.services.classification.title_places import (
    _candidate_from_title,
    is_delhi_area_short_form,
)
from app.services.ingestion.wizard.table_export import (
    safe_zip_download_stem,
    safe_zip_entry_stem,
    table_to_excel_bytes,
)

# Matches Classify.jsx TITLE_PLACES_COLUMN — synthetic title-place LGD dimension.
_TITLE_PLACE_COLUMN = "District"

# Catalogue fields written to the Metadata sheet (label, db column).
_METADATA_SHEET_FIELDS: tuple[tuple[str, str], ...] = (
    ("title", "title"),
    ("product", "product"),
    ("category", "category"),
    ("geography", "geography"),
    ("frequency", "frequency"),
    ("time_period", "time_period"),
    ("data_source", "data_source"),
    ("description", "description"),
    ("last_updated", "last_updated_date"),
    ("future_release", "future_release"),
    ("key_statistics", "key_statistics"),
    ("remarks", "remarks"),
    ("sector", "sector"),
    ("theme", "theme"),
)


def _metadata_pairs_from_group(group: dict) -> list[tuple[str, Any]]:
    pairs: list[tuple[str, Any]] = []
    for label, key in _METADATA_SHEET_FIELDS:
        val = group.get(key)
        if val is None or (isinstance(val, str) and not val.strip()):
            # Still include blank so the sheet is complete for steward review.
            pairs.append((label, ""))
        else:
            pairs.append((label, val))
    return pairs


def _nmds_pairs_from_raw(raw: Any) -> list[tuple[str, Any]]:
    """Flatten nmds_concepts JSON into Field / Value rows."""
    if not raw:
        return []
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except json.JSONDecodeError:
            return []
    # Wrapped { standard, concepts }
    if isinstance(raw, dict) and "concepts" in raw:
        concepts = raw.get("concepts")
        if isinstance(concepts, dict):
            return [
                (str(k), "" if v is None else v)
                for k, v in concepts.items()
                if k != "standard"
            ]
        if isinstance(concepts, list):
            raw = concepts
        else:
            return []
    if isinstance(raw, dict):
        return [
            (str(k), "" if v is None else v)
            for k, v in raw.items()
            if k != "standard"
        ]
    pairs: list[tuple[str, Any]] = []
    if isinstance(raw, list):
        for row in raw:
            if not isinstance(row, dict):
                continue
            concept = str(row.get("concept") or row.get("field") or "").strip()
            details = row.get("details")
            if details is None:
                details = row.get("value") or row.get("code") or ""
            if not concept and not str(details or "").strip():
                continue
            label = concept or str(row.get("item_no") or "concept")
            pairs.append((label, details if details is not None else ""))
    return pairs


def _parse_json(value, fallback):
    if value is None:
        return fallback
    if isinstance(value, type(fallback)):
        return value
    if isinstance(value, str):
        try:
            return json.loads(value)
        except json.JSONDecodeError:
            return fallback
    return fallback


def _norm_key(value: Any) -> str:
    return str(value or "").strip().lower()


def _lookup_maps(classifications: dict) -> dict[str, dict[str, tuple[str, str]]]:
    """column_name → {normalized_value → (code, definition)}.

    Only dimensions with at least one non-empty code or definition are
    returned — seed-only / unfilled lists do not get Code/Definition columns.
    """
    out: dict[str, dict[str, tuple[str, str]]] = {}
    if not isinstance(classifications, dict):
        return out
    for name, codes in classifications.items():
        if not name:
            continue
        mapping: dict[str, tuple[str, str]] = {}
        for entry in _normalize_classification_values(codes):
            key = _norm_key(entry.get("value"))
            if not key or key in mapping:
                continue
            mapping[key] = (
                str(entry.get("code") or "").strip(),
                str(entry.get("definition") or "").strip(),
            )
        if mapping and any(code or definition for code, definition in mapping.values()):
            out[str(name)] = mapping
    return out


# Mirror frontend/src/lib/classifyColumns.js occupation / LGD *name* heuristics.
# Do not treat bare "Agency" as LGD here — Suggest LGD in the UI is value-aware;
# export still uses classic geo headers only for the "LGD codes" column title.
_OCCUPATION_ID_TOKENS = frozenset({"id", "code", "number", "no", "num", "key"})
_LGD_ID_TOKENS = frozenset({"id", "code", "number", "no", "num", "key"})
_LGD_NAME_RE = re.compile(
    r"(?:^|_)(?:state|district|sub[_\s-]?districts?|tehsils?|taluks?|blocks?|"
    r"villages?|wards?|local[_\s-]?bod(?:y|ies)|municipalit(?:y|ies)|"
    r"corporations?|cantonments?|panchayats?|lgd)(?:_|$)",
    re.IGNORECASE,
)
_LGD_GEO_TOKEN_RE = re.compile(
    r"^(?:state|district|subdistrict|tehsil|taluk|block|village|ward|"
    r"municipality|corporation|cantonment|panchayat|lgd)$"
)

NCO_CODE_HEADER = "NCO 2015 codes"
NCO_DEF_HEADER = "NCO definition"
LGD_CODE_HEADER = "LGD codes"
LGD_DEF_HEADER = "LGD definition"
GENERIC_CODE_HEADER = "Code"
GENERIC_DEF_HEADER = "Definition"


def _normalize_classif_col_key(name: str) -> str:
    """Collapse spaces/underscores so Marriage Act ↔ Marriage_Act."""
    return re.sub(r"[\s_\-./]+", "", str(name or "").lower())


def _is_occupation_column(name: str) -> bool:
    raw = str(name or "")
    if re.search(r"occupat", raw, re.IGNORECASE):
        return True
    tokens = [t for t in re.split(r"[^a-z]+", raw.lower()) if t]
    if "job" not in tokens and "jobs" not in tokens:
        return False
    return not any(t in _OCCUPATION_ID_TOKENS for t in tokens)


def _is_lgd_column(name: str) -> bool:
    raw = str(name or "").strip()
    if not raw:
        return False
    if _is_occupation_column(raw):
        return False
    if re.search(r"lgd", raw, re.IGNORECASE):
        return True
    underscored = re.sub(r"\s+", "_", raw)
    if not _LGD_NAME_RE.search(raw) and not _LGD_NAME_RE.search(underscored):
        return False
    tokens = [t for t in re.split(r"[^a-z0-9]+", raw.lower()) if t]
    if len(tokens) <= 2 and any(t in _LGD_ID_TOKENS for t in tokens):
        geo = any(
            _LGD_GEO_TOKEN_RE.match(t) or t in {"local", "body", "bodies"}
            for t in tokens
        )
        if geo and any(t in _LGD_ID_TOKENS for t in tokens):
            return False
    return True


# Integrated standards: (predicate, code_header, def_header). Order matters —
# first match wins. Future standards (e.g. NIC) add one entry here.
STANDARD_COLUMN_HEADERS: tuple[tuple[Any, str, str], ...] = (
    (_is_occupation_column, NCO_CODE_HEADER, NCO_DEF_HEADER),
    (_is_lgd_column, LGD_CODE_HEADER, LGD_DEF_HEADER),
)


def _standard_headers_for(col: str) -> Optional[tuple[str, str]]:
    for predicate, code_hdr, def_hdr in STANDARD_COLUMN_HEADERS:
        if predicate(col):
            return code_hdr, def_hdr
    return None


def _is_standard_column(col: str) -> bool:
    return _standard_headers_for(col) is not None


def _generic_bracket_headers(col: str) -> tuple[str, str]:
    leaf = str(col or "").strip() or "column"
    return f"{GENERIC_CODE_HEADER} ({leaf})", f"{GENERIC_DEF_HEADER} ({leaf})"


def _unique_header(base: str, taken: set[str]) -> str:
    if base not in taken:
        return base
    n = 2
    while f"{base} ({n})" in taken:
        n += 1
    return f"{base} ({n})"


def _header_matches_preferred(name: str, preferred: str) -> bool:
    if name == preferred:
        return True
    return bool(re.fullmatch(re.escape(preferred) + r" \(\d+\)", name))


def _lookups_by_norm(
    classifications: dict,
) -> dict[str, dict[str, tuple[str, str]]]:
    raw_lookups = _lookup_maps(classifications)
    out: dict[str, dict[str, tuple[str, str]]] = {}
    for name, mapping in raw_lookups.items():
        nk = _normalize_classif_col_key(name)
        if nk and nk not in out:
            out[nk] = mapping
    return out


def _classified_table_cols(
    columns: list[str],
    lookups_by_norm: dict[str, dict[str, tuple[str, str]]],
) -> list[str]:
    """Table leaf names that have a filled classification lookup."""
    out: list[str] = []
    for col in columns:
        if lookups_by_norm.get(_normalize_classif_col_key(col)):
            out.append(col)
    return out


def _snapped_headers_for(col: str, classifications: dict | None) -> tuple[str, str] | None:
    """Use Confirm-time snapped headers when present (Phase 6)."""
    if not isinstance(classifications, dict):
        return None
    raw = classifications.get(col)
    if raw is None:
        # Try case-insensitive / normalized key match.
        target = _normalize_classif_col_key(col)
        for name, val in classifications.items():
            if _normalize_classif_col_key(str(name)) == target:
                raw = val
                break
    if not isinstance(raw, dict):
        return None
    hc = raw.get("confirmedHeaderCode")
    hd = raw.get("confirmedHeaderDefinition")
    if hc and hd:
        return str(hc), str(hd)
    return None


def _preferred_pair_bases(
    col: str,
    *,
    bracket_generics: bool = True,
    classifications: dict | None = None,
) -> tuple[str, str]:
    """Preferred Code/Definition header bases before uniquify.

    Prefer snapped confirmed headers (no NCO special-case in export). Else
    integrated standards keep branded LGD/NCO headers. Manual / Fill-with-AI
    columns always use ``Code ({leaf})`` / ``Definition ({leaf})``.
    """
    snapped = _snapped_headers_for(col, classifications)
    if snapped:
        return snapped
    std = _standard_headers_for(col)
    if std:
        return std
    return _generic_bracket_headers(col)


def _pair_already_present(
    col: str,
    columns: list[str],
    code_base: str,
    def_base: str,
) -> bool:
    """True when this column's enrichment pair is already in the grid.

    Matches preferred bases (incl. ``Code (2)`` variants), legacy mid-table
    inserts, and ``{col} Code`` synonyms — not an unrelated pair for another
    classified column.
    """
    try:
        i = columns.index(col)
    except ValueError:
        return False

    synonyms = {
        (code_base, def_base),
        (f"{col} Code", f"{col} Definition"),
        (f"{col}_Code", f"{col}_Definition"),
        _generic_bracket_headers(col),
    }
    std = _standard_headers_for(col)
    if std:
        synonyms.add(std)
        synonyms.add((std[0], GENERIC_DEF_HEADER))

    def _matches_pair(left: str, right: str) -> bool:
        if (left, right) in synonyms:
            return True
        if _header_matches_preferred(left, code_base) and _header_matches_preferred(
            right, def_base
        ):
            return True
        return False

    if i + 2 < len(columns) and _matches_pair(columns[i + 1], columns[i + 2]):
        return True

    for j in range(len(columns) - 1):
        if _matches_pair(columns[j], columns[j + 1]):
            return True
    return False


def append_code_definition_columns(
    columns: list[str],
    rows: list[dict],
    classifications: dict,
) -> tuple[list[str], list[dict]]:
    """Append Code / Definition pairs at the end for classified columns.

    Original column order is preserved. Values are filled by matching each
    row's source cell against the classification code list (case-insensitive).
    Classification keys match leaf names after normalizing spaces/underscores.
    Headers: branded LGD/NCO for integrated standards; otherwise
    ``Code ({col})`` / ``Definition ({col})`` for manual / Fill-with-AI columns.
    """
    lookups_by_norm = _lookups_by_norm(classifications)
    if not lookups_by_norm or not columns:
        return columns, rows

    classified = _classified_table_cols(columns, lookups_by_norm)
    if not classified:
        return columns, rows

    enrich_cols: list[str] = []
    planned: dict[str, tuple[str, str]] = {}
    taken = set(columns)
    # Collect preferred bases then uniquify across columns (same-standard collision).
    preferred_pairs: list[tuple[str, str, str]] = []
    for col in classified:
        code_base, def_base = _preferred_pair_bases(col, classifications=classifications)
        preferred_pairs.append((col, code_base, def_base))
    try:
        from app.services.classification.provenance import uniquify_headers

        preferred_pairs = uniquify_headers(preferred_pairs)
    except Exception:
        pass
    for col, code_base, def_base in preferred_pairs:
        if _pair_already_present(col, columns, code_base, def_base):
            continue
        code_name = _unique_header(code_base, taken)
        def_name = _unique_header(def_base, taken | {code_name})
        enrich_cols.append(col)
        planned[col] = (code_name, def_name)
        taken.add(code_name)
        taken.add(def_name)
    if not enrich_cols:
        return columns, rows

    new_columns = list(columns)
    for col in enrich_cols:
        code_name, def_name = planned[col]
        new_columns.append(code_name)
        new_columns.append(def_name)

    new_rows: list[dict] = []
    for row in rows:
        out = dict(row)
        for col in enrich_cols:
            code_name, def_name = planned[col]
            mapping = lookups_by_norm[_normalize_classif_col_key(col)]
            code, definition = mapping.get(_norm_key(row.get(col)), ("", ""))
            out[code_name] = code
            out[def_name] = definition
        new_rows.append(out)
    return new_columns, new_rows


def _district_codes_from_classifications(classifications: dict) -> list:
    """District code list; match key via normalize (District ↔ district)."""
    if not isinstance(classifications, dict):
        return []
    want = _normalize_classif_col_key(_TITLE_PLACE_COLUMN)
    for name, codes in classifications.items():
        if _normalize_classif_col_key(str(name)) != want:
            continue
        if isinstance(codes, list):
            return codes
        return list(codes or [])
    return []


def _district_value_labels(classifications: dict) -> dict[str, str]:
    """normalized value → steward display value for filled District codes."""
    out: dict[str, str] = {}
    raw = _district_codes_from_classifications(classifications)
    for entry in _normalize_classification_values(raw):
        value = str(entry.get("value") or "").strip()
        code = str(entry.get("code") or "").strip()
        definition = str(entry.get("definition") or "").strip()
        if not value or (not code and not definition):
            continue
        key = _norm_key(value)
        if key and key not in out:
            out[key] = value
    return out


def _place_from_text(raw: Any) -> Optional[str]:
    """Extract a place label from a title/geography string (no classification required)."""
    place = _candidate_from_title(str(raw or ""))
    if place:
        return place
    text = str(raw or "").strip()
    if not text:
        return None
    # Per-district folders are often titled just "West" / "Central".
    if is_delhi_area_short_form(text):
        return text
    folded = _norm_key(text)
    # "West — Marriage …" (place first)
    for sep in (" — ", " – ", " - ", "—", "–"):
        if sep in text:
            head = text.split(sep, 1)[0].strip()
            if head and is_delhi_area_short_form(head):
                return head
    if folded and is_delhi_area_short_form(folded):
        return text.strip()
    return None


def resolve_export_title_place(
    table_title: Any,
    group: Optional[dict],
    classifications: dict,
) -> Optional[str]:
    """Pick District label for export inject (canonical steward value when known).

    Only resolves when classifications already have filled District codes
    (Suggest LGD / Save). Order: dataset title → group title → geography →
    single filled District entry. Multiple District values require a
    title/geography match — no guessing and no live LGD lookup.
    """
    labels = _district_value_labels(classifications)
    if not labels:
        return None

    def _match_place(raw: Any) -> Optional[str]:
        place = _place_from_text(raw)
        if place and _norm_key(place) in labels:
            return labels[_norm_key(place)]
        folded = _norm_key(raw)
        if folded in labels:
            return labels[folded]
        # Group folders: "West — Marriage …" leading label vs steward list.
        if folded:
            for key, display in labels.items():
                if not folded.startswith(key):
                    continue
                if len(folded) == len(key):
                    return display
                nxt = folded[len(key)]
                if nxt in " \t—–-,|/":
                    return display
        return None

    found = _match_place(table_title)
    if found:
        return found

    group = group or {}
    for text in (group.get("title"), group.get("geography")):
        found = _match_place(text)
        if found:
            return found

    if len(labels) == 1:
        return next(iter(labels.values()))
    return None


def inject_title_place_column(
    columns: list[str],
    rows: list[dict],
    classifications: dict,
    title: Any,
    group: Optional[dict] = None,
) -> tuple[list[str], list[dict], dict]:
    """Project a title-derived District leaf when steward District LGD is saved.

    Returns ``(columns, rows, classifications)`` unchanged when codes were never
    filled in Classify — download does not invent LGD codes.
    """
    cls = classifications or {}
    if any(str(c or "").strip().lower() == "district" for c in (columns or [])):
        return columns, rows, cls
    place = resolve_export_title_place(title, group, cls)
    if not place:
        return columns, rows, cls
    labels = _district_value_labels(cls)
    key = _norm_key(place)
    if key not in labels:
        return columns, rows, cls
    display = labels[key]
    new_columns = list(columns or []) + [_TITLE_PLACE_COLUMN]
    new_rows: list[dict] = []
    for row in rows or []:
        out = dict(row)
        out[_TITLE_PLACE_COLUMN] = display
        new_rows.append(out)
    return new_columns, new_rows, cls


def _leaf_names_from_schema_columns(columns: list) -> list[str]:
    names: list[str] = []
    for i, col in enumerate(columns or []):
        if isinstance(col, str):
            names.append(col or f"column_{i + 1}")
        elif isinstance(col, dict):
            names.append(str(col.get("name") or f"column_{i + 1}"))
        else:
            names.append(f"column_{i + 1}")
    return names


def _schema_column_objects(schema: Any) -> list[dict]:
    """Normalize columns_schema JSON into ordered column dicts with header_path."""
    parsed = _parse_json(schema, {})
    if isinstance(parsed, list):
        cols = parsed
        raw_header_rows = None
    elif isinstance(parsed, dict):
        cols = parsed.get("columns") or []
        raw_header_rows = parsed.get("raw_header_rows")
    else:
        return []
    out: list[dict] = []
    for i, col in enumerate(cols):
        if isinstance(col, str):
            name = col or f"column_{i + 1}"
            out.append({"name": name, "header_path": [name], "header_group": None})
            continue
        if not isinstance(col, dict):
            name = f"column_{i + 1}"
            out.append({"name": name, "header_path": [name], "header_group": None})
            continue
        name = str(col.get("name") or f"column_{i + 1}")
        path = col.get("header_path")
        if isinstance(path, (list, tuple)) and path:
            header_path = [str(p).strip() for p in path if str(p).strip()] or [name]
        else:
            header_path = [name]
        group = col.get("header_group")
        out.append({
            "name": name,
            "header_path": header_path,
            "header_group": str(group).strip() if group else None,
        })
    # Prefer stored header_path; if paths are leaf-only but raw_header_rows exist,
    # rebuild paths (same as publish-time build_columns_schema).
    if raw_header_rows and out:
        from app.services.ingestion.wizard.table_export import _paths_from_raw_header_rows

        names = _leaf_names_from_schema_columns(out)
        from_raw = _paths_from_raw_header_rows(raw_header_rows, names)
        if from_raw is not None:
            for i, path in enumerate(from_raw):
                if i < len(out):
                    out[i]["header_path"] = path
                    if len(path) >= 2 and not out[i].get("header_group"):
                        out[i]["header_group"] = path[0]
    return out


def _rows_from_dataset(conn, dataset_id: str) -> list[dict]:
    with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
        cur.execute("""
            SELECT row_data
            FROM dataset_rows
            WHERE dataset_id = %s
            ORDER BY row_index ASC NULLS LAST, id ASC
        """, (dataset_id,))
        raw_rows = [r["row_data"] for r in cur.fetchall()]

    rows: list[dict] = []
    for raw in raw_rows:
        data = _parse_json(raw, {})
        if not isinstance(data, dict):
            data = {"value": data}
        rows.append(data)
    return rows


def _columns_from_row_key_walk(rows: list[dict]) -> list[str]:
    """Legacy fallback when columns_schema was never persisted."""
    columns: list[str] = []
    seen: set[str] = set()
    for data in rows:
        for k in data.keys():
            if k not in seen:
                seen.add(k)
                columns.append(str(k))
    return columns


def _try_read_source_excel_bytes(source_excel: Optional[str]) -> Optional[bytes]:
    """Best-effort load of publish-time source_excel for legacy downloads."""
    url = (source_excel or "").strip()
    if not url:
        return None
    try:
        from urllib.parse import unquote, urlparse
        from pathlib import Path

        if url.startswith("file://"):
            parsed = urlparse(url)
            path = Path(unquote(parsed.path))
            # Windows: file:///C:/... → path may start with /
            if path.as_posix().startswith("/") and len(path.parts) > 1 and path.parts[0] == "/":
                # Keep as-is on POSIX; on Windows Path(" /C:/...") needs strip
                if len(str(path)) > 2 and str(path)[2] == ":":
                    path = Path(str(path)[1:])
            if path.is_file():
                return path.read_bytes()
        if url.startswith("gs://"):
            from google.cloud import storage as gcs

            # gs://bucket/key
            rest = url[5:]
            bucket_name, _, key = rest.partition("/")
            if not bucket_name or not key:
                return None
            client = gcs.Client()
            return client.bucket(bucket_name).blob(key).download_as_bytes()
        # Relative object key under local store
        if not url.startswith("http"):
            from app.storage.local import LocalFileStore

            path = LocalFileStore().resolve_path(url)
            if path.is_file():
                return path.read_bytes()
    except Exception:
        return None
    return None


def _table_from_source_excel_bytes(
    xlsx_bytes: bytes,
    *,
    title: str,
    table_id: str,
    dataset_id: str,
) -> Optional[dict]:
    """Rebuild a Preview-like table dict from a published source workbook."""
    try:
        import openpyxl
        from io import BytesIO

        wb = openpyxl.load_workbook(BytesIO(xlsx_bytes), data_only=True)
        ws = wb.active
        if ws.max_row is None or ws.max_column is None or ws.max_column < 1:
            return None
        # Treat first row as flat headers when we cannot recover merges easily;
        # prefer using columns_schema when available. This path is legacy only.
        headers = []
        for c in range(1, ws.max_column + 1):
            val = ws.cell(1, c).value
            headers.append(str(val).strip() if val is not None else f"column_{c}")
        rows: list[dict] = []
        for r in range(2, (ws.max_row or 1) + 1):
            row = {}
            empty = True
            for c, name in enumerate(headers, start=1):
                v = ws.cell(r, c).value
                if v is not None and str(v).strip() != "":
                    empty = False
                row[name] = v
            if not empty:
                rows.append(row)
        return {
            "title": title,
            "table_id": table_id,
            "id": dataset_id,
            "columns": [{"name": h, "header_path": [h]} for h in headers],
            "rows": rows,
        }
    except Exception:
        return None


def _dataset_export_table(conn, ds: dict) -> dict:
    """Build the Preview-faithful table dict for one published dataset.

    Prefer ``columns_schema`` (ordered + header_path). Fall back to source_excel
    then JSONB key-walk for older publishes.
    """
    dataset_id = str(ds["dataset_id"])
    title = ds.get("title") or dataset_id
    table_id = ds.get("table_id") or dataset_id
    rows = _rows_from_dataset(conn, dataset_id)

    schema_cols = _schema_column_objects(ds.get("columns_schema"))
    if schema_cols:
        leaf_names = _leaf_names_from_schema_columns(schema_cols)
        # Ensure every leaf appears even if some rows omit keys
        return {
            "title": title,
            "table_id": table_id,
            "id": dataset_id,
            "columns": schema_cols,
            "rows": rows,
            "_leaf_names": leaf_names,
        }

    xlsx = _try_read_source_excel_bytes(ds.get("source_excel"))
    if xlsx:
        rebuilt = _table_from_source_excel_bytes(
            xlsx, title=title, table_id=table_id, dataset_id=dataset_id,
        )
        if rebuilt and rebuilt.get("columns"):
            rebuilt["_leaf_names"] = _leaf_names_from_schema_columns(rebuilt["columns"])
            if not rebuilt.get("rows") and rows:
                rebuilt["rows"] = rows
            return rebuilt

    leaf_names = _columns_from_row_key_walk(rows)
    return {
        "title": title,
        "table_id": table_id,
        "id": dataset_id,
        "columns": [{"name": n, "header_path": [n]} for n in leaf_names],
        "rows": rows,
        "_leaf_names": leaf_names,
    }


def _columns_and_rows_from_dataset(conn, dataset_id: str) -> tuple[list[str], list[dict]]:
    """Legacy helper: leaf names + rows (tests / callers that need flat names)."""
    rows = _rows_from_dataset(conn, dataset_id)
    with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
        cur.execute(
            "SELECT columns_schema, source_excel, title, table_id FROM datasets WHERE dataset_id = %s",
            (dataset_id,),
        )
        ds = cur.fetchone() or {}
    table = _dataset_export_table(
        conn,
        {
            "dataset_id": dataset_id,
            "columns_schema": ds.get("columns_schema"),
            "source_excel": ds.get("source_excel"),
            "title": ds.get("title"),
            "table_id": ds.get("table_id"),
        },
    )
    return list(table.get("_leaf_names") or _leaf_names_from_schema_columns(table.get("columns") or [])), rows


def _classification_list_filled(codes: Any) -> bool:
    """True when any entry has a non-empty code or definition."""
    for entry in _normalize_classification_values(codes):
        if str(entry.get("code") or "").strip() or str(entry.get("definition") or "").strip():
            return True
    return False


def _merge_classifications(primary: dict, fallback: dict) -> dict:
    """Merge dataset + group classification maps for export.

    Same dimension under ``Marriage Act`` / ``Marriage_Act`` is one key
    (normalized). Prefer a list that has filled codes/definitions; when both
    are filled, prefer the dataset (primary). Empty seed lists on the dataset
    must not wipe steward-filled group lists.
    """
    # norm_key → (display_name, codes)
    by_norm: dict[str, tuple[str, Any]] = {}

    def _consider(name: Any, codes: Any, *, prefer_if_tied: bool) -> None:
        if not name or not codes:
            return
        nk = _normalize_classif_col_key(str(name))
        if not nk:
            return
        filled = _classification_list_filled(codes)
        if nk not in by_norm:
            by_norm[nk] = (str(name), codes)
            return
        prev_name, prev_codes = by_norm[nk]
        prev_filled = _classification_list_filled(prev_codes)
        if filled and not prev_filled:
            by_norm[nk] = (str(name), codes)
        elif filled and prev_filled and prefer_if_tied:
            by_norm[nk] = (str(name), codes)
        elif not filled and not prev_filled and prefer_if_tied:
            by_norm[nk] = (str(name), codes)
        else:
            # Keep previous (typically group filled, or earlier display name).
            _ = prev_name

    # Group / fallback first, then dataset / primary (wins when both filled).
    for name, codes in (fallback or {}).items():
        _consider(name, codes, prefer_if_tied=False)
    for name, codes in (primary or {}).items():
        _consider(name, codes, prefer_if_tied=True)

    return {display: codes for display, codes in by_norm.values()}


def _union_filled_dataset_classifications(datasets: list[dict]) -> dict:
    """Merge classifications from every dataset in a folder group (filled wins)."""
    merged: dict = {}
    for ds in datasets or []:
        ds_cls = _parse_json(ds.get("classifications"), {})
        if not isinstance(ds_cls, dict) or not ds_cls:
            continue
        merged = _merge_classifications(ds_cls, merged)
    return merged


def _load_group_and_datasets(conn, metadata_id: str) -> Optional[tuple[dict, list[dict]]]:
    """Load one metadata group and its linked datasets (with table_ids fallback)."""
    mid = (metadata_id or "").strip()
    if not mid:
        return None

    with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
        cur.execute("""
            SELECT metadata_id, title, description, product, category, geography,
                   frequency, time_period, data_source, last_updated_date,
                   future_release, key_statistics, remarks, sector, theme,
                   classifications, nmds_concepts, table_ids
            FROM metadata_groups
            WHERE metadata_id = %s
        """, (mid,))
        group = cur.fetchone()
        if not group:
            return None
        group = dict(group)
        cur.execute("""
            SELECT dataset_id, title, table_id, classifications,
                   columns_schema, source_excel
            FROM datasets
            WHERE metadata_id = %s
            ORDER BY title ASC NULLS LAST, dataset_id ASC
        """, (mid,))
        datasets = [dict(r) for r in cur.fetchall()]
        # Fallback: older rows may list table_ids on the group but miss metadata_id
        # on some datasets — still include every id from the release inventory.
        linked_ids = {str(d["dataset_id"]) for d in datasets}
        raw_ids = group.get("table_ids") or []
        if isinstance(raw_ids, str):
            try:
                raw_ids = json.loads(raw_ids)
            except json.JSONDecodeError:
                raw_ids = []
        missing = [
            str(i).strip()
            for i in (raw_ids or [])
            if str(i).strip() and str(i).strip() not in linked_ids
        ]
        if missing:
            cur.execute("""
                SELECT dataset_id, title, table_id, classifications,
                       columns_schema, source_excel
                FROM datasets
                WHERE dataset_id = ANY(%s)
                ORDER BY title ASC NULLS LAST, dataset_id ASC
            """, (missing,))
            for row in cur.fetchall():
                d = dict(row)
                if str(d["dataset_id"]) not in linked_ids:
                    datasets.append(d)
                    linked_ids.add(str(d["dataset_id"]))

    seen_ds: set[str] = set()
    unique_datasets: list[dict] = []
    for d in datasets:
        did = str(d.get("dataset_id") or "")
        if not did or did in seen_ds:
            continue
        seen_ds.add(did)
        unique_datasets.append(d)
    return group, unique_datasets


def _write_group_tables_to_zip(
    zf: zipfile.ZipFile,
    conn,
    group: dict,
    datasets: list[dict],
    *,
    path_prefix: str,
    used_names: set[str],
) -> None:
    """Append one group's enriched table workbooks into an open ZIP."""
    group_cls = _parse_json(group.get("classifications"), {})
    if not isinstance(group_cls, dict):
        group_cls = {}
    # Sibling datasets may hold filled District / AI lists the group JSON lacks —
    # union once so every table in the folder can inject LGD + Code/Definition.
    group_export_cls = _merge_classifications(
        _union_filled_dataset_classifications(datasets),
        group_cls,
    )
    metadata_pairs = _metadata_pairs_from_group(group)
    nmds_pairs = _nmds_pairs_from_raw(group.get("nmds_concepts"))
    prefix = path_prefix or ""

    for ds in datasets:
        base = _dataset_export_table(conn, ds)
        leaf_names = list(
            base.pop("_leaf_names", None)
            or _leaf_names_from_schema_columns(base.get("columns") or [])
        )
        rows = list(base.get("rows") or [])
        ds_cls = _parse_json(ds.get("classifications"), {})
        if not isinstance(ds_cls, dict):
            ds_cls = {}
        classifications = _merge_classifications(ds_cls, group_export_cls)
        # Capture length before title-place inject so District + LGD cols append
        # to export_columns (base schema has no synthetic District leaf).
        orig_leaf_count = len(leaf_names)
        table_title = base.get("title") or ds.get("title") or ""
        leaf_names, rows, classifications = inject_title_place_column(
            leaf_names, rows, classifications, table_title, group=group,
        )
        new_leaf_names, rows = append_code_definition_columns(
            leaf_names, rows, classifications,
        )
        # Keep base column objects (with header_path) for multi-level headers;
        # append enrichment as single-level columns on the right.
        export_columns = list(base.get("columns") or [])
        for name in new_leaf_names[orig_leaf_count:]:
            export_columns.append({"name": name, "header_path": [name]})
        table = {
            "title": base.get("title") or ds["dataset_id"],
            "table_id": base.get("table_id") or ds["dataset_id"],
            "id": ds["dataset_id"],
            "columns": export_columns,
            "rows": rows,
            # Do not pass raw_header_rows once enrichment columns exist —
            # header_path on column objects drives merges for the full width.
        }
        stem = safe_zip_entry_stem(table, fallback=ds["dataset_id"])
        name = stem
        n = 2
        while f"{prefix}{name}.xlsx".lower() in used_names:
            name = f"{stem[:36]}_{n}"
            n += 1
        arc = f"{prefix}{name}.xlsx"
        used_names.add(arc.lower())
        zf.writestr(
            arc,
            table_to_excel_bytes(
                table,
                metadata_pairs=metadata_pairs,
                nmds_pairs=nmds_pairs,
            ),
        )


def build_groups_download_zip(conn, metadata_ids: list[str]) -> Optional[tuple[bytes, str]]:
    """ZIP every enriched table across one or more published metadata groups.

    Multiple groups → `{group_stem}/{table}.xlsx`. One group → flat `{table}.xlsx`.
    """
    ids: list[str] = []
    seen: set[str] = set()
    for raw in metadata_ids or []:
        mid = str(raw or "").strip()
        if mid and mid not in seen:
            seen.add(mid)
            ids.append(mid)
    if not ids:
        return None

    loaded: list[tuple[str, dict, list[dict]]] = []
    for mid in ids:
        pair = _load_group_and_datasets(conn, mid)
        if pair:
            loaded.append((mid, pair[0], pair[1]))
    if not loaded:
        return None

    nest = len(loaded) > 1
    buf = BytesIO()
    used_names: set[str] = set()
    used_prefixes: set[str] = set()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for mid, group, datasets in loaded:
            prefix = ""
            if nest:
                gstem = safe_zip_download_stem(
                    (group.get("title") or mid).strip() or mid,
                    mid,
                )
                folder = gstem
                n = 2
                while folder.lower() in used_prefixes:
                    folder = f"{gstem[:36]}_{n}"
                    n += 1
                used_prefixes.add(folder.lower())
                prefix = f"{folder}/"
            _write_group_tables_to_zip(
                zf, conn, group, datasets, path_prefix=prefix, used_names=used_names
            )

    first_mid, first_group, _ = loaded[0]
    title = (first_group.get("title") or first_mid).strip() or first_mid
    zip_stem = safe_zip_download_stem(title, first_mid)
    suffix = "_all_tables.zip" if nest else "_tables.zip"
    return buf.getvalue(), f"{zip_stem}{suffix}"


def build_group_download_zip(conn, metadata_id: str) -> Optional[tuple[bytes, str]]:
    """Return (zip_bytes, filename) — only enriched tables for one group."""
    return build_groups_download_zip(conn, [metadata_id])
