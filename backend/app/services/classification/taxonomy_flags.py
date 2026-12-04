"""Feature flags for generic taxonomy matching (phased rollout).

Release order (see ``.cursor/plans/generic_taxonomy_matching_*.plan.md``):

0. This flag (default off) — plumbing only; **no behaviour change**
1. NCO level fixes + dead alias weight (aliases still follow flag contract below)
2. Schema / immutable versions / dual-write
3. Provenance backfill
4. Pipeline (candidates, Confirm-only flags, embeds)
5. Column Source × Classification model
6. Export snapped headers
7. Enable flag in release

``DHARA_GENERIC_TAXONOMY`` gates phases 2+ behaviour as it lands.
"""
from __future__ import annotations

import os


def generic_taxonomy_enabled() -> bool:
    """True when generic multi-standard taxonomy features are on.

    Default **off**. Set ``DHARA_GENERIC_TAXONOMY=1`` (or true/yes/on) to enable.
    """
    raw = (os.environ.get("DHARA_GENERIC_TAXONOMY") or "").strip().lower()
    return raw in ("1", "true", "yes", "on")


def classification_aliases_enabled() -> bool:
    """Value/enrichment aliases in the matching / learn path (NCO legacy only).

    Contract:
    - While ``DHARA_GENERIC_TAXONOMY`` is **off**, aliases stay **on** (legacy NCO).
    - When the generic flag is **on**, aliases are **off** (Confirm-only workflow).
    - ``DHARA_NCO_ALIASES`` overrides either way (1/true → on, 0/false → off).

    Newly onboarded (``profile=generic``) standards **never** use aliases — see
    ``aliases_allowed_for_profile``.
    """
    raw = (os.environ.get("DHARA_NCO_ALIASES") or "").strip().lower()
    if raw in ("1", "true", "yes", "on"):
        return True
    if raw in ("0", "false", "no", "off"):
        return False
    return not generic_taxonomy_enabled()


def aliases_allowed_for_profile(profile: str | None) -> bool:
    """True only for legacy NCO when the global alias gate is on.

    Generic / convert-spec standards never get alias match or learn shortcuts,
    even if ``DHARA_NCO_ALIASES=1``.
    """
    prof = (profile or "nco_2015").strip().lower()
    if prof in ("nco_2015", "nco"):
        return classification_aliases_enabled()
    return False


def classification_flags_payload() -> dict:
    """Public flag snapshot for Classify / Settings clients."""
    return {
        "generic_taxonomy": generic_taxonomy_enabled(),
        "classification_aliases": classification_aliases_enabled(),
    }
