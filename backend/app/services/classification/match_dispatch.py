"""Dispatch classification matching to NCO or generic pipeline by TaxonomySpec profile."""
from __future__ import annotations

import json
from typing import Any


def _parse_spec(raw) -> dict:
    if raw is None:
        return {"profile": "nco_2015"}
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except Exception:
            return {"profile": "nco_2015"}
    if isinstance(raw, dict):
        return raw
    return {"profile": "nco_2015"}


def match_classification_values(
    conn,
    values: list[str],
    *,
    extractor=None,
    context=None,
    standard_id: int | None = None,
    standard_version: int | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Return (matches, meta) where meta includes standard_id, version, profile."""
    from app.services.classification.taxonomy_spec import TaxonomySpec
    from app.services.classification.taxonomy_versions import (
        load_all_version_nodes,
        load_version_meta,
        resolve_standard_id,
    )
    from app.services.classification import nco_matching as nco

    pinned = resolve_standard_id(conn, standard_id)
    if not pinned:
        matches = nco.match_occupations(conn, values, extractor=extractor, context=context)
        return matches, {"profile": "nco_2015", "standard_id": None, "standard_version": None}

    sid = int(pinned["id"])
    version = int(standard_version or pinned.get("current_version") or 1)
    spec_raw = _parse_spec(pinned.get("taxonomy_spec"))
    spec = TaxonomySpec.from_dict(spec_raw)
    meta = {
        "standard_id": sid,
        "standard_version": version,
        "content_hash": pinned.get("content_hash"),
        "profile": spec.profile,
        "header_code": pinned.get("header_code"),
        "header_definition": pinned.get("header_definition"),
        "name": pinned.get("name"),
    }

    if spec.is_nco():
        matches = nco.match_occupations(conn, values, extractor=extractor, context=context)
        return matches, meta

    # Generic path — never aliases; load pinned version nodes.
    ver = load_version_meta(conn, standard_id=sid, version=version)
    if ver and meta.get("content_hash") and ver.get("content_hash"):
        if ver["content_hash"] != meta["content_hash"] and pinned.get("content_hash"):
            # Prefer version row hash as source of truth for the pin.
            meta["content_hash"] = ver["content_hash"]
    if ver and ver.get("taxonomy_spec"):
        spec = TaxonomySpec.from_dict(_parse_spec(ver["taxonomy_spec"]))
        meta["profile"] = spec.profile

    nodes = load_all_version_nodes(conn, standard_id=sid, version=version)
    if not nodes:
        return {v: None for v in values}, {**meta, "error": "no_version_nodes"}

    from app.services.classification.generic_pipeline import match_generic_values

    matches = match_generic_values(
        values,
        nodes=nodes,
        spec=spec,
        standard_id=sid,
        version=version,
        content_hash=meta.get("content_hash"),
    )
    return matches, meta
