"""Classification standards stored in Postgres (uploads + bundled NCO 2015).

Matching still reads the active working set from ``nco_2015_codes`` (unchanged
suggestion logic). Selecting a standard replaces that table from the stored
rows so Classify uses the steward's chosen standard.

Bundled ``NCO 2015`` is auto-registered from backend data when present, so it
appears in Settings already configured without a manual upload.
"""
from __future__ import annotations

import csv
import io
import os
import re

import psycopg2.extras

# Same columns as the NCO 2015 template (see backend/data/*.example).
REQUIRED_COLUMNS = ("NCO_2015_Code", "Occupation_Title")
OPTIONAL_COLUMNS = (
    "Division_Code",
    "Division_Title",
    "SubDivision_Code",
    "SubDivision_Title",
    "Group_Code",
    "Group_Title",
    "Family_Code",
    "Family_Title",
    "QP_NOS_Reference",
)

BUNDLED_NCO_STANDARD_NAME = "NCO 2015"
# this file: app/services/standards/ → backend/
_BACKEND_DIR = os.path.dirname(
    os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
)
_DEFAULT_CSV_CANDIDATES = (
    os.path.join(_BACKEND_DIR, "data", "nco_2015_concordance.csv"),
    # Repo-root copy when running from a monorepo checkout (optional).
    os.path.join(os.path.dirname(_BACKEND_DIR), "nco_2015_concordance.csv"),
)


def _clear_matching_cache():
    try:
        from app.services.classification import nco_matching as _nco

        _nco.clear_codes_cache()
    except Exception:
        pass


def parse_concordance_csv(content: bytes | str) -> list[tuple]:
    """Parse a classification CSV into insert tuples for nco_2015_codes shape.

    Raises ValueError with a steward-facing message on bad input.
    """
    if isinstance(content, bytes):
        text = content.decode("utf-8-sig")
    else:
        text = content.lstrip("\ufeff")
    reader = csv.DictReader(io.StringIO(text))
    if not reader.fieldnames:
        raise ValueError("CSV has no header row")
    fields = {(f or "").strip() for f in reader.fieldnames}
    missing = [c for c in REQUIRED_COLUMNS if c not in fields]
    if missing:
        raise ValueError(
            "CSV is missing required columns: "
            + ", ".join(missing)
            + ". Expected the NCO layout "
            "(NCO_2015_Code, Occupation_Title, Division_*, SubDivision_*, …)."
        )
    rows = []
    for r in reader:
        code = (r.get("NCO_2015_Code") or "").strip()
        title = (r.get("Occupation_Title") or "").strip()
        if not code or not title:
            continue
        rows.append((
            code,
            title,
            (r.get("Division_Code") or "").strip(),
            (r.get("Division_Title") or "").strip(),
            (r.get("SubDivision_Code") or "").strip(),
            (r.get("SubDivision_Title") or "").strip(),
            (r.get("Group_Code") or "").strip(),
            (r.get("Group_Title") or "").strip(),
            (r.get("Family_Code") or "").strip(),
            (r.get("Family_Title") or "").strip(),
            (r.get("QP_NOS_Reference") or "").strip(),
        ))
    if not rows:
        raise ValueError("CSV has no usable occupation rows (need NCO_2015_Code and Occupation_Title)")
    return rows


def _slugify_name(name: str) -> str:
    s = re.sub(r"\s+", " ", (name or "").strip())
    return s


def list_standards(conn) -> list[dict]:
    with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
        # Prefer Phase 2 columns; fall back if migration not yet applied.
        try:
            cur.execute(
                """
                SELECT id, name, description, original_filename, row_count,
                       is_selected, uploaded_by, created_at,
                       header_code, header_definition, current_version,
                       content_hash, assignment, taxonomy_spec
                  FROM classification_standards
                 ORDER BY created_at DESC, id DESC
                """
            )
        except Exception:
            try:
                conn.rollback()
            except Exception:
                pass
            cur.execute(
                """
                SELECT id, name, description, original_filename, row_count,
                       is_selected, uploaded_by, created_at
                  FROM classification_standards
                 ORDER BY created_at DESC, id DESC
                """
            )
        out = []
        for row in cur.fetchall():
            d = dict(row)
            if d.get("created_at") is not None:
                d["created_at"] = d["created_at"].isoformat()
            if "taxonomy_spec" in d and d["taxonomy_spec"] is not None and not isinstance(
                d["taxonomy_spec"], (dict, list)
            ):
                try:
                    import json as _json

                    d["taxonomy_spec"] = _json.loads(d["taxonomy_spec"])
                except Exception:
                    pass
            out.append(d)
        return out


def _reload_active_into_nco_table(conn, standard_id: int) -> int:
    """Replace nco_2015_codes with rows for the given standard (matching source of truth)."""
    with conn.cursor() as cur:
        cur.execute("DELETE FROM nco_2015_codes")
        cur.execute(
            """
            INSERT INTO nco_2015_codes (
                nco_code, occupation_title,
                division_code, division_title,
                subdivision_code, subdivision_title,
                group_code, group_title,
                family_code, family_title,
                qp_nos_reference
            )
            SELECT nco_code, occupation_title,
                   division_code, division_title,
                   subdivision_code, subdivision_title,
                   group_code, group_title,
                   family_code, family_title,
                   qp_nos_reference
              FROM classification_standard_codes
             WHERE standard_id = %s
            ON CONFLICT (nco_code) DO NOTHING
            """,
            (standard_id,),
        )
        cur.execute("SELECT COUNT(*) FROM nco_2015_codes")
        count = cur.fetchone()[0]
    _clear_matching_cache()
    return count


def _has_header_columns(conn) -> bool:
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT 1 FROM information_schema.columns
             WHERE table_name = 'classification_standards'
               AND column_name = 'header_code'
            """
        )
        return cur.fetchone() is not None


def create_standard(
    conn,
    *,
    name: str,
    csv_bytes: bytes,
    original_filename: str | None = None,
    description: str | None = None,
    uploaded_by: str | None = None,
    select: bool = True,
) -> dict:
    display_name = _slugify_name(name)
    if not display_name:
        raise ValueError("Name is required")
    rows = parse_concordance_csv(csv_bytes)
    phase2 = _has_header_columns(conn)

    from app.services.classification.taxonomy_spec import (
        default_headers_for_name,
        nco_2015_spec,
    )

    header_code, header_definition = default_headers_for_name(display_name)

    with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
        cur.execute(
            "SELECT id FROM classification_standards WHERE lower(name) = lower(%s)",
            (display_name,),
        )
        if cur.fetchone():
            raise ValueError(f'A classification standard named "{display_name}" already exists')

        if select:
            cur.execute("UPDATE classification_standards SET is_selected = FALSE")

        if phase2:
            cur.execute(
                """
                INSERT INTO classification_standards (
                    name, description, original_filename, row_count,
                    is_selected, uploaded_by,
                    header_code, header_definition, current_version, assignment
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, 1, 'steward_confirm_only')
                RETURNING id, name, description, original_filename, row_count,
                          is_selected, uploaded_by, created_at,
                          header_code, header_definition, current_version
                """,
                (
                    display_name,
                    (description or "").strip() or None,
                    (original_filename or "").strip() or None,
                    len(rows),
                    bool(select),
                    uploaded_by,
                    header_code,
                    header_definition,
                ),
            )
        else:
            cur.execute(
                """
                INSERT INTO classification_standards (
                    name, description, original_filename, row_count,
                    is_selected, uploaded_by
                ) VALUES (%s, %s, %s, %s, %s, %s)
                RETURNING id, name, description, original_filename, row_count,
                          is_selected, uploaded_by, created_at
                """,
                (
                    display_name,
                    (description or "").strip() or None,
                    (original_filename or "").strip() or None,
                    len(rows),
                    bool(select),
                    uploaded_by,
                ),
            )
        standard = dict(cur.fetchone())
        standard_id = standard["id"]

        psycopg2.extras.execute_values(
            cur,
            """
            INSERT INTO classification_standard_codes (
                standard_id, nco_code, occupation_title,
                division_code, division_title,
                subdivision_code, subdivision_title,
                group_code, group_title,
                family_code, family_title,
                qp_nos_reference
            ) VALUES %s
            """,
            [(standard_id, *row) for row in rows],
            page_size=500,
        )

    # Phase 2 dual-write into immutable version tables (no-op if migration absent).
    if phase2:
        from app.services.classification.taxonomy_versions import (
            dual_write_version,
            ensure_version_tables_exist,
            rows_from_tuples,
        )

        if ensure_version_tables_exist(conn):
            dual_write_version(
                conn,
                standard_id=standard_id,
                name=display_name,
                rows=rows_from_tuples(rows),
                version=1,
                spec=nco_2015_spec(),
                header_code=standard.get("header_code") or header_code,
                header_definition=standard.get("header_definition") or header_definition,
            )

    if select:
        _reload_active_into_nco_table(conn, standard_id)
    conn.commit()

    if standard.get("created_at") is not None:
        standard["created_at"] = standard["created_at"].isoformat()
    return standard


def _spec_profile_for(conn, standard_id: int) -> str:
    with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
        try:
            cur.execute(
                "SELECT taxonomy_spec FROM classification_standards WHERE id = %s",
                (standard_id,),
            )
            row = cur.fetchone()
        except Exception:
            try:
                conn.rollback()
            except Exception:
                pass
            return "nco_2015"
    if not row or not row.get("taxonomy_spec"):
        return "nco_2015"
    raw = row["taxonomy_spec"]
    if isinstance(raw, str):
        try:
            import json as _json

            raw = _json.loads(raw)
        except Exception:
            return "nco_2015"
    if isinstance(raw, dict):
        return str(raw.get("profile") or "nco_2015")
    return "nco_2015"


def select_standard(conn, standard_id: int) -> dict:
    with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
        cur.execute(
            "SELECT id, name, row_count FROM classification_standards WHERE id = %s",
            (standard_id,),
        )
        row = cur.fetchone()
        if not row:
            raise ValueError("Classification standard not found")
        cur.execute("UPDATE classification_standards SET is_selected = FALSE")
        cur.execute(
            "UPDATE classification_standards SET is_selected = TRUE WHERE id = %s",
            (standard_id,),
        )
    profile = _spec_profile_for(conn, standard_id)
    loaded = 0
    # Generic standards live in version tables — do not wipe nco_2015_codes.
    if profile in ("nco_2015", "nco"):
        loaded = _reload_active_into_nco_table(conn, standard_id)
    else:
        _clear_matching_cache()
        try:
            from app.services.classification.generic_pipeline import clear_generic_index_cache

            clear_generic_index_cache()
        except Exception:
            pass
    conn.commit()
    return {
        "id": row["id"],
        "name": row["name"],
        "row_count": row["row_count"],
        "loaded": loaded,
        "profile": profile,
    }


def create_generic_standard(
    conn,
    *,
    name: str,
    csv_bytes: bytes,
    mapping: list[dict],
    original_filename: str | None = None,
    description: str | None = None,
    uploaded_by: str | None = None,
    select: bool = True,
) -> dict:
    """Create a convert-spec standard (profile=generic). Does not touch nco_2015_codes."""
    from app.services.classification.taxonomy_flags import generic_taxonomy_enabled
    from app.services.classification.taxonomy_spec import default_headers_for_name
    from app.services.classification.taxonomy_versions import (
        dual_write_generic_nodes,
        ensure_version_tables_exist,
    )
    from app.services.standards.generic_csv import parse_mapped_concordance

    if not generic_taxonomy_enabled():
        raise ValueError("Generic taxonomy upload requires DHARA_GENERIC_TAXONOMY=1")
    if not ensure_version_tables_exist(conn):
        raise ValueError("Run database migrations (010) before uploading generic standards")

    display_name = _slugify_name(name)
    if not display_name:
        raise ValueError("Name is required")
    spec, nodes = parse_mapped_concordance(csv_bytes, mapping)
    header_code, header_definition = default_headers_for_name(display_name)
    leaf_count = sum(1 for n in nodes if n["level_key"] == spec.leaf)

    with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
        cur.execute(
            "SELECT id FROM classification_standards WHERE lower(name) = lower(%s)",
            (display_name,),
        )
        if cur.fetchone():
            raise ValueError(f'A classification standard named "{display_name}" already exists')
        if select:
            cur.execute("UPDATE classification_standards SET is_selected = FALSE")
        cur.execute(
            """
            INSERT INTO classification_standards (
                name, description, original_filename, row_count,
                is_selected, uploaded_by,
                header_code, header_definition, current_version, assignment
            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, 1, 'steward_confirm_only')
            RETURNING id, name, description, original_filename, row_count,
                      is_selected, uploaded_by, created_at,
                      header_code, header_definition, current_version
            """,
            (
                display_name,
                (description or "").strip() or None,
                (original_filename or "").strip() or None,
                leaf_count,
                bool(select),
                uploaded_by,
                header_code,
                header_definition,
            ),
        )
        standard = dict(cur.fetchone())
        standard_id = standard["id"]

    dual_write_generic_nodes(
        conn,
        standard_id=standard_id,
        name=display_name,
        nodes=nodes,
        spec=spec,
        version=1,
        header_code=header_code,
        header_definition=header_definition,
    )
    if select:
        _clear_matching_cache()
        try:
            from app.services.classification.generic_pipeline import clear_generic_index_cache

            clear_generic_index_cache()
        except Exception:
            pass
    conn.commit()
    if standard.get("created_at") is not None:
        standard["created_at"] = standard["created_at"].isoformat()
    standard["taxonomy_spec"] = spec.to_dict()
    standard["profile"] = spec.profile
    standard["node_count"] = len(nodes)
    return standard


def _standard_referenced_in_classifications(conn, standard_id: int) -> bool:
    """True when any metadata_groups/datasets classifications JSON references this id."""
    needle = str(int(standard_id))
    with conn.cursor() as cur:
        for table in ("metadata_groups", "datasets"):
            try:
                cur.execute(
                    f"""
                    SELECT 1 FROM {table}
                     WHERE classifications::text LIKE %s
                     LIMIT 1
                    """,
                    (f'%"confirmedClassificationStandardId": {needle}%',),
                )
                if cur.fetchone():
                    return True
                cur.execute(
                    f"""
                    SELECT 1 FROM {table}
                     WHERE classifications::text LIKE %s
                     LIMIT 1
                    """,
                    (f'%"confirmedClassificationStandardId":{needle}%',),
                )
                if cur.fetchone():
                    return True
            except Exception:
                try:
                    conn.rollback()
                except Exception:
                    pass
                return False
    return False


def delete_standard(conn, standard_id: int) -> dict:
    next_id = None
    was_selected = False
    with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
        cur.execute(
            "SELECT id, name, is_selected FROM classification_standards WHERE id = %s",
            (standard_id,),
        )
        row = cur.fetchone()
        if not row:
            raise ValueError("Classification standard not found")
        if _standard_referenced_in_classifications(conn, standard_id):
            raise ValueError(
                "Cannot delete a classification standard that still has confirmed codes. "
                "Clear those columns first or reassign them."
            )
        was_selected = bool(row["is_selected"])
        cur.execute("DELETE FROM classification_standards WHERE id = %s", (standard_id,))
        if was_selected:
            cur.execute("DELETE FROM nco_2015_codes")
            cur.execute(
                """
                SELECT id FROM classification_standards
                 ORDER BY created_at DESC, id DESC
                 LIMIT 1
                """
            )
            nxt = cur.fetchone()
            if nxt:
                next_id = nxt["id"]
                cur.execute(
                    "UPDATE classification_standards SET is_selected = TRUE WHERE id = %s",
                    (next_id,),
                )
    if next_id is not None:
        _reload_active_into_nco_table(conn, next_id)
    elif was_selected:
        _clear_matching_cache()
    conn.commit()
    return {"deleted": standard_id, "name": row["name"]}


def ensure_selected_loaded(conn) -> int:
    """If a standard is selected but nco_2015_codes is empty, reload it."""
    with conn.cursor() as cur:
        cur.execute("SELECT COUNT(*) FROM nco_2015_codes")
        if cur.fetchone()[0] > 0:
            return 0
        cur.execute(
            "SELECT id FROM classification_standards WHERE is_selected = TRUE LIMIT 1"
        )
        row = cur.fetchone()
        if not row:
            return 0
    count = _reload_active_into_nco_table(conn, row[0])
    conn.commit()
    return count


def resolve_concordance_csv_path(csv_path: str | None = None) -> str | None:
    """Return the first existing bundled NCO data path, or None."""
    candidates = []
    if csv_path:
        candidates.append(csv_path)
    candidates.extend(_DEFAULT_CSV_CANDIDATES)
    for path in candidates:
        if path and os.path.isfile(path):
            return path
    return None


def ensure_bundled_nco_standard(
    conn,
    *,
    csv_path: str | None = None,
    name: str = BUNDLED_NCO_STANDARD_NAME,
) -> dict | None:
    """Auto-register bundled NCO 2015 as a classification standard.

    No-op when the backend data file is missing or a standard with ``name``
    already exists. Selects the new standard only when nothing else is already
    selected.
    """
    path = resolve_concordance_csv_path(csv_path)
    if not path:
        return None

    display_name = _slugify_name(name) or BUNDLED_NCO_STANDARD_NAME
    with conn.cursor() as cur:
        cur.execute(
            "SELECT id FROM classification_standards WHERE lower(name) = lower(%s)",
            (display_name,),
        )
        if cur.fetchone():
            return None
        cur.execute(
            "SELECT COUNT(*) FROM classification_standards WHERE is_selected = TRUE"
        )
        has_selected = cur.fetchone()[0] > 0

    with open(path, "rb") as f:
        raw = f.read()
    if not raw:
        return None

    return create_standard(
        conn,
        name=display_name,
        csv_bytes=raw,
        original_filename=None,
        description="Pre-configured from backend",
        uploaded_by="system",
        select=not has_selected,
    )
