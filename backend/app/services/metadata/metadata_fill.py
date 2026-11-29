"""Stage 4 -- LLM metadata autofill for catalogue/PDF groups (mirrors the
notebook's `generate_metadata_per_group`)."""
import concurrent.futures
import hashlib
import json as _json
import logging
import os
import re
import time
from typing import Any, Callable, Optional

from app.services.catalogue.summary import (
    crisp_catalogue_description,
    is_usable_catalogue_description,
    synthesize_catalogue_summary,
)
from app.services.classification.title_places import (
    extract_title_place_names,
    is_delhi_area_short_form,
)
from app.services.ingestion.wizard.extractor import TableExtractor
from app.services.llm_client import resolve_chat_model
from app.services.llm_prompts import _available_ram_mb
from app.services.metadata.metadata_llm import (
    METADATA_FIELDS,
    SDG_METADATA_FIELDS,
    extract_excel_facts,
    extract_facts_from_tables,
    generate_metadata_with_llm,
    generate_sdg_metadata_with_llm,
    parse_llm_metadata_output,
    parse_llm_sdg_metadata_output,
)
from app.services.metadata.nmds_llm import (
    COMPACT_PROSE_FIELDS,
    use_compact_metadata_prompt,
)

_log = logging.getLogger(__name__)

# Cap concurrent Stage 4 LLM calls the same way Excel extraction does —
# enough to cut wall time across many groups without thrashing rate limits.
_STAGE4_MAX_WORKERS = 5
# Wall-clock budget per group (format retries + truncation share this).
_STAGE4_GROUP_DEADLINE_SEC = 240.0
# Same ballpark as desktop RAM_WARN / PDF gate — skip warm-up when tight.
_WARMUP_MIN_AVAILABLE_RAM_MB = 1200
# Skip a second warm-up if one succeeded recently (same keep-alive window).
_WARM_RECENT_SEC = 5 * 60
_LAST_WARM_MONOTONIC: float = 0.0

# Explicit date-field labels (facts/KYDS) that may support last_updated / future_release.
_EXPLICIT_LAST_UPDATED_KEYS = frozenset({
    "last_updated", "lastupdated", "last_updated_date", "lastupdateddate",
    "updated", "updated_on", "updatedon", "date_updated", "dateupdated",
    "as_of", "asof", "reference_date", "referencedate",
})
_EXPLICIT_FUTURE_RELEASE_KEYS = frozenset({
    "future_release", "futurerelease", "next_release", "nextrelease",
    "next_update", "nextupdate", "planned_release", "plannedrelease",
})
_URBAN_RURAL = frozenset({"urban", "rural"})

# Catalogue fields Stage 4 must try to fill when blank. Optional date fields
# stay nullable without blocking or forcing another LLM pass forever.
_PRIORITY_FILL_FIELDS = (
    "product",
    "category",
    "geography",
    "frequency",
    "time_period",
    "description",
    "key_statistics",
    "remarks",
)

_EMPTY_PLACEHOLDERS = frozenset({"-", "—", "–", "n/a", "na", "none", "null"})

# Truncated activity/table captions that must not become geography on compact.
_CAPTION_GEO_RE = re.compile(
    r"(?i)\b(?:activities?|activity|metro|rail|transport|passenger|"
    r"annex(?:ure)?|statement)\b|\d+\.\d+\s*(?:\([A-Za-z]\))?"
)
# Tiny-model JSON/structure dumps that should never land in prose fields.
_JSON_JUNK_RE = re.compile(
    r"""(?ix)
    ^\s*[\[{]
    | ^\s*\[\]\s*$
    | ['"]years['"]
    | year_ranges
    | ^\s*\{['"]?\w+['"]?\s*:
    """
)
_SAFE_COMPACT_PLACE_NAMES = frozenset({
    "delhi", "nct of delhi", "nct delhi", "new delhi", "old delhi",
})

# Bare level names that show up as a column header or a repeated label, not a place.
_GEO_LEVEL_LABELS = frozenset({
    "region", "geography", "geo", "area", "location", "place",
    "district", "state", "zone", "ward", "block", "circle",
    "division", "country", "city", "town", "village", "taluka",
    "mandal", "panchayat", "county", "department",
    "total", "grand total", "all", "overall",
})
_GEO_TITLE_WORDS = {"urban": "Urban", "rural": "Rural"}
_GEO_SPLIT_RE = re.compile(r"[\n;|/]+|,")


def _prefer_geo_spelling(spellings: list[str]) -> str:
    """Keep one spelling: title-case Urban/Rural, keep short acronyms, else mixed case."""
    def rank(text: str) -> tuple:
        folded = text.casefold()
        if folded in _GEO_TITLE_WORDS:
            titled = text == _GEO_TITLE_WORDS[folded]
            return (2 if titled else 1, -len(text))
        letters = [c for c in text if c.isalpha()]
        all_caps = bool(letters) and all(c.isupper() for c in letters)
        if all_caps and " " not in text and len(text) <= 5:
            return (4, -len(text))
        if any(c.islower() for c in letters) and any(c.isupper() for c in letters):
            return (3, -len(text))
        return (0, -len(text))

    best = max(spellings, key=rank)
    folded = best.casefold()
    if folded in _GEO_TITLE_WORDS:
        return _GEO_TITLE_WORDS[folded]
    return best


def normalize_catalogue_geography(value: Any) -> Optional[str]:
    """Turn a dumped geography autofill into one coverage list.

    Cell dumps repeat case variants (URBAN / Urban), the column header
    (Region), and the same comma-separated places in different orders.
    Split those lists, drop labels that are not places, and keep each
    remaining name once.
    """
    if value is None:
        return None
    if isinstance(value, dict):
        value = value.get("value") or value.get("name") or ""
    if isinstance(value, (list, tuple)):
        chunks = []
        for item in value:
            if isinstance(item, dict):
                chunks.append(str(item.get("value") or item.get("name") or ""))
            elif item is not None:
                chunks.append(str(item))
        text = ", ".join(part.strip() for part in chunks if str(part).strip())
    else:
        text = str(value).strip()
    if not text or text.casefold() in _EMPTY_PLACEHOLDERS:
        return None

    spellings: dict[str, list[str]] = {}
    order: list[str] = []
    for part in _GEO_SPLIT_RE.split(text):
        token = re.sub(r"\s+", " ", part).strip(" \t\"'`")
        if not token or token.casefold() in _EMPTY_PLACEHOLDERS:
            continue
        if token.casefold() in _GEO_LEVEL_LABELS:
            continue
        if re.fullmatch(r"[-+]?\d+(?:[.,]\d+)?", token):
            continue
        key = token.casefold()
        if key not in spellings:
            spellings[key] = []
            order.append(key)
        if token not in spellings[key]:
            spellings[key].append(token)

    if not order:
        return None
    return ", ".join(_prefer_geo_spelling(spellings[key]) for key in order)


def _is_blank(value: Any) -> bool:
    text = str(value or "").strip()
    if not text:
        return True
    return text.lower() in _EMPTY_PLACEHOLDERS


def _env_flag_on(name: str) -> bool:
    raw = (os.environ.get(name) or "").strip().lower()
    return raw in ("1", "true", "yes", "on")


def mark_metadata_warmed() -> None:
    """Record a successful warm-up so Stage 4 / warm endpoint do not double-ping."""
    global _LAST_WARM_MONOTONIC
    _LAST_WARM_MONOTONIC = time.monotonic()


def recently_warmed(*, within_sec: float = _WARM_RECENT_SEC) -> bool:
    if _LAST_WARM_MONOTONIC <= 0:
        return False
    return (time.monotonic() - _LAST_WARM_MONOTONIC) < within_sec


def _self_hosted_metadata_workers() -> int:
    """DHARA_SELF_HOSTED_METADATA_WORKERS — default 1 (serial). Clamp 1..2."""
    raw = (os.environ.get("DHARA_SELF_HOSTED_METADATA_WORKERS") or "").strip()
    if not raw:
        return 1
    try:
        return max(1, min(2, int(raw)))
    except ValueError:
        return 1


def _pdf_or_nco_busy() -> bool:
    """True when the job worker is mid PDF or NCO (shared CPU with autofill)."""
    try:
        from app.services.classification.nco_match_jobs import read_worker_status

        status = read_worker_status()
        if not status.get("fresh"):
            return False
        state = str(status.get("state") or "")
        return state.startswith("busy:pdf") or state.startswith("busy:nco")
    except Exception:
        return False


def _norm_evidence_key(key: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", str(key or "").casefold())


def _collect_evidence_keys(obj: Any, into: set[str], *, depth: int = 0) -> None:
    if depth > 6 or obj is None:
        return
    if isinstance(obj, dict):
        for key, val in obj.items():
            into.add(_norm_evidence_key(str(key)))
            _collect_evidence_keys(val, into, depth=depth + 1)
    elif isinstance(obj, (list, tuple)):
        for item in obj[:40]:
            _collect_evidence_keys(item, into, depth=depth + 1)


def _explicit_field_supported(
    field: str,
    *,
    facts: Optional[dict],
    kyds: Optional[dict],
) -> bool:
    """True when KYDS/facts expose an explicit key for last_updated / future_release."""
    allowed = (
        _EXPLICIT_LAST_UPDATED_KEYS
        if field == "last_updated"
        else _EXPLICIT_FUTURE_RELEASE_KEYS
    )
    keys: set[str] = set()
    if isinstance(kyds, dict):
        _collect_evidence_keys(kyds, keys)
        # Direct non-blank value on a known key also counts.
        for raw_key, val in kyds.items():
            if _norm_evidence_key(str(raw_key)) in allowed and not _is_blank(val):
                return True
    if isinstance(facts, dict):
        _collect_evidence_keys(facts, keys)
    return bool(keys & allowed)


def _geography_evidence_blob(
    *,
    group: Optional[dict],
    facts: Optional[dict],
    meta: Optional[dict] = None,
) -> str:
    """Title + table fact text used to validate geography tokens."""
    parts: list[str] = []
    if isinstance(group, dict):
        for key in ("file_name", "name", "title"):
            text = str(group.get(key) or "").strip()
            if text:
                parts.append(text)
        meta_title = str((group.get("metadata") or {}).get("title") or "").strip()
        if meta_title:
            parts.append(meta_title)
    if isinstance(meta, dict):
        title = str(meta.get("title") or "").strip()
        if title:
            parts.append(title)
    for title in _table_titles_for_summary(facts, group):
        parts.append(title)
    for tbl in _facts_table_snippets(facts):
        for key in ("title_context", "table_name", "geography", "coverage"):
            text = str(tbl.get(key) or "").strip()
            if text:
                parts.append(text)
        for col in tbl.get("column_names") or []:
            text = str(col or "").strip()
            if text:
                parts.append(text)
        for row in (tbl.get("sample_rows") or [])[:8]:
            if isinstance(row, dict):
                for val in row.values():
                    text = str(val or "").strip()
                    if text and len(text) <= 80:
                        parts.append(text)
            elif row is not None:
                text = str(row).strip()
                if text and len(text) <= 80:
                    parts.append(text)
    return "\n".join(parts)


def _guard_last_updated_fields(
    meta: dict,
    *,
    facts: Optional[dict],
    kyds: Optional[dict],
) -> dict:
    """Drop last_updated / future_release unless explicitly present in inputs."""
    out = dict(meta or {})
    for field in ("last_updated", "future_release"):
        if _is_blank(out.get(field)):
            out[field] = None
            continue
        if not _explicit_field_supported(field, facts=facts, kyds=kyds):
            out[field] = None
    return out


def _is_caption_like_geography(value: Any) -> bool:
    """True when a geography string looks like a truncated table/activity title."""
    text = re.sub(r"\s+", " ", str(value or "")).strip()
    if not text:
        return False
    if _CAPTION_GEO_RE.search(text):
        return True
    # Place lists are short; long single blobs are usually captions.
    if "," not in text and len(text) > 40:
        return True
    return False


def _is_safe_compact_title_place(label: str) -> bool:
    """Accept only short Delhi area forms / bare place names for compact prefill."""
    raw = re.sub(r"\s+", " ", str(label or "")).strip()
    if not raw or _is_caption_like_geography(raw):
        return False
    if is_delhi_area_short_form(raw):
        return True
    return raw.casefold() in _SAFE_COMPACT_PLACE_NAMES


def _looks_like_json_junk(value: Any) -> bool:
    """Reject empty arrays, period dict dumps, and other structured LLM junk."""
    if value is None:
        return False
    if isinstance(value, (dict, list)):
        return True
    text = str(value).strip()
    if not text:
        return False
    return bool(_JSON_JUNK_RE.search(text))


def _sanitize_compact_prose_values(metadata: dict) -> dict:
    """Keep only prose keys and drop JSON/structure junk for compact merges."""
    out: dict[str, Any] = {}
    src = metadata if isinstance(metadata, dict) else {}
    for field in COMPACT_PROSE_FIELDS:
        raw = src.get(field)
        if _is_blank(raw) or _looks_like_json_junk(raw):
            out[field] = None
            continue
        text = str(raw).strip()
        out[field] = text if text else None
    return out


def _compact_prefill_geography(
    *,
    group: Optional[dict],
    facts: Optional[dict],
    meta: Optional[dict] = None,
) -> Optional[str]:
    """Geography for compact prefill without inventing places from activity titles."""
    places: list[str] = []
    seen: set[str] = set()

    def _add(token: str) -> None:
        text = re.sub(r"\s+", " ", str(token or "")).strip()
        if not text or _is_caption_like_geography(text):
            return
        key = text.casefold()
        if key in seen:
            return
        seen.add(key)
        places.append(text)

    for tbl in _facts_table_snippets(facts):
        raw = tbl.get("geography")
        if isinstance(raw, list):
            for item in raw:
                _add(str(item))
        elif raw is not None:
            for part in str(raw).split(","):
                _add(part)

    titles = _table_titles_for_summary(facts, group)
    if isinstance(group, dict):
        for key in ("file_name", "name"):
            text = str(group.get(key) or "").strip()
            if text:
                titles.append(text)
        mt = str((group.get("metadata") or {}).get("title") or "").strip()
        if mt:
            titles.append(mt)
    if isinstance(meta, dict):
        title = str(meta.get("title") or "").strip()
        if title:
            titles.append(title)

    for place in extract_title_place_names(titles):
        if _is_safe_compact_title_place(place):
            _add(place)

    if not places:
        return None
    return normalize_catalogue_geography(", ".join(places))


def _clear_caption_like_geography(meta: dict) -> dict:
    """Drop geography that is clearly a truncated table caption (compact post-pass)."""
    out = dict(meta or {})
    geo = out.get("geography")
    if _is_blank(geo):
        out["geography"] = None
        return out
    if _is_caption_like_geography(geo):
        out["geography"] = None
        return out
    # Also drop individual caption-like tokens from a comma list.
    kept = [
        part.strip()
        for part in str(geo).split(",")
        if part.strip() and not _is_caption_like_geography(part)
    ]
    out["geography"] = normalize_catalogue_geography(", ".join(kept)) if kept else None
    return out


def _guard_geography_from_evidence(
    meta: dict,
    *,
    group: Optional[dict],
    facts: Optional[dict],
    invent_from_titles: bool = True,
) -> dict:
    """Keep title-place geography; drop unsupported Urban/Rural hallucinations."""
    out = dict(meta or {})
    geo = normalize_catalogue_geography(out.get("geography"))
    evidence = _geography_evidence_blob(group=group, facts=facts, meta=out)
    evidence_fold = evidence.casefold()
    titles = _table_titles_for_summary(facts, group)
    if isinstance(group, dict):
        for key in ("file_name", "name"):
            text = str(group.get(key) or "").strip()
            if text:
                titles.append(text)
        mt = str((group.get("metadata") or {}).get("title") or "").strip()
        if mt:
            titles.append(mt)
    title_places = extract_title_place_names(titles)
    if not invent_from_titles:
        title_places = [p for p in title_places if _is_safe_compact_title_place(p)]

    if geo:
        kept: list[str] = []
        for part in (geo.split(",") if geo else []):
            token = part.strip()
            if not token:
                continue
            folded = token.casefold()
            if folded in _URBAN_RURAL and folded not in evidence_fold:
                continue
            if invent_from_titles is False and _is_caption_like_geography(token):
                continue
            kept.append(token)
        geo = ", ".join(kept) if kept else None

    if title_places:
        # Prefer real title places when the model invented Urban/Rural only,
        # or when title places are absent from the LLM geography line.
        title_line = ", ".join(title_places)
        if not geo:
            geo = normalize_catalogue_geography(title_line)
        else:
            geo_fold = geo.casefold()
            missing = [p for p in title_places if p.casefold() not in geo_fold]
            if missing:
                geo = normalize_catalogue_geography(
                    f"{geo}, {', '.join(missing)}"
                )
            # If geography is only unsupported area types and titles have places,
            # replace with title places.
            tokens = [t.strip() for t in geo.split(",") if t.strip()] if geo else []
            if tokens and all(t.casefold() in _URBAN_RURAL for t in tokens):
                if not any(t.casefold() in evidence_fold for t in tokens):
                    geo = normalize_catalogue_geography(title_line)

    out["geography"] = geo
    return out


def _facts_cache_key_for_tables(source_file: str, tables: list, group: dict) -> str:
    """Stable key so identical table sets reuse facts within a Stage 4 run."""
    parts = [str(source_file or ""), str(group.get("file_name") or group.get("name") or "")]
    for table in tables:
        if not isinstance(table, dict):
            continue
        parts.append(
            "|".join(
                [
                    str(table.get("table_id") or table.get("id") or ""),
                    str(table.get("title") or table.get("table_name") or ""),
                    str(len(table.get("columns") or table.get("column_names") or [])),
                    str(table.get("row_count") or len(table.get("rows") or []) or ""),
                ]
            )
        )
    digest = hashlib.sha1("\n".join(parts).encode("utf-8", errors="ignore")).hexdigest()[:16]
    return f"tables::{source_file}::{digest}"


def _group_metadata_is_empty(metadata: Optional[dict], fields: Optional[list] = None) -> bool:
    """True when no *fillable* catalogue fields are set.

    `title` alone does not count — grouping often stamps a display title while
    Product / Geography / Description etc. are still blank and need Stage 4.
    """
    keys = fields if fields is not None else METADATA_FIELDS
    fillable = [f for f in keys if f != "title"]
    return not any(str((metadata or {}).get(f) or "").strip() for f in fillable)


def _kyds_data_source(kyds: Optional[dict]) -> str:
    """KYDS department/ministry — preferred agency Source, never a filename."""
    if not isinstance(kyds, dict):
        return ""
    return str(kyds.get("department") or "").strip()


_FILE_EXT_RE = re.compile(r"\.(xlsx|xls|csv|pdf|tsv|ods)(\b|$)", re.I)


def _looks_like_filename_source(value: str, known_names: Optional[set] = None) -> bool:
    """True when Source looks like a workbook/path rather than an agency name."""
    text = str(value or "").strip()
    if not text:
        return False
    lower = text.lower()
    if known_names and lower in {str(n).strip().lower() for n in known_names if n}:
        return True
    base = os.path.basename(text.replace("\\", "/"))
    if _FILE_EXT_RE.search(base):
        return True
    if "/" in text or "\\" in text:
        return True
    return False


def _resolve_data_source(
    current: Any,
    kyds: Optional[dict],
    known_filenames: Optional[set] = None,
) -> str:
    """Prefer KYDS department over empty/filename Sources; keep real agency names.

    Groups may legitimately differ — only replace missing or filename-like values.
    """
    kyds_source = _kyds_data_source(kyds)
    text = str(current or "").strip()
    if not text or _looks_like_filename_source(text, known_filenames):
        return kyds_source
    return text


def _sanitize_group_data_source(
    g: dict,
    kyds: Optional[dict],
    known_filenames: Optional[set] = None,
) -> None:
    """Fix filename-like Source on one group; leave distinct agency Sources alone."""
    meta = dict(g.get("metadata") or {})
    resolved = _resolve_data_source(meta.get("data_source"), kyds, known_filenames)
    if resolved != str(meta.get("data_source") or "").strip():
        meta["data_source"] = resolved
        g["metadata"] = meta
    catalogue = g.get("catalogue_metadata")
    if isinstance(catalogue, dict):
        cat_resolved = _resolve_data_source(catalogue.get("data_source"), kyds, known_filenames)
        if cat_resolved != str(catalogue.get("data_source") or "").strip():
            g["catalogue_metadata"] = {**catalogue, "data_source": cat_resolved}


def _known_filenames_for_group(g: dict, facts: Optional[dict] = None) -> set:
    names: set = set()
    if facts and facts.get("filename"):
        names.add(str(facts["filename"]))
    for mt in g.get("matched_tables") or []:
        t = mt.get("table") if isinstance(mt, dict) else None
        if isinstance(t, dict) and t.get("source_file"):
            names.add(str(t["source_file"]))
    for t in g.get("tables") or []:
        if isinstance(t, dict) and t.get("source_file"):
            names.add(str(t["source_file"]))
    if g.get("file_name"):
        names.add(str(g["file_name"]))
    if g.get("name"):
        names.add(str(g["name"]))
    return names


def _format_key_statistics(value: Any) -> Optional[str]:
    """Turn LLM key_statistics into catalogue-ready plain text.

    Models often dump sample_rows as a JSON array of objects; convert that into
    short bullets instead of json.dumps for the metadata textarea.
    """
    if value is None or value == "":
        return None

    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        if text[0] in "[{":
            try:
                return _format_key_statistics(_json.loads(text))
            except (_json.JSONDecodeError, TypeError, ValueError):
                return text
        return text

    if isinstance(value, dict):
        lines = []
        for key, val in value.items():
            if val is None or str(val).strip() == "":
                continue
            if isinstance(val, (dict, list)):
                nested = _format_key_statistics(val)
                if nested:
                    lines.append(f"• {key}: {nested.replace(chr(10), ' ')}")
            else:
                lines.append(f"• {key}: {val}")
        return "\n".join(lines) if lines else None

    if isinstance(value, list):
        lines = []
        for item in value[:12]:
            if isinstance(item, dict):
                label = (
                    item.get("Sub-Group")
                    or item.get("sub_group")
                    or item.get("subgroup")
                    or item.get("Category")
                    or item.get("category")
                    or item.get("Item")
                    or item.get("item")
                    or item.get("name")
                    or item.get("title")
                    or item.get("Group")
                    or item.get("group")
                )
                weight = item.get("Weight") if "Weight" in item else item.get("weight")
                parts = []
                if label is not None and str(label).strip():
                    parts.append(str(label).strip())
                group = item.get("Group") if label and "Group" in item else None
                if group is not None and str(group).strip() and str(group) != str(label):
                    parts[0] = f"{parts[0]} (Group {group})" if parts else f"Group {group}"
                if weight is not None and str(weight).strip() != "":
                    parts.append(f"weight {weight}")

                skip = {
                    "Group", "group", "Sub-Group", "sub_group", "subgroup",
                    "Category", "category", "Item", "item", "name", "title",
                    "Weight", "weight",
                }
                numeric = []
                extras = []
                for key, val in item.items():
                    if key in skip or val is None or str(val).strip() == "":
                        continue
                    try:
                        numeric.append((str(key), float(str(val).replace(",", ""))))
                    except (TypeError, ValueError):
                        extras.append(f"{key} {val}")
                if numeric:
                    first_k, first_v = numeric[0]
                    last_k, last_v = numeric[-1]
                    if first_k == last_k:
                        parts.append(f"{first_k} {first_v:g}")
                    else:
                        parts.append(f"{first_k} {first_v:g} → {last_k} {last_v:g}")
                parts.extend(extras[:3])
                if parts:
                    lines.append("• " + "; ".join(parts))
                else:
                    compact = ", ".join(f"{k}: {v}" for k, v in list(item.items())[:6])
                    if compact:
                        lines.append(f"• {compact}")
            elif item is not None and str(item).strip():
                lines.append(f"• {item}")
        return "\n".join(lines) if lines else None

    return str(value)


def _stringify_field_values(metadata: dict, fields: list) -> dict:
    """Normalize LLM field values to plain strings for form inputs."""
    out = {}
    for field in fields:
        v = metadata.get(field)
        if field == "key_statistics":
            out[field] = _format_key_statistics(v)
            continue
        if v is None or v == "":
            out[field] = None
        elif isinstance(v, (dict, list)):
            out[field] = _json.dumps(v)
        else:
            out[field] = str(v)
    return out


def _stringify_metadata_values(metadata: dict) -> dict:
    """Normalize every field to a plain string for text inputs/textareas.

    ``key_statistics`` is specially formatted as readable bullets when the LLM
    returns structured JSON instead of prose. ``geography`` is collapsed to
    distinct place and area-type names so cell dumps do not land in the field.
    """
    out = _stringify_field_values(metadata, METADATA_FIELDS)
    out["geography"] = normalize_catalogue_geography(metadata.get("geography"))
    return out


def _stringify_sdg_metadata_values(metadata: dict) -> dict:
    return _stringify_field_values(metadata, SDG_METADATA_FIELDS)


def _merge_metadata_into_empty(
    prior: dict,
    llm_meta: dict,
    *,
    prose_only: bool = False,
) -> dict:
    """Keep non-empty workbook/steward values; fill only blank fields from the LLM."""
    merged = dict(prior or {})
    fields = COMPACT_PROSE_FIELDS if prose_only else METADATA_FIELDS
    for field in fields:
        if not _is_blank(merged.get(field)):
            continue
        incoming = llm_meta.get(field) if isinstance(llm_meta, dict) else None
        if not _is_blank(incoming):
            merged[field] = incoming
    return merged


def _facts_table_snippets(facts: Optional[dict]) -> list[dict]:
    snippets: list[dict] = []
    if not isinstance(facts, dict):
        return snippets
    for sheet in facts.get("sheets") or []:
        if not isinstance(sheet, dict):
            continue
        for tbl in sheet.get("tables") or []:
            if isinstance(tbl, dict):
                snippets.append(tbl)
    return snippets


def _fallback_key_statistics(facts: Optional[dict]) -> Optional[str]:
    """Build a short bullet summary from sample rows when the LLM left the field blank."""
    lines: list[str] = []
    for tbl in _facts_table_snippets(facts)[:3]:
        title = str(tbl.get("title_context") or tbl.get("table_name") or "").strip()
        sample = tbl.get("sample_rows") or []
        if not isinstance(sample, list) or not sample:
            continue
        first = sample[0]
        if not isinstance(first, dict):
            continue
        parts = []
        for key, val in list(first.items())[:5]:
            if val is None or str(val).strip() == "":
                continue
            parts.append(f"{key}: {val}")
        if not parts:
            continue
        prefix = f"{title}: " if title else ""
        lines.append("• " + prefix + "; ".join(parts))
        if len(lines) >= 4:
            break
    return "\n".join(lines) if lines else None


def _table_titles_for_summary(
    facts: Optional[dict],
    group: Optional[dict] = None,
) -> list[str]:
    titles: list[str] = []
    for tbl in _facts_table_snippets(facts):
        name = str(tbl.get("title_context") or tbl.get("table_name") or "").strip()
        if name and name.lower() not in _EMPTY_PLACEHOLDERS and name not in titles:
            titles.append(name)
        if len(titles) >= 6:
            return titles
    if isinstance(group, dict):
        for mt in group.get("matched_tables") or []:
            table = mt.get("table") if isinstance(mt, dict) else None
            if not isinstance(table, dict):
                continue
            name = str(table.get("title") or table.get("table_name") or "").strip()
            if name and name.lower() not in _EMPTY_PLACEHOLDERS and name not in titles:
                titles.append(name)
            if len(titles) >= 6:
                break
    return titles


def _fallback_description(
    *,
    title: str,
    meta: Optional[dict] = None,
    kyds: Optional[dict],
    facts: Optional[dict],
    group: Optional[dict] = None,
) -> Optional[str]:
    """Crisp summary from KYDS (if usable) or structured metadata + table titles.

    Never copies raw extracted table ``description`` text — that is often OCR noise.
    """
    kyds = kyds if isinstance(kyds, dict) else {}
    meta = meta if isinstance(meta, dict) else {}
    kyds_desc = str(kyds.get("description") or "").strip()
    if is_usable_catalogue_description(kyds_desc):
        return crisp_catalogue_description(kyds_desc)

    titles = _table_titles_for_summary(facts, group)
    return synthesize_catalogue_summary(
        title=title,
        product=str(meta.get("product") or kyds.get("datasetName") or ""),
        category=str(meta.get("category") or ""),
        geography=str(meta.get("geography") or ""),
        frequency=str(meta.get("frequency") or ""),
        time_period=str(meta.get("time_period") or ""),
        table_titles=titles,
        table_count=len(titles),
    )


def _apply_catalogue_fallbacks(
    meta: dict,
    *,
    group: dict,
    facts: Optional[dict],
    kyds: Optional[dict],
) -> dict:
    """Ensure product / description / key_statistics / remarks are not left blank."""
    out = dict(meta or {})
    kyds = kyds if isinstance(kyds, dict) else {}
    title = str(
        out.get("title")
        or group.get("file_name")
        or group.get("name")
        or ""
    ).strip()

    if _is_blank(out.get("product")):
        product = str(kyds.get("datasetName") or "").strip()
        if not product or product.lower() in _EMPTY_PLACEHOLDERS:
            product = title
        if product:
            out["product"] = product

    # Replace blank OR unusable (gibberish / dump) descriptions with a crisp blurb.
    if not is_usable_catalogue_description(out.get("description")):
        desc = _fallback_description(
            title=title, meta=out, kyds=kyds, facts=facts, group=group,
        )
        if desc:
            out["description"] = desc
    else:
        out["description"] = crisp_catalogue_description(str(out.get("description")))

    if _is_blank(out.get("key_statistics")):
        stats = _fallback_key_statistics(facts)
        if stats:
            out["key_statistics"] = stats

    if _is_blank(out.get("remarks")):
        notes = str(kyds.get("notes") or "").strip()
        if notes and notes.lower() not in _EMPTY_PLACEHOLDERS:
            out["remarks"] = notes
        else:
            out["remarks"] = "Definitions and coverage follow the source tables."

    return out


def _prefill_structural_metadata(
    meta: dict,
    *,
    group: dict,
    facts: Optional[dict],
    kyds: Optional[dict],
) -> dict:
    """Fill blank structural catalogue fields without the LLM (compact CPU path).

    Prose fields (description / key_statistics / remarks) stay for the model
    or catalogue fallbacks. Dates stay null unless already set with evidence.
    """
    out = dict(meta or {})
    kyds = kyds if isinstance(kyds, dict) else {}
    title = str(
        out.get("title")
        or group.get("file_name")
        or group.get("name")
        or ""
    ).strip()
    if _is_blank(out.get("title")) and title:
        out["title"] = title

    if _is_blank(out.get("product")):
        product = str(kyds.get("datasetName") or "").strip()
        if not product or product.lower() in _EMPTY_PLACEHOLDERS:
            product = title
        if product:
            out["product"] = product

    known = _known_filenames_for_group(group, facts)
    out["data_source"] = _resolve_data_source(out.get("data_source"), kyds, known)

    if _is_blank(out.get("geography")):
        geo = _compact_prefill_geography(group=group, facts=facts, meta=out)
        if geo:
            out["geography"] = geo

    if _is_blank(out.get("frequency")):
        freq = str(kyds.get("updateFrequency") or "").strip()
        if freq and freq.lower() not in _EMPTY_PLACEHOLDERS:
            out["frequency"] = freq

    # Never autofill time_period on the compact path (periods dict dumps / junk).

    # Do not invent category / dates here — leave for LLM (category often blank)
    # or last_updated guards after merge.
    return out


def _fill_empty_group_metadata(
    groups: list,
    dataset_bytes_by_filename: dict,
    kyds_responses: Optional[dict],
    extractor: TableExtractor,
    standard: str = "nmds",
    cancel_check: Optional[Callable[[], bool]] = None,
) -> tuple[bool, list[dict]]:
    """Stage 4 -- LLM metadata creation per group (mirrors the notebook's
    `generate_metadata_per_group`). Only groups with no metadata (i.e. not
    matched to a row in an uploaded metadata workbook) are touched; groups
    that already carry values parsed from a metadata file are left as-is,
    per bullet 1 -- metadata-file entry stays the source of truth when the
    user provided one.

    When `standard` is `sdg`, fills UN SDG indicator fields instead of the
    catalogue sheet fields. Catalogue values are still produced when possible
    and stored on `catalogue_metadata` for push/display compatibility.

    Facts come from either:
      - uploaded Excel workbook bytes (`dataset_bytes_by_filename` + extract_excel_facts), or
      - already-extracted in-memory tables (SQL / any source without workbook bytes)
        via extract_facts_from_tables.
    KYDS responses come from Postgres via ``app.db.repositories.kyds``
    (``get_latest_responses``). They are optional context for the model:
    a missing entry does not skip autofill. Table and workbook facts are
    still enough to fill catalogue fields.

    `extractor` supplies the LLM call, built from the caller's own Settings
    key/provider (see `deps._extractor_for`) rather than a server-side env var.

    ``cancel_check`` when provided should return True if the client aborted;
    remaining groups are skipped while already-filled groups are kept.

    Returns `(skipped_no_key, errors)` where `errors` lists per-group failures
    as `{group, error}` so the UI can explain why fields are still empty and
    let the user fill them in manually.
    """
    # Empty KYDS still flows through source cleanup and the LLM. Callers
    # keep reporting `kyds_missing` separately so the form can be offered.
    kyds_responses = kyds_responses or {}

    def _cancelled() -> bool:
        if cancel_check is None:
            return False
        try:
            return bool(cancel_check())
        except Exception:
            return False

    use_sdg = str(standard or "nmds").lower() == "sdg"

    def _group_tables(g: dict) -> list:
        matched = [mt["table"] for mt in g.get("matched_tables", []) if mt.get("table")]
        if matched:
            return matched
        # PDF grouping shape uses a flat `tables` list until the client
        # normalizes to matched_tables for BatchReview / batch-push.
        return [t for t in (g.get("tables") or []) if isinstance(t, dict)]

    def _is_empty(g: dict) -> bool:
        if use_sdg:
            # Prefer dedicated concept blob when present; otherwise treat
            # metadata keyed by SDG labels as the fill target.
            concept_meta = g.get("concept_metadata")
            if isinstance(concept_meta, dict) and concept_meta:
                return _group_metadata_is_empty(concept_meta, SDG_METADATA_FIELDS)
            return _group_metadata_is_empty(g.get("metadata"), SDG_METADATA_FIELDS)
        return _group_metadata_is_empty(g.get("metadata"), METADATA_FIELDS)

    def _needs_llm_fill(g: dict) -> bool:
        """True when any priority catalogue field is still blank.

        Grouping stamps a title, and KYDS (or a filename) may already occupy
        Source. Neither of those should block Stage 4 when a Settings key is
        present. Existing non-empty workbook values are kept; the LLM only
        fills empty priority fields (product, description, key_statistics, …).
        """
        if not _group_tables(g):
            return False
        if use_sdg:
            return _is_empty(g)
        meta = g.get("metadata") or {}
        return any(_is_blank(meta.get(f)) for f in _PRIORITY_FILL_FIELDS)

    # Decide before KYDS source injection as well as after a previous pass
    # that only wrote Source. Either way, Source alone must not skip the LLM.
    fill_ids = {i for i, g in enumerate(groups) if _needs_llm_fill(g)}

    # Replace filename-like Sources with KYDS department; leave real agency
    # names alone so groups can still differ when appropriate.
    for g in groups:
        _sanitize_group_data_source(g, kyds_responses, _known_filenames_for_group(g))

    if not fill_ids:
        return False, []
    if extractor.skip_llm:
        return True, []

    # Don't compete with PDF/NCO on the same cores.
    if _pdf_or_nco_busy():
        waiting = {
            "index": -1,
            "group": "all",
            "error": "waiting for the current file to finish",
            "waiting": True,
            "code": "waiting_for_file",
        }
        _log.info("Stage 4 autofill deferred: PDF/NCO worker busy")
        return False, [waiting]

    run_t0 = time.monotonic()
    ram_start = _available_ram_mb()
    model_load_pings = 0
    sum_group_wall_sec = 0.0
    sum_facts_ms = 0.0
    group_wall_by_gi: dict[int, float] = {}

    # Build facts serially (openpyxl / shared cache), then run LLM calls in
    # parallel. Same per-group outcomes as the old sequential loop.
    facts_cache: dict = {}
    jobs: list[tuple[int, dict, dict]] = []  # (gi, group, facts)
    err_by_gi: dict[int, dict] = {}
    for gi in sorted(fill_ids):
        if _cancelled():
            err_by_gi[gi] = {
                "index": gi,
                "group": groups[gi].get("file_name") or groups[gi].get("name") or "Untitled group",
                "error": "Cancelled",
                "cancelled": True,
            }
            continue
        g = groups[gi]
        tables = _group_tables(g)
        if not tables:
            continue
        group_label = g.get("file_name") or g.get("name") or "Untitled group"
        source_file = tables[0].get("source_file") or group_label or "extracted"
        content = (dataset_bytes_by_filename or {}).get(source_file)
        facts_t0 = time.monotonic()
        try:
            if content:
                cache_key = f"excel::{source_file}"
                if cache_key not in facts_cache:
                    facts_cache[cache_key] = extract_excel_facts(content, source_file)
                facts = facts_cache[cache_key]
            else:
                cache_key = _facts_cache_key_for_tables(source_file, tables, g)
                if cache_key not in facts_cache:
                    facts_cache[cache_key] = extract_facts_from_tables(tables, source_file)
                facts = facts_cache[cache_key]
            facts_ms = round((time.monotonic() - facts_t0) * 1000.0, 1)
            g["_stage4_facts_ms"] = facts_ms
            sum_facts_ms += facts_ms
            jobs.append((gi, g, facts))
        except Exception as e:
            msg = str(e).strip() or e.__class__.__name__
            _log.warning("Stage 4 facts build failed for group %s: %s", group_label, msg)
            err_by_gi[gi] = {"index": gi, "group": group_label, "error": msg}

    self_hosted = bool(getattr(extractor, "_self_hosted", False))
    chat_model = resolve_chat_model(
        provider="self-hosted" if self_hosted else getattr(extractor, "_raw_provider", None),
        model=getattr(extractor, "model_override", None),
        base_url=getattr(extractor, "base_url", None),
    )
    compact = (not use_sdg) and use_compact_metadata_prompt(
        self_hosted=self_hosted, model=chat_model,
    )

    # Optional warm-up (default off): once per run / recent window, not while busy.
    if (
        jobs
        and self_hosted
        and _env_flag_on("DHARA_METADATA_WARMUP")
        and not recently_warmed()
        and not _pdf_or_nco_busy()
        and not _cancelled()
    ):
        avail = _available_ram_mb()
        if avail is None or avail >= _WARMUP_MIN_AVAILABLE_RAM_MB:
            try:
                warm_deadline = time.monotonic() + 60.0
                extractor._complete(
                    "ping",
                    1,
                    temperature=0.0,
                    deadline_monotonic=warm_deadline,
                )
                mark_metadata_warmed()
                model_load_pings += 1
                _log.info(
                    "Stage 4 warm-up completed model=%s available_ram_mb=%s",
                    chat_model,
                    avail,
                )
            except Exception as e:
                _log.info("Stage 4 warm-up skipped/failed: %s", e)
        else:
            _log.info("Stage 4 warm-up skipped: low_ram available_ram_mb=%s", avail)
    elif jobs and self_hosted and recently_warmed():
        _log.info("Stage 4 warm-up skipped: recently_warmed")

    def _apply_llm_fill(gi: int, g: dict, facts: dict) -> Optional[dict]:
        """Run one group's LLM fill. Returns an error dict on failure, else None.

        Mutates only `g` (unique per index), so concurrent workers do not race.
        """
        group_label = g.get("file_name") or g.get("name") or "Untitled group"
        if _cancelled():
            return {
                "index": gi,
                "group": group_label,
                "error": "Cancelled",
                "cancelled": True,
            }
        deadline = time.monotonic() + _STAGE4_GROUP_DEADLINE_SEC
        group_t0 = time.monotonic()
        try:
            if use_sdg:
                llm_output = generate_sdg_metadata_with_llm(
                    facts,
                    kyds=kyds_responses,
                    complete_fn=extractor._complete,
                    deadline_monotonic=deadline,
                )
                sdg_meta = _stringify_sdg_metadata_values(parse_llm_sdg_metadata_output(llm_output))
                g["concept_metadata"] = sdg_meta
                # Drive the metadata page grid from SDG fields when that
                # standard is selected; keep any prior catalogue values aside.
                prior = g.get("metadata") or {}
                if any(prior.get(f) for f in METADATA_FIELDS):
                    g["catalogue_metadata"] = {
                        f: prior.get(f) for f in METADATA_FIELDS if prior.get(f)
                    }
                g["metadata"] = sdg_meta
                g["_llm_filled"] = True
                g["_llm_filled_fields"] = [
                    f for f in SDG_METADATA_FIELDS if str(sdg_meta.get(f) or "").strip()
                ]
                filled_fields = list(g["_llm_filled_fields"])
            else:
                original_prior = dict(g.get("metadata") or {})
                prior = dict(original_prior)
                if compact:
                    prior = _prefill_structural_metadata(
                        prior, group=g, facts=facts, kyds=kyds_responses,
                    )
                llm_output = generate_metadata_with_llm(
                    facts,
                    kyds=kyds_responses,
                    complete_fn=extractor._complete,
                    compact=compact,
                    deadline_monotonic=deadline,
                )
                try:
                    parsed = parse_llm_metadata_output(llm_output)
                except ValueError:
                    # Compact prose JSON can be messy on tiny models — still
                    # keep structural prefill and catalogue fallbacks.
                    if not compact:
                        raise
                    parsed = {}
                if compact:
                    # Drop non-prose keys and structured junk before stringify
                    # can pretty-print period dicts into key_statistics.
                    llm_meta = _stringify_metadata_values(
                        _sanitize_compact_prose_values(parsed)
                    )
                else:
                    llm_meta = _stringify_metadata_values(parsed)
                meta = _merge_metadata_into_empty(
                    prior, llm_meta, prose_only=compact,
                )
                # Prior autofill may already have stored the raw cell dump.
                # Collapse it even when the field is no longer blank.
                meta["geography"] = normalize_catalogue_geography(meta.get("geography"))
                if compact:
                    # Model may still emit JSON junk into prose; wipe before fallbacks.
                    for field in COMPACT_PROSE_FIELDS:
                        if _looks_like_json_junk(meta.get(field)):
                            meta[field] = None
                meta = _apply_catalogue_fallbacks(
                    meta, group=g, facts=facts, kyds=kyds_responses,
                )
                meta = _guard_last_updated_fields(
                    meta, facts=facts, kyds=kyds_responses,
                )
                meta = _guard_geography_from_evidence(
                    meta,
                    group=g,
                    facts=facts,
                    invent_from_titles=not compact,
                )
                if compact:
                    meta = _clear_caption_like_geography(meta)
                    # Autofill must not write time_period; keep steward/workbook only.
                    if _is_blank(original_prior.get("time_period")):
                        meta["time_period"] = None
                known = _known_filenames_for_group(g, facts)
                meta["data_source"] = _resolve_data_source(
                    meta.get("data_source"), kyds_responses, known,
                )
                g["metadata"] = meta
                g["_llm_filled"] = True
                g["_llm_filled_fields"] = [
                    f for f in METADATA_FIELDS
                    if not _is_blank(meta.get(f)) and _is_blank(original_prior.get(f))
                ]
                filled_fields = list(g["_llm_filled_fields"])
            # Keep a display name when the client sent PDF-style groups.
            if not g.get("file_name") and g.get("name"):
                g["file_name"] = g["name"]
            stats = dict(getattr(extractor, "_last_complete_stats", None) or {})
            group_wall = round(time.monotonic() - group_t0, 3)
            group_wall_by_gi[gi] = group_wall
            _log.info(
                "Stage 4 group timing id=%s label=%s facts_ms=%s llm_elapsed_sec=%s "
                "ttfb_sec=%s prompt_tokens=%s completion_tokens=%s format_level=%s "
                "format_cache_hit=%s format_step_down=%s truncation_retry=%s "
                "filled_fields=%s wall_sec=%s",
                gi,
                group_label,
                g.get("_stage4_facts_ms"),
                stats.get("elapsed_sec"),
                stats.get("ttfb_sec"),
                stats.get("prompt_tokens"),
                stats.get("completion_tokens"),
                stats.get("format_level"),
                stats.get("format_cache_hit"),
                stats.get("format_step_down"),
                stats.get("truncation_retry"),
                filled_fields,
                group_wall,
            )
            return None
        except Exception as e:
            msg = str(e).strip() or e.__class__.__name__
            stats = dict(getattr(extractor, "_last_complete_stats", None) or {})
            group_wall = round(time.monotonic() - group_t0, 3)
            group_wall_by_gi[gi] = group_wall
            _log.warning(
                "Stage 4 LLM metadata generation failed for group %s: %s "
                "(format_level=%s truncation_retry=%s wall_sec=%s)",
                group_label,
                msg,
                stats.get("format_level"),
                stats.get("truncation_retry"),
                group_wall,
            )
            return {"index": gi, "group": group_label, "error": msg}

    if jobs:
        # Local/Ollama: serial by default. Opt-in workers via env (clamped 1..2).
        # Cloud: parallel up to _STAGE4_MAX_WORKERS.
        if self_hosted:
            workers = min(_self_hosted_metadata_workers(), len(jobs))
        else:
            workers = min(_STAGE4_MAX_WORKERS, len(jobs))
        _log.info(
            "Stage 4 run start groups=%s self_hosted=%s workers=%s model=%s "
            "compact=%s available_ram_mb=%s",
            len(jobs),
            self_hosted,
            workers,
            chat_model,
            compact,
            ram_start,
        )
        if workers <= 1:
            for gi, g, facts in jobs:
                if _cancelled():
                    err_by_gi[gi] = {
                        "index": gi,
                        "group": g.get("file_name") or g.get("name") or "Untitled group",
                        "error": "Cancelled",
                        "cancelled": True,
                    }
                    continue
                err = _apply_llm_fill(gi, g, facts)
                if err:
                    err_by_gi[gi] = err
        else:
            with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
                futures = {}
                for gi, g, facts in jobs:
                    if _cancelled():
                        err_by_gi[gi] = {
                            "index": gi,
                            "group": g.get("file_name") or g.get("name") or "Untitled group",
                            "error": "Cancelled",
                            "cancelled": True,
                        }
                        continue
                    futures[pool.submit(_apply_llm_fill, gi, g, facts)] = gi
                for future in concurrent.futures.as_completed(futures):
                    err = future.result()
                    if err:
                        err_by_gi[int(err["index"])] = err

    # Preserve ascending group-index order (matches the old sequential loop).
    errors = [err_by_gi[i] for i in sorted(err_by_gi)]

    # Final pass: strip any filename Sources the model still leaked in.
    for g in groups:
        _sanitize_group_data_source(g, kyds_responses, _known_filenames_for_group(g))
        g.pop("_stage4_facts_ms", None)

    sum_group_wall_sec = round(sum(group_wall_by_gi.values()), 3)
    run_wall_sec = round(time.monotonic() - run_t0, 3)
    overhead_sec = round(max(0.0, run_wall_sec - sum_group_wall_sec), 3)
    ram_end = _available_ram_mb()
    _log.info(
        "Stage 4 run done wall_sec=%s sum_group_wall_sec=%s overhead_sec=%s "
        "sum_facts_ms=%s groups=%s errors=%s available_ram_mb_start=%s "
        "available_ram_mb_end=%s warm_pings=%s",
        run_wall_sec,
        sum_group_wall_sec,
        overhead_sec,
        round(sum_facts_ms, 1),
        len(jobs),
        len(errors),
        ram_start,
        ram_end,
        model_load_pings,
    )
    return False, errors
