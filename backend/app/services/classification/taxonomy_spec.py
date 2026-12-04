"""Ordered taxonomy levels + headers for a classification standard."""
from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from dataclasses import asdict, dataclass, field
from typing import Any, Iterable, Sequence


NCO_LEVELS: tuple[str, ...] = (
    "division",
    "subdivision",
    "group",
    "family",
    "occupation",
)

# Bundled NCO export headers — exact strings used today (not "{Name} definition").
NCO_HEADER_CODE = "NCO 2015 codes"
NCO_HEADER_DEFINITION = "NCO definition"

PROFILE_NCO = "nco_2015"
PROFILE_GENERIC = "generic"


@dataclass(frozen=True)
class TaxonomyLevel:
    key: str
    label: str
    depth: int


@dataclass
class TaxonomySpec:
    """Immutable ordered levels for one standard version."""

    levels: list[TaxonomyLevel] = field(default_factory=list)
    profile: str = PROFILE_NCO
    assignment: str = "steward_confirm_only"
    residual_policy: str = "structural"  # structural | structural+lexicon
    crosswalk: str = "pinned_candidates"  # pinned_candidates | off
    code_pattern: str | None = None  # optional regex; None = accept text codes
    prefix_nesting: str = "optional"  # optional | required | off

    def level_keys(self) -> list[str]:
        return [lv.key for lv in self.levels]

    @property
    def leaf(self) -> str | None:
        return self.levels[-1].key if self.levels else None

    def is_nco(self) -> bool:
        return (self.profile or "").lower() in (PROFILE_NCO, "nco")

    def to_dict(self) -> dict[str, Any]:
        return {
            "levels": [asdict(lv) for lv in self.levels],
            "profile": self.profile,
            "leaf": self.leaf,
            "assignment": self.assignment,
            "residual_policy": self.residual_policy,
            "crosswalk": self.crosswalk,
            "code_pattern": self.code_pattern,
            "prefix_nesting": self.prefix_nesting,
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any] | None) -> "TaxonomySpec":
        if not raw:
            return nco_2015_spec()
        levels = []
        for i, item in enumerate(raw.get("levels") or []):
            if isinstance(item, dict):
                levels.append(
                    TaxonomyLevel(
                        key=str(item.get("key") or f"level_{i}"),
                        label=str(item.get("label") or item.get("key") or f"Level {i}"),
                        depth=int(item.get("depth", i)),
                    )
                )
            else:
                levels.append(TaxonomyLevel(key=str(item), label=str(item), depth=i))
        profile = str(raw.get("profile") or PROFILE_GENERIC)
        residual = str(raw.get("residual_policy") or "structural")
        if profile in (PROFILE_NCO, "nco") and "residual_policy" not in (raw or {}):
            residual = "structural+lexicon"
        return cls(
            levels=levels,
            profile=profile,
            assignment=str(raw.get("assignment") or "steward_confirm_only"),
            residual_policy=residual,
            crosswalk=str(raw.get("crosswalk") or "pinned_candidates"),
            code_pattern=raw.get("code_pattern"),
            prefix_nesting=str(raw.get("prefix_nesting") or "optional"),
        )


def nco_2015_spec() -> TaxonomySpec:
    return TaxonomySpec(
        levels=[
            TaxonomyLevel("division", "Division", 0),
            TaxonomyLevel("subdivision", "Sub-division", 1),
            TaxonomyLevel("group", "Group", 2),
            TaxonomyLevel("family", "Family", 3),
            TaxonomyLevel("occupation", "Occupation", 4),
        ],
        profile=PROFILE_NCO,
        assignment="steward_confirm_only",
        residual_policy="structural+lexicon",
        crosswalk="pinned_candidates",
        code_pattern=r"^\d{1,4}(?:\.\d+)*$",
        prefix_nesting="optional",
    )


def default_headers_for_name(name: str) -> tuple[str, str]:
    """Default ``{Name} codes`` / ``{Name} definition``. NCO uses historical strings."""
    display = (name or "").strip() or "Classification"
    if display.lower() == "nco 2015":
        return NCO_HEADER_CODE, NCO_HEADER_DEFINITION
    return f"{display} codes", f"{display} definition"


def _slug_level_key(label: str, used: set[str]) -> str:
    base = re.sub(r"[^a-z0-9]+", "_", (label or "level").strip().lower()).strip("_") or "level"
    key = base
    n = 2
    while key in used:
        key = f"{base}_{n}"
        n += 1
    used.add(key)
    return key


def convert_spec(
    *,
    level_keys: Sequence[str] | None = None,
    level_labels: Sequence[str] | None = None,
    mapping: Sequence[dict[str, Any]] | None = None,
    assignment: str = "steward_confirm_only",
    residual_policy: str = "structural",
    crosswalk: str = "off",
    code_pattern: str | None = None,
    profile: str = PROFILE_GENERIC,
    prefix_nesting: str = "optional",
) -> TaxonomySpec:
    """Build a TaxonomySpec after steward confirms leaf order (convert-spec).

    Prefer ``mapping``: ordered dicts with ``label`` / ``level_key`` / columns.
    Leaf is always the **last** level.
    """
    used: set[str] = set()
    levels: list[TaxonomyLevel] = []
    if mapping:
        for i, item in enumerate(mapping):
            label = str(item.get("label") or item.get("level_key") or f"Level {i + 1}").strip()
            explicit = str(item.get("level_key") or "").strip()
            if explicit:
                key = explicit
                used.add(key)
            else:
                key = _slug_level_key(label, used)
            levels.append(TaxonomyLevel(key=key, label=label or key, depth=i))
    else:
        keys = list(level_keys or [])
        labels = list(level_labels or keys)
        for i, key in enumerate(keys):
            label = labels[i] if i < len(labels) else str(key)
            levels.append(TaxonomyLevel(key=str(key), label=str(label), depth=i))
    if not levels:
        raise ValueError("At least one taxonomy level is required")
    return TaxonomySpec(
        levels=levels,
        profile=profile,
        assignment=assignment,
        residual_policy=residual_policy,
        crosswalk=crosswalk,
        code_pattern=code_pattern,
        prefix_nesting=prefix_nesting,
    )


def canonical_row_for_hash(row: dict[str, Any]) -> dict[str, str]:
    """NFC + explicit empty strings; stable key order for content hashing."""
    # Prefer generic node shape; fall back to NCO column names.
    if "level_key" in row or "code" in row:
        keys = ("level_key", "code", "title", "parent_code")
        out: dict[str, str] = {}
        for k in keys:
            raw = row.get(k)
            out[k] = "" if raw is None else unicodedata.normalize("NFC", str(raw).strip())
        # Include extras deterministically.
        extras = row.get("extras")
        if isinstance(extras, dict):
            for ek in sorted(extras.keys()):
                ev = extras[ek]
                out[f"extra:{ek}"] = (
                    "" if ev is None else unicodedata.normalize("NFC", str(ev).strip())
                )
        return out
    keys = (
        "nco_code",
        "occupation_title",
        "division_code",
        "division_title",
        "subdivision_code",
        "subdivision_title",
        "group_code",
        "group_title",
        "family_code",
        "family_title",
        "qp_nos_reference",
    )
    out = {}
    for k in keys:
        raw = row.get(k)
        if raw is None:
            out[k] = ""
        else:
            out[k] = unicodedata.normalize("NFC", str(raw).strip())
    return out


def content_hash_for_rows(rows: Iterable[dict[str, Any]]) -> str:
    """Deterministic content hash over full hierarchy + extras."""
    canonical = [canonical_row_for_hash(r) for r in rows]
    canonical.sort(key=lambda r: tuple(sorted(r.items())))
    payload = json.dumps(canonical, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


# --- Weights -----------------------------------------------------------------

NCO_WEIGHTS: dict[str, dict[str, float]] = {
    "occupation": {
        "semantic": 0.35,
        "rerank": 0.30,
        "lexical": 0.25,
        "alias": 0.10,
        "context": 0.0,
        "hierarchy": 0.0,
    },
    "family": {
        "semantic": 0.40,
        "rerank": 0.30,
        "lexical": 0.30,
        "alias": 0.0,
        "context": 0.0,
        "hierarchy": 0.0,
    },
    "group": {
        "semantic": 0.40,
        "rerank": 0.30,
        "lexical": 0.30,
        "alias": 0.0,
        "context": 0.0,
        "hierarchy": 0.0,
    },
    "subdivision": {
        "semantic": 0.40,
        "rerank": 0.30,
        "lexical": 0.30,
        "alias": 0.0,
        "context": 0.0,
        "hierarchy": 0.0,
    },
    "division": {
        "semantic": 0.40,
        "rerank": 0.30,
        "lexical": 0.30,
        "alias": 0.0,
        "context": 0.0,
        "hierarchy": 0.0,
    },
}

GENERIC_DEPTH_WEIGHTS: dict[int, dict[str, float]] = {
    0: {"semantic": 0.40, "rerank": 0.30, "lexical": 0.30},
    1: {"semantic": 0.40, "rerank": 0.30, "lexical": 0.30},
    2: {"semantic": 0.40, "rerank": 0.30, "lexical": 0.30},
    3: {"semantic": 0.40, "rerank": 0.30, "lexical": 0.30},
    4: {"semantic": 0.35, "rerank": 0.30, "lexical": 0.35},
    5: {"semantic": 0.35, "rerank": 0.30, "lexical": 0.35},
    6: {"semantic": 0.35, "rerank": 0.30, "lexical": 0.35},
}


def weights_for(
    *,
    profile: str = "nco",
    level_key: str | None = None,
    depth: int | None = None,
) -> dict[str, float]:
    """Single helper for NCO named keys vs generic depth bands."""
    prof = (profile or "nco").lower()
    if prof in ("nco", PROFILE_NCO):
        key = (level_key or "occupation").lower()
        return dict(NCO_WEIGHTS.get(key) or NCO_WEIGHTS["occupation"])
    d = 0 if depth is None else int(depth)
    if d not in GENERIC_DEPTH_WEIGHTS:
        d = max(GENERIC_DEPTH_WEIGHTS)
    return dict(GENERIC_DEPTH_WEIGHTS[d])
