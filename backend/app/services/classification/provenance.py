"""Confirmed classification provenance + upgrade backfill (Phase 3)."""
from __future__ import annotations

import hashlib
import json
from typing import Any

from app.services.classification.taxonomy_spec import (
    NCO_HEADER_CODE,
    NCO_HEADER_DEFINITION,
)


PROVENANCE_KEYS = (
    "confirmedClassificationStandardId",
    "confirmedClassificationStandardVersion",
    "confirmedHeaderCode",
    "confirmedHeaderDefinition",
    "suggestionSourceStandardId",
    "columnId",
)


def stable_column_id(
    *,
    table_or_draft_id: str,
    original_source_header: str,
    occurrence_index: int = 0,
) -> str:
    """Stable id: hash(draftOrTableId, originalSourceHeader, occurrenceIndex)."""
    raw = f"{table_or_draft_id}\0{original_source_header}\0{int(occurrence_index)}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]


def snapshot_provenance(
    *,
    standard_id: int,
    standard_version: int | None = None,
    header_code: str = NCO_HEADER_CODE,
    header_definition: str = NCO_HEADER_DEFINITION,
    suggestion_source_standard_id: int | None = None,
    column_id: str | None = None,
) -> dict[str, Any]:
    out: dict[str, Any] = {
        "confirmedClassificationStandardId": int(standard_id),
        "confirmedClassificationStandardVersion": int(standard_version or 1),
        "confirmedHeaderCode": header_code,
        "confirmedHeaderDefinition": header_definition,
    }
    if suggestion_source_standard_id is not None:
        out["suggestionSourceStandardId"] = int(suggestion_source_standard_id)
    if column_id:
        out["columnId"] = column_id
    return out


def column_has_confirmed_codes(codes: list | None) -> bool:
    if not isinstance(codes, list):
        return False
    for entry in codes:
        if not isinstance(entry, dict):
            continue
        code = str(entry.get("code") or "").strip()
        if code and code != "-":
            return True
    return False


def reset_provenance_if_empty(meta: dict) -> dict:
    """Clear confirmed provenance when the last confirmed value is removed."""
    codes = meta.get("codes") if isinstance(meta, dict) else None
    if column_has_confirmed_codes(codes):
        return meta
    out = dict(meta or {})
    for k in (
        "confirmedClassificationStandardId",
        "confirmedClassificationStandardVersion",
        "confirmedHeaderCode",
        "confirmedHeaderDefinition",
    ):
        out.pop(k, None)
    return out


def ensure_column_meta(classifications: dict, column_name: str) -> dict:
    """Return mutable column bag; supports legacy list-only or {codes,...} shapes."""
    raw = classifications.get(column_name)
    if isinstance(raw, list):
        meta = {"codes": raw}
        classifications[column_name] = meta
        return meta
    if isinstance(raw, dict):
        if "codes" not in raw:
            # Unexpected dict of entries — wrap if values look like code rows.
            raw = {"codes": list(raw.values()) if raw else []}
            classifications[column_name] = raw
        return raw
    meta = {"codes": []}
    classifications[column_name] = meta
    return meta


def backfill_nco_provenance(
    classifications: dict,
    *,
    nco_standard_id: int,
    nco_version: int = 1,
    header_code: str = NCO_HEADER_CODE,
    header_definition: str = NCO_HEADER_DEFINITION,
) -> tuple[dict, int]:
    """Set confirmedClassificationStandardId (+ snapped headers) on confirmed columns.

    Returns (updated_dict, columns_touched). Idempotent.
    """
    if not isinstance(classifications, dict):
        return {}, 0
    touched = 0
    out = dict(classifications)
    for name, raw in list(out.items()):
        codes = raw if isinstance(raw, list) else (raw.get("codes") if isinstance(raw, dict) else None)
        if not column_has_confirmed_codes(codes):
            continue
        meta = ensure_column_meta(out, name)
        if meta.get("confirmedClassificationStandardId") is not None:
            # Still ensure snapped headers exist for export identity.
            if not meta.get("confirmedHeaderCode"):
                meta["confirmedHeaderCode"] = header_code
                meta["confirmedHeaderDefinition"] = header_definition
                touched += 1
            continue
        meta.update(
            snapshot_provenance(
                standard_id=nco_standard_id,
                standard_version=nco_version,
                header_code=header_code,
                header_definition=header_definition,
                column_id=meta.get("columnId")
                or stable_column_id(
                    table_or_draft_id="legacy",
                    original_source_header=str(name),
                    occurrence_index=0,
                ),
            )
        )
        touched += 1
    return out, touched


def backfill_conn(conn) -> dict[str, int]:
    """Upgrade path: backfill metadata_groups + datasets classifications JSON."""
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT id, current_version, header_code, header_definition
              FROM classification_standards
             WHERE lower(name) = lower('NCO 2015')
             LIMIT 1
            """
        )
        row = cur.fetchone()
        if not row:
            cur.execute(
                """
                SELECT id FROM classification_standards
                 WHERE is_selected = TRUE LIMIT 1
                """
            )
            row = cur.fetchone()
            if not row:
                return {"groups": 0, "datasets": 0, "columns": 0}
            nco_id = int(row[0])
            version, hc, hd = 1, NCO_HEADER_CODE, NCO_HEADER_DEFINITION
        else:
            nco_id = int(row[0])
            version = int(row[1] or 1)
            hc = row[2] or NCO_HEADER_CODE
            hd = row[3] or NCO_HEADER_DEFINITION

    groups_n = datasets_n = columns_n = 0
    for table, key in (("metadata_groups", "metadata_id"), ("datasets", "dataset_id")):
        with conn.cursor() as cur:
            cur.execute(f"SELECT {key}, classifications FROM {table}")
            rows = cur.fetchall()
        for pk, cls in rows:
            if not cls:
                continue
            if isinstance(cls, str):
                try:
                    cls = json.loads(cls)
                except Exception:
                    continue
            if not isinstance(cls, dict):
                continue
            updated, touched = backfill_nco_provenance(
                cls,
                nco_standard_id=nco_id,
                nco_version=version,
                header_code=hc,
                header_definition=hd,
            )
            if not touched:
                continue
            columns_n += touched
            with conn.cursor() as cur:
                cur.execute(
                    f"UPDATE {table} SET classifications = %s::jsonb WHERE {key} = %s",
                    (json.dumps(updated), pk),
                )
            if table == "metadata_groups":
                groups_n += 1
            else:
                datasets_n += 1
    conn.commit()
    return {"groups": groups_n, "datasets": datasets_n, "columns": columns_n}


def uniquify_headers(
    pairs: list[tuple[str, str, str]],
) -> list[tuple[str, str, str]]:
    """Disambiguate code/def headers when multiple columns share a standard.

    ``pairs`` items are (column_name, code_header, def_header).
    Appends `` ({columnDisplayName})`` on collision.
    """
    taken: set[str] = set()
    out: list[tuple[str, str, str]] = []
    for col, code_h, def_h in pairs:
        c, d = code_h, def_h
        if c in taken or d in taken:
            c = f"{code_h} ({col})"
            d = f"{def_h} ({col})"
        # Still collide after append — numeric suffix.
        base_c, base_d = c, d
        n = 2
        while c in taken or d in taken:
            c = f"{base_c} ({n})"
            d = f"{base_d} ({n})"
            n += 1
        taken.add(c)
        taken.add(d)
        out.append((col, c, d))
    return out
