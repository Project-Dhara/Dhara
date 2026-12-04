"""Preview and parse arbitrary flat concordance CSVs for convert-spec."""
from __future__ import annotations

import csv
import io
import re
from typing import Any

from app.services.classification.taxonomy_spec import (
    PROFILE_GENERIC,
    TaxonomySpec,
    convert_spec,
)


def _decode(content: bytes | str) -> str:
    if isinstance(content, bytes):
        return content.decode("utf-8-sig")
    return content.lstrip("\ufeff")


def _read_rows(content: bytes | str) -> tuple[list[str], list[dict[str, str]]]:
    text = _decode(content)
    reader = csv.DictReader(io.StringIO(text))
    if not reader.fieldnames:
        raise ValueError("CSV has no header row")
    columns = [(f or "").strip() for f in reader.fieldnames if (f or "").strip()]
    rows: list[dict[str, str]] = []
    for r in reader:
        rows.append({(k or "").strip(): ("" if v is None else str(v)) for k, v in r.items()})
    return columns, rows


def _suggest_pairs(columns: list[str]) -> list[dict[str, str]]:
    """Heuristic Code/Title column pairs for the mapper UI."""
    lower = {c: c for c in columns}
    used = set()
    pairs: list[dict[str, str]] = []

    def find_title(code_col: str) -> str | None:
        base = re.sub(r"[\s_]*codes?$", "", code_col, flags=re.I).strip("_ ")
        candidates = [
            f"{base}_Title",
            f"{base} Title",
            f"{base}_Name",
            f"{base} Name",
            f"{base}_title",
            "Title" if base.lower() in ("", "nco_2015", "code") else None,
            "Occupation_Title" if "nco" in code_col.lower() else None,
        ]
        for c in candidates:
            if c and c in lower and c not in used and c != code_col:
                return c
        # Adjacent title-like column
        try:
            idx = columns.index(code_col)
        except ValueError:
            return None
        for j in (idx + 1, idx - 1):
            if 0 <= j < len(columns):
                other = columns[j]
                if other not in used and re.search(r"title|name|label", other, re.I):
                    return other
        return None

    for col in columns:
        if col in used:
            continue
        if re.search(r"code$", col, re.I) or col.lower() in ("code", "nco_2015_code"):
            title = find_title(col)
            if title:
                label = re.sub(r"[\s_]*codes?$", "", col, flags=re.I).strip("_ ") or "Level"
                label = label.replace("_", " ").strip() or "Level"
                pairs.append({"label": label, "code_column": col, "title_column": title})
                used.add(col)
                used.add(title)
    return pairs


def preview_concordance_csv(content: bytes | str, *, sample_limit: int = 5) -> dict[str, Any]:
    """Return columns, sample rows, and suggested level pairs (no NCO required)."""
    columns, rows = _read_rows(content)
    if not rows:
        raise ValueError("CSV has no data rows")
    sample = []
    for r in rows[:sample_limit]:
        sample.append({c: r.get(c, "") for c in columns})
    return {
        "columns": columns,
        "row_count": len(rows),
        "sample_rows": sample,
        "suggested_pairs": _suggest_pairs(columns),
    }


def parse_mapped_concordance(
    content: bytes | str,
    mapping: list[dict[str, Any]],
) -> tuple[TaxonomySpec, list[dict[str, Any]]]:
    """Parse CSV using steward convert-spec mapping. Codes stored as text.

    ``mapping`` is ordered shallow→deep; last entry is the leaf.
    Each item: ``label``, optional ``level_key``, ``code_column``, ``title_column``.
    """
    if not mapping:
        raise ValueError("taxonomy_mapping is required (ordered levels, leaf last)")
    columns, rows = _read_rows(content)
    colset = set(columns)
    for i, m in enumerate(mapping):
        cc = str(m.get("code_column") or "").strip()
        tc = str(m.get("title_column") or "").strip()
        if not cc or cc not in colset:
            raise ValueError(f"Level {i + 1}: code_column '{cc}' not in CSV")
        if not tc or tc not in colset:
            raise ValueError(f"Level {i + 1}: title_column '{tc}' not in CSV")

    spec = convert_spec(mapping=mapping, profile=PROFILE_GENERIC, crosswalk="off")
    level_keys = spec.level_keys()
    # Deduplicate nodes per (level_key, code); preserve first title.
    nodes: dict[tuple[str, str], dict[str, Any]] = {}
    conflicts: list[str] = []

    for r in rows:
        chain: list[tuple[str, str, str]] = []  # key, code, title
        for i, m in enumerate(mapping):
            key = level_keys[i]
            code = str(r.get(str(m["code_column"])) or "").strip()
            title = str(r.get(str(m["title_column"])) or "").strip()
            if not code:
                continue
            chain.append((key, code, title))
        for depth, (key, code, title) in enumerate(chain):
            parent_code = chain[depth - 1][1] if depth > 0 else None
            nk = (key, code)
            if nk in nodes:
                existing = nodes[nk]
                if title and existing.get("title") and existing["title"] != title:
                    conflicts.append(f"{key}:{code}")
                if parent_code and existing.get("parent_code") and existing["parent_code"] != parent_code:
                    conflicts.append(f"{key}:{code}:parent")
                continue
            extras = {
                f"{lk}_code": c
                for lk, c, _t in chain[: depth + 1]
            }
            extras.update({
                f"{lk}_title": t
                for lk, _c, t in chain[: depth + 1]
            })
            nodes[nk] = {
                "level_key": key,
                "code": code,  # text — preserve leading zeros / punctuation
                "title": title or code,
                "parent_code": parent_code,
                "extras": extras,
            }

    if conflicts:
        # Soft: only hard-fail on duplicate code with different titles at same level
        title_conflicts = [c for c in conflicts if ":parent" not in c]
        if title_conflicts:
            uniq = sorted(set(title_conflicts))[:8]
            raise ValueError(
                "Conflicting titles for the same code at a level: " + ", ".join(uniq)
            )

    node_list = list(nodes.values())
    if not node_list:
        raise ValueError("No usable code rows after mapping")
    leaf_key = spec.leaf
    leaf_count = sum(1 for n in node_list if n["level_key"] == leaf_key)
    if leaf_count == 0:
        raise ValueError(f"No leaf-level ('{leaf_key}') codes found — check mapping")
    return spec, node_list
