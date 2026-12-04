"""Confirm-only match shaping when generic taxonomy flag is on (Phase 4)."""
from __future__ import annotations

from typing import Any

from app.services.classification.taxonomy_flags import generic_taxonomy_enabled

NONE_OF_THESE = {
    "level": None,
    "code": None,
    "title": "None of these / not classifiable",
    "score": 0.0,
    "none_of_these": True,
}

CANDIDATE_LIMIT = 8


def apply_confirm_only(result: dict | None) -> dict | None:
    """Force auto_fill false and strong-match wording when flag is on."""
    if not result or not generic_taxonomy_enabled():
        return result
    out = dict(result)
    out["auto_fill"] = False
    if out.get("confidence") == "high":
        out["match_strength"] = "strong_match"
        # Keep confidence key for older UI; surface product wording separately.
        out["confidence_label"] = "strong match"
    out["needs_manual_review"] = True if out.get("code") else out.get("needs_manual_review", True)
    # Exact title hits still need Confirm — never silent assign.
    if out.get("status") in ("exact_match", "alias_match", "auto_matched", "seed_match"):
        out["needs_manual_review"] = True
        out["auto_fill"] = False
    alts = list(out.get("alternatives") or [])
    out["alternatives"] = ensure_candidate_list(alts, chosen=out)
    return out


def ensure_candidate_list(
    alternatives: list[dict],
    *,
    chosen: dict | None = None,
    limit: int = CANDIDATE_LIMIT,
) -> list[dict]:
    """~8 alts, guarantee best-per-level already present, append none-of-these."""
    alts = [dict(a) for a in (alternatives or []) if isinstance(a, dict)]
    # Drop prior none-of-these markers before rebuild.
    alts = [a for a in alts if not a.get("none_of_these")]
    seen = {(a.get("level"), a.get("code")) for a in alts}
    if chosen and chosen.get("code"):
        key = (chosen.get("level"), chosen.get("code"))
        if key not in seen:
            alts.insert(0, {
                "level": chosen.get("level"),
                "code": chosen.get("code"),
                "title": chosen.get("title"),
                "score": chosen.get("score"),
                "family_code": chosen.get("family_code"),
                "group_code": chosen.get("group_code"),
                "subdivision_code": chosen.get("subdivision_code"),
                "division_code": chosen.get("division_code"),
            })
            seen.add(key)
    # Best-per-level: keep first occurrence per level (list assumed score-sorted).
    by_level: dict[Any, dict] = {}
    for a in alts:
        lv = a.get("level")
        if lv and lv not in by_level:
            by_level[lv] = a
    # Rebuild: chosen levels first, then remaining by score.
    ordered: list[dict] = []
    used = set()
    for a in by_level.values():
        key = (a.get("level"), a.get("code"))
        if key in used:
            continue
        ordered.append(a)
        used.add(key)
    for a in sorted(alts, key=lambda x: float(x.get("score") or 0), reverse=True):
        key = (a.get("level"), a.get("code"))
        if key in used:
            continue
        ordered.append(a)
        used.add(key)
        if len(ordered) >= limit:
            break
    ordered = ordered[:limit]
    ordered.append(dict(NONE_OF_THESE))
    return ordered


def enrich_matches(matches: dict[str, dict]) -> dict[str, dict]:
    if not generic_taxonomy_enabled():
        return matches
    return {k: apply_confirm_only(v) for k, v in (matches or {}).items()}
