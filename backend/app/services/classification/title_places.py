"""Detect Delhi/area place names embedded in published table titles.

Used by Classify to offer Suggest LGD for marriage-registration stacks where
district banners become ``Report — West`` titles rather than body columns.
"""
from __future__ import annotations

import re
from typing import Any, Iterable, List, Optional

_ALL_DISTRICTS_RE = re.compile(r"^all\s+districts?\s*$", re.I)
_DATE_RANGE_RE = re.compile(
    r"from\s+\d{1,2}[./-]\d{1,2}[./-]\d{2,4}\s+to\s+\d{1,2}[./-]\d{1,2}[./-]\d{2,4}",
    re.I,
)
_REPORTISH_RE = re.compile(
    r"\b(?:report|statement|annex(?:ure)?|registration|act\s+wise)\b",
    re.I,
)
# Topic / table captions (e.g. transport Table10.4) — not marriage district titles.
_CAPTION_TOPIC_RE = re.compile(
    r"\b(?:"
    r"roads?\s+in|activities\s+of|number\s+of|no\.?\s+of|"
    r"working\s+factories|estimated\s+workers|table\s+\d"
    r")\b",
    re.I,
)
_AS_ON_PAREN_RE = re.compile(r"\(\s*as\s+on\b", re.I)
_TABLE_REF_PREFIX_RE = re.compile(
    r"^(?:\d+\.\d+|\d+\s*[\.\-]\s*chap|table\s+\d)",
    re.I,
)

# Short district / sector labels used on CRS marriage stacks (Delhi).
_DELHI_AREA_SHORT_FORMS = frozenset(
    {
        "east",
        "west",
        "north",
        "south",
        "central",
        "north east",
        "northeast",
        "north west",
        "northwest",
        "south east",
        "southeast",
        "south west",
        "southwest",
        "outer north",
        "outer",
        "shahdara",
        "new delhi",
        "old delhi",
    }
)


def _norm_space(s: str) -> str:
    return re.sub(r"\s+", " ", (s or "").strip())


def _norm_key(s: str) -> str:
    return _norm_space(s).lower()


def is_delhi_area_short_form(label: str) -> bool:
    """True for compass/sector labels that mean Delhi districts in these reports."""
    key = _norm_key(label)
    if not key or _ALL_DISTRICTS_RE.match(key):
        return False
    return key in _DELHI_AREA_SHORT_FORMS


def _is_caption_like_title(title: str) -> bool:
    """True for statistical table captions, not Delhi district place names."""
    raw = _norm_space(title)
    if not raw:
        return False
    if _TABLE_REF_PREFIX_RE.match(raw):
        return True
    if _AS_ON_PAREN_RE.search(raw):
        return True
    if _CAPTION_TOPIC_RE.search(raw):
        return True
    return False


def expand_delhi_area_query(value: str) -> str:
    """Append ``Delhi`` to short area labels; leave names that already contain Delhi."""
    raw = _norm_space(value)
    if not raw:
        return raw
    if re.search(r"\bdelhi\b", raw, re.I):
        return raw
    if is_delhi_area_short_form(raw):
        return f"{raw} Delhi"
    return raw


def _candidate_from_title(title: str) -> Optional[str]:
    """Return a place label from a table title, or None."""
    raw = _norm_space(title)
    if not raw or _DATE_RANGE_RE.search(raw):
        return None
    if _ALL_DISTRICTS_RE.match(raw):
        return None

    # Prefer trailing segment after em/en dash used in marriage captions.
    parts = [p.strip() for p in re.split(r"\s+[—–-]\s+", raw) if p.strip()]
    if len(parts) >= 2:
        tail = parts[-1]
        if _ALL_DISTRICTS_RE.match(tail) or _DATE_RANGE_RE.search(tail):
            return None
        if _REPORTISH_RE.search(tail) and not is_delhi_area_short_form(tail):
            return None
        # Only Delhi short forms / Delhi-named tails (not arbitrary measure titles).
        if is_delhi_area_short_form(tail) or re.search(r"\bdelhi\b", tail, re.I):
            return tail
        return None

    # Whole title is a short district label.
    if _is_caption_like_title(raw):
        return None
    if is_delhi_area_short_form(raw) or (
        re.search(r"\bdelhi\b", raw, re.I) and len(raw) <= 40 and not _REPORTISH_RE.search(raw)
    ):
        return raw
    return None


def extract_title_place_names(titles: Iterable[Any]) -> List[str]:
    """Unique place names found in table titles, stable first-seen order."""
    out: List[str] = []
    seen: set[str] = set()
    for raw in titles or []:
        cand = _candidate_from_title(str(raw or ""))
        if not cand:
            continue
        key = _norm_key(cand)
        if key in seen:
            continue
        seen.add(key)
        out.append(cand)
    return out


def title_place_names_from_dataset_titles(conn, metadata_id: str) -> List[str]:
    """Load linked dataset titles for a metadata group and extract place names."""
    if not metadata_id:
        return []
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT title FROM datasets
            WHERE metadata_id = %s
            ORDER BY title ASC NULLS LAST, dataset_id ASC
            """,
            (metadata_id,),
        )
        titles = [r[0] for r in cur.fetchall()]
    return extract_title_place_names(titles)
