"""Immutable taxonomy versions + dual-write into version tables (Phase 2)."""
from __future__ import annotations

import json
from typing import Any

import psycopg2.extras

from app.services.classification.taxonomy_spec import (
    TaxonomySpec,
    content_hash_for_rows,
    default_headers_for_name,
    nco_2015_spec,
)


def rows_from_tuples(tuples: list[tuple]) -> list[dict[str, Any]]:
    """Map parse_concordance_csv tuples → dicts for hashing / version codes."""
    out = []
    for t in tuples:
        out.append({
            "nco_code": t[0],
            "occupation_title": t[1],
            "division_code": t[2] or "",
            "division_title": t[3] or "",
            "subdivision_code": t[4] or "",
            "subdivision_title": t[5] or "",
            "group_code": t[6] or "",
            "group_title": t[7] or "",
            "family_code": t[8] or "",
            "family_title": t[9] or "",
            "qp_nos_reference": t[10] or "",
        })
    return out


def dual_write_version(
    conn,
    *,
    standard_id: int,
    name: str,
    rows: list[dict[str, Any]],
    version: int = 1,
    spec: TaxonomySpec | None = None,
    header_code: str | None = None,
    header_definition: str | None = None,
) -> dict[str, Any]:
    """Write classification_standard_versions + version_codes; update standard meta.

    Keeps legacy ``classification_standard_codes`` / ``nco_2015_codes`` intact
    (caller still dual-writes those). Idempotent for (standard_id, version).
    """
    spec = spec or nco_2015_spec()
    hc, hd = default_headers_for_name(name)
    header_code = header_code or hc
    header_definition = header_definition or hd
    digest = content_hash_for_rows(rows)

    with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
        cur.execute(
            """
            UPDATE classification_standards
               SET header_code = COALESCE(header_code, %s),
                   header_definition = COALESCE(header_definition, %s),
                   taxonomy_spec = COALESCE(taxonomy_spec, %s::jsonb),
                   current_version = GREATEST(COALESCE(current_version, 1), %s),
                   content_hash = %s,
                   assignment = COALESCE(assignment, 'steward_confirm_only')
             WHERE id = %s
            """,
            (
                header_code,
                header_definition,
                json.dumps(spec.to_dict()),
                version,
                digest,
                standard_id,
            ),
        )
        cur.execute(
            """
            INSERT INTO classification_standard_versions (
                standard_id, version, content_hash, taxonomy_spec,
                header_code, header_definition, row_count
            ) VALUES (%s, %s, %s, %s::jsonb, %s, %s, %s)
            ON CONFLICT (standard_id, version) DO UPDATE SET
                content_hash = EXCLUDED.content_hash,
                taxonomy_spec = EXCLUDED.taxonomy_spec,
                header_code = EXCLUDED.header_code,
                header_definition = EXCLUDED.header_definition,
                row_count = EXCLUDED.row_count
            RETURNING id, version, content_hash
            """,
            (
                standard_id,
                version,
                digest,
                json.dumps(spec.to_dict()),
                header_code,
                header_definition,
                len(rows),
            ),
        )
        ver = dict(cur.fetchone())
        version_id = ver["id"]
        cur.execute(
            "DELETE FROM classification_standard_version_codes WHERE version_id = %s",
            (version_id,),
        )
        if rows:
            payload = [
                (
                    version_id,
                    "occupation",
                    r["nco_code"],
                    r["occupation_title"],
                    r.get("family_code") or None,
                    r.get("division_code") or None,
                    r.get("division_title") or None,
                    r.get("subdivision_code") or None,
                    r.get("subdivision_title") or None,
                    r.get("group_code") or None,
                    r.get("group_title") or None,
                    r.get("family_code") or None,
                    r.get("family_title") or None,
                    r.get("qp_nos_reference") or None,
                )
                for r in rows
            ]
            psycopg2.extras.execute_values(
                cur,
                """
                INSERT INTO classification_standard_version_codes (
                    version_id, level_key, code, title, parent_code,
                    division_code, division_title,
                    subdivision_code, subdivision_title,
                    group_code, group_title,
                    family_code, family_title,
                    qp_nos_reference
                ) VALUES %s
                ON CONFLICT (version_id, level_key, code) DO NOTHING
                """,
                payload,
                page_size=500,
            )
    return {
        "version_id": version_id,
        "version": version,
        "content_hash": digest,
        "header_code": header_code,
        "header_definition": header_definition,
        "row_count": len(rows),
    }


def ensure_version_tables_exist(conn) -> bool:
    """True when Phase 2 version tables are present (migration applied)."""
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT 1 FROM information_schema.tables
             WHERE table_name = 'classification_standard_versions'
            """
        )
        return cur.fetchone() is not None


def dual_write_generic_nodes(
    conn,
    *,
    standard_id: int,
    name: str,
    nodes: list[dict[str, Any]],
    spec: TaxonomySpec,
    version: int = 1,
    header_code: str | None = None,
    header_definition: str | None = None,
) -> dict[str, Any]:
    """Write all-level nodes for a convert-spec (generic) standard."""
    from app.services.classification.taxonomy_spec import content_hash_for_rows

    hc, hd = default_headers_for_name(name)
    header_code = header_code or hc
    header_definition = header_definition or hd
    digest = content_hash_for_rows(nodes)

    with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
        cur.execute(
            """
            UPDATE classification_standards
               SET header_code = %s,
                   header_definition = %s,
                   taxonomy_spec = %s::jsonb,
                   current_version = %s,
                   content_hash = %s,
                   assignment = COALESCE(assignment, 'steward_confirm_only')
             WHERE id = %s
            """,
            (
                header_code,
                header_definition,
                json.dumps(spec.to_dict()),
                version,
                digest,
                standard_id,
            ),
        )
        cur.execute(
            """
            INSERT INTO classification_standard_versions (
                standard_id, version, content_hash, taxonomy_spec,
                header_code, header_definition, row_count
            ) VALUES (%s, %s, %s, %s::jsonb, %s, %s, %s)
            ON CONFLICT (standard_id, version) DO UPDATE SET
                content_hash = EXCLUDED.content_hash,
                taxonomy_spec = EXCLUDED.taxonomy_spec,
                header_code = EXCLUDED.header_code,
                header_definition = EXCLUDED.header_definition,
                row_count = EXCLUDED.row_count
            RETURNING id, version, content_hash
            """,
            (
                standard_id,
                version,
                digest,
                json.dumps(spec.to_dict()),
                header_code,
                header_definition,
                len(nodes),
            ),
        )
        ver = dict(cur.fetchone())
        version_id = ver["id"]
        cur.execute(
            "DELETE FROM classification_standard_version_codes WHERE version_id = %s",
            (version_id,),
        )
        if nodes:
            payload = []
            for n in nodes:
                extras = n.get("extras") if isinstance(n.get("extras"), dict) else {}
                payload.append(
                    (
                        version_id,
                        n["level_key"],
                        str(n["code"]),
                        str(n.get("title") or n["code"]),
                        n.get("parent_code"),
                        extras.get("division_code"),
                        extras.get("division_title"),
                        extras.get("subdivision_code"),
                        extras.get("subdivision_title"),
                        extras.get("group_code"),
                        extras.get("group_title"),
                        extras.get("family_code"),
                        extras.get("family_title"),
                        None,
                        json.dumps(extras) if extras else None,
                    )
                )
            psycopg2.extras.execute_values(
                cur,
                """
                INSERT INTO classification_standard_version_codes (
                    version_id, level_key, code, title, parent_code,
                    division_code, division_title,
                    subdivision_code, subdivision_title,
                    group_code, group_title,
                    family_code, family_title,
                    qp_nos_reference, extras
                ) VALUES %s
                ON CONFLICT (version_id, level_key, code) DO NOTHING
                """,
                payload,
                page_size=500,
            )
    return {
        "version_id": version_id,
        "version": version,
        "content_hash": digest,
        "header_code": header_code,
        "header_definition": header_definition,
        "row_count": len(nodes),
    }


def load_version_codes(conn, *, standard_id: int, version: int) -> list[dict]:
    """Load occupation-shaped rows for a pinned NCO-like version."""
    with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
        cur.execute(
            """
            SELECT c.code AS nco_code, c.title AS occupation_title,
                   c.division_code, c.division_title,
                   c.subdivision_code, c.subdivision_title,
                   c.group_code, c.group_title,
                   c.family_code, c.family_title,
                   c.qp_nos_reference
              FROM classification_standard_version_codes c
              JOIN classification_standard_versions v ON v.id = c.version_id
             WHERE v.standard_id = %s AND v.version = %s
               AND c.level_key = 'occupation'
             ORDER BY c.code
            """,
            (standard_id, version),
        )
        return [dict(r) for r in cur.fetchall()]


def load_all_version_nodes(conn, *, standard_id: int, version: int) -> list[dict]:
    """Load all (level_key, code) nodes for generic matching."""
    with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
        cur.execute(
            """
            SELECT c.level_key, c.code, c.title, c.parent_code,
                   c.division_code, c.division_title,
                   c.subdivision_code, c.subdivision_title,
                   c.group_code, c.group_title,
                   c.family_code, c.family_title,
                   c.qp_nos_reference, c.extras
              FROM classification_standard_version_codes c
              JOIN classification_standard_versions v ON v.id = c.version_id
             WHERE v.standard_id = %s AND v.version = %s
             ORDER BY c.level_key, c.code
            """,
            (standard_id, version),
        )
        out = []
        for r in cur.fetchall():
            d = dict(r)
            extras = d.get("extras")
            if isinstance(extras, str):
                try:
                    extras = json.loads(extras)
                except Exception:
                    extras = {}
            if not isinstance(extras, dict):
                extras = {}
            d["extras"] = extras
            out.append(d)
        return out


def load_version_meta(conn, *, standard_id: int, version: int) -> dict | None:
    with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
        cur.execute(
            """
            SELECT id, standard_id, version, content_hash, taxonomy_spec,
                   header_code, header_definition, row_count
              FROM classification_standard_versions
             WHERE standard_id = %s AND version = %s
            """,
            (standard_id, version),
        )
        row = cur.fetchone()
        if not row:
            return None
        d = dict(row)
        spec = d.get("taxonomy_spec")
        if isinstance(spec, str):
            try:
                d["taxonomy_spec"] = json.loads(spec)
            except Exception:
                pass
        return d


def get_standard_headers(conn, standard_id: int) -> tuple[str, str] | None:
    with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
        cur.execute(
            """
            SELECT name, header_code, header_definition
              FROM classification_standards WHERE id = %s
            """,
            (standard_id,),
        )
        row = cur.fetchone()
        if not row:
            return None
        hc = row.get("header_code")
        hd = row.get("header_definition")
        if not hc or not hd:
            return default_headers_for_name(row.get("name") or "")
        return str(hc), str(hd)


def resolve_standard_id(conn, standard_id: int | None) -> dict | None:
    """Validate standard_id or fall back to is_selected."""
    with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
        # Prefer Phase 2 columns; fall back when migration not applied.
        rich = """
            SELECT id, name, current_version, content_hash,
                   header_code, header_definition, taxonomy_spec, is_selected
              FROM classification_standards
        """
        basic = "SELECT id, name, is_selected FROM classification_standards"
        try:
            if standard_id is not None:
                cur.execute(rich + " WHERE id = %s", (int(standard_id),))
            else:
                cur.execute(rich + " WHERE is_selected = TRUE LIMIT 1")
        except Exception:
            try:
                conn.rollback()
            except Exception:
                pass
            if standard_id is not None:
                cur.execute(basic + " WHERE id = %s", (int(standard_id),))
            else:
                cur.execute(basic + " WHERE is_selected = TRUE LIMIT 1")
        row = cur.fetchone()
        if standard_id is not None and not row:
            raise ValueError(f"Unknown classification standard_id={standard_id}")
        return dict(row) if row else None
