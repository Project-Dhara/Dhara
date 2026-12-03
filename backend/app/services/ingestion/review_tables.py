"""Canonical review-table shape for Console / PdfReview (PDF, Excel, CSV)."""
from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

BATCH_META_KEY = "__batch_meta__"
PROVENANCE_KEY = "__provenance"
PROVENANCE_FIELDS = (
    "source_type",
    "source_filename",
    "source_file",
    "source_file_id",
    "sheet",
    "batch_id",
    "source_location",
)


def batch_meta_from_result(result: Optional[Dict[Any, Any]]) -> Dict[str, Any]:
    if not isinstance(result, dict):
        return {}
    meta = result.get(BATCH_META_KEY)
    return meta if isinstance(meta, dict) else {}


def result_pages_only(result: Optional[Dict[Any, Any]]) -> Dict[Any, Any]:
    if not isinstance(result, dict):
        return {}
    return {k: v for k, v in result.items() if k != BATCH_META_KEY}


def count_tables_in_result(result: Optional[Dict[Any, Any]]) -> int:
    """Count extracted tables in a page-keyed job ``result`` (excludes batch meta)."""
    pages = result_pages_only(result)
    total = 0
    for page in pages.values():
        if not isinstance(page, dict):
            continue
        tables = page.get("tables") or []
        if isinstance(tables, list):
            total += len(tables)
    return total


def source_location_label(table: Dict[str, Any]) -> Optional[str]:
    """Human-readable source location for review cards."""
    st = (table.get("source_type") or "").lower()
    sheet = (table.get("sheet") or "").strip()
    if st == "pdf":
        page = table.get("page")
        if page is not None and str(page).strip():
            return f"Page {page}"
        return None
    # Prefer sheet whenever present (Excel/CSV, including LLM-validated tables
    # that keep sheet but may omit / mistype source_type briefly).
    if sheet:
        return f"Sheet {sheet}"
    if st == "csv":
        return "CSV rows"
    if st == "excel":
        return None
    return None


def enrich_table_for_review(
    table: Dict[str, Any],
    *,
    table_id: str,
    page_key: Any,
    source_filename: Optional[str] = None,
    source_file_id: Optional[str] = None,
    batch_id: Optional[str] = None,
) -> Dict[str, Any]:
    out = {
        **table,
        "table_id": table_id,
        # Alias used at publish / catalogue — same human-readable id.
        "dataset_id": table.get("dataset_id") or table_id,
        "page": table.get("page", page_key),
    }
    if source_filename and not out.get("source_filename"):
        out["source_filename"] = source_filename
    if source_file_id and not out.get("source_file_id"):
        out["source_file_id"] = source_file_id
    if batch_id and not out.get("batch_id"):
        out["batch_id"] = batch_id
    loc = source_location_label(out)
    if loc:
        out["source_location"] = loc
    # Refresh review rollup on read so older false positives (role==unknown
    # alone, frequency-stack Sl.No. (2) flags, hash.pdf titles) clear without
    # re-extract.
    try:
        from app.services.extraction.pdf.confidence_validation.normalize import (
            derive_human_review_needed,
        )
        from app.services.extraction.pdf.confidence_validation.table_confidence import (
            dedupe_column_names,
        )
        from app.services.extraction.pdf.confidence_validation.title_infer import (
            title_looks_like_gibberish,
        )

        cols = out.get("columns")
        if isinstance(cols, list) and cols:
            repaired = []
            for c in cols:
                repaired.append(dict(c) if isinstance(c, dict) else c)
            out["columns"] = dedupe_column_names(repaired)
        # Drop content-hash / opaque upload filenames used as titles.
        # Keep trusted layout in-grid banners (long bilingual chap10 captions).
        if (
            title_looks_like_gibberish(out.get("title"))
            and str(out.get("title_source") or "") != "heuristic_in_grid_banner"
        ):
            out["title"] = None
            if str(out.get("title_source") or "").startswith("heuristic"):
                out["title_source"] = "cleared_unusable"
        needed, reason = derive_human_review_needed(out)
        out["human_review_needed"] = bool(needed)
        out["human_review_reason"] = reason
    except Exception:
        pass
    return out


def flatten_job_result_to_review_tables(
    job: Dict[str, Any],
    *,
    default_filename: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """Flatten page-keyed extraction result into review tables (with reviews merged)."""
    from app.services.ingestion.table_ids import parse_batch_page_key

    reviews = dict(job.get("reviews") or {})
    deleted = set(job.get("deleted_table_ids") or [])
    result = result_pages_only(job.get("result"))
    batch_id = job.get("job_id")
    filename = default_filename or job.get("filename")
    meta = batch_meta_from_result(job.get("result"))
    batch_files = list(meta.get("batch_files") or job.get("batch_files") or [])
    tables: List[Dict[str, Any]] = []
    for page_num in sorted(result.keys(), key=lambda k: int(k) if str(k).isdigit() else str(k)):
        page_tables = (result.get(page_num) or {}).get("tables") or []
        for idx, t in enumerate(page_tables):
            file_index, _phys = parse_batch_page_key(page_num)
            src_name = t.get("source_filename") or t.get("source_file") or filename
            src_type = t.get("source_type") or job.get("source_type") or "pdf"
            if file_index is not None and 0 <= file_index < len(batch_files):
                entry = batch_files[file_index] or {}
                src_name = entry.get("filename") or src_name
                src_type = entry.get("source_type") or src_type
            table_id = str(t.get("table_id") or t.get("dataset_id") or "").strip()
            if not table_id:
                table_id = f"{page_num}-{idx}"
            if table_id in deleted:
                continue
            # Also honor legacy deletes keyed by opaque page-index ids.
            legacy_id = f"{page_num}-{idx}"
            if legacy_id in deleted:
                continue
            merged = enrich_table_for_review(
                {
                    **t,
                    **reviews.get(table_id, {}),
                    **reviews.get(legacy_id, {}),
                    # Always stamp source_type so Preview can hide PDF-only
                    # reference UI (snapshot / original extraction) for Excel/CSV.
                    "source_type": src_type,
                },
                table_id=table_id,
                page_key=page_num,
                source_filename=src_name,
                source_file_id=t.get("source_file_id"),
                batch_id=t.get("batch_id") or batch_id,
            )
            tables.append(merged)
    return tables


def provenance_from_table(table: Dict[str, Any]) -> Dict[str, Any]:
    """Fields needed to reopen Excel/PDF/CSV tables correctly in Preview."""
    out: Dict[str, Any] = {}
    for key in PROVENANCE_FIELDS:
        value = table.get(key)
        if value is None:
            continue
        if isinstance(value, str) and not value.strip():
            continue
        out[key] = value
    return out


def infer_job_source_type(job: Optional[Dict[str, Any]]) -> str:
    """Best-effort source type when a persisted row has no provenance."""
    job = job or {}
    st = str(job.get("source_type") or "").strip().lower()
    if st in ("pdf", "excel", "csv"):
        return st
    name = str(job.get("filename") or "").rsplit("/", 1)[-1].lower()
    if name.endswith((".xlsx", ".xls", ".xlsm")):
        return "excel"
    if name.endswith(".csv"):
        return "csv"
    if name.endswith(".pdf"):
        return "pdf"
    return "pdf" if st in ("", "batch") else st or "pdf"


def merge_persisted_with_result_provenance(
    persisted: List[Dict[str, Any]],
    job: Optional[Dict[str, Any]] = None,
    *,
    result_tables: Optional[List[Dict[str, Any]]] = None,
) -> List[Dict[str, Any]]:
    """Rebuild Preview rows from ``pdf_tables``, restoring Excel/PDF provenance.

    After Continue, ``pdf_tables`` is the working copy. Extraction JSON may still
    hold per-table source_type / sheet / filename — merge those when the
    persisted row was saved without ``__provenance``.
    """
    job = job or {}
    deleted = {str(x) for x in (job.get("deleted_table_ids") or []) if x is not None}
    by_id = {
        str(t.get("table_id") or ""): t
        for t in (result_tables or [])
        if isinstance(t, dict) and t.get("table_id")
    }
    default_type = infer_job_source_type(job)
    default_name = job.get("filename")
    out: List[Dict[str, Any]] = []
    seen: set[str] = set()
    for raw in persisted or []:
        if not isinstance(raw, dict):
            continue
        row = dict(raw)
        tid = str(row.get("table_id") or "")
        if tid and tid in deleted:
            continue
        src = by_id.get(tid) or {}
        for key in PROVENANCE_FIELDS:
            if row.get(key) in (None, "") and src.get(key) not in (None, ""):
                row[key] = src[key]
        st = str(row.get("source_type") or "").strip().lower()
        if st in ("", "batch"):
            row["source_type"] = default_type
        if not row.get("source_filename") and default_name:
            row["source_filename"] = default_name
        if not row.get("source_file") and row.get("source_filename"):
            row["source_file"] = row["source_filename"]
        loc = source_location_label(row)
        if loc:
            row["source_location"] = loc
        out.append(row)
        if tid:
            seen.add(tid)
    # Append newly extracted tables (e.g. after "Upload additional") that were
    # never persisted via Continue — otherwise Preview only shows the first file.
    for tid, src in by_id.items():
        if not tid or tid in deleted or tid in seen:
            continue
        row = dict(src)
        st = str(row.get("source_type") or "").strip().lower()
        if st in ("", "batch"):
            row["source_type"] = default_type
        if not row.get("source_filename") and default_name:
            row["source_filename"] = default_name
        if not row.get("source_file") and row.get("source_filename"):
            row["source_file"] = row["source_filename"]
        loc = source_location_label(row)
        if loc:
            row["source_location"] = loc
        out.append(row)
        seen.add(tid)
    return out


def namespace_page_key(file_index: int, page_key: Any) -> str:
    return f"__f{file_index}__{page_key}"


def merge_file_result_into_batch(
    batch_result: Dict[Any, Any],
    file_index: int,
    file_result: Dict[Any, Any],
    *,
    source_filename: str,
    source_file_id: str,
    source_type: str,
) -> None:
    """Merge one file's page-keyed result into a batch aggregate (in place)."""
    for page_key, page in (file_result or {}).items():
        ns_key = namespace_page_key(file_index, page_key)
        tables = []
        for t in page.get("tables") or []:
            tables.append(
                {
                    **t,
                    "source_type": t.get("source_type") or source_type,
                    "source_filename": source_filename,
                    "source_file": source_filename,
                    "source_file_id": source_file_id,
                }
            )
        batch_result[ns_key] = {**(page or {}), "tables": tables}


def attach_batch_meta(result: Dict[Any, Any], meta: Dict[str, Any]) -> Dict[Any, Any]:
    out = dict(result or {})
    out[BATCH_META_KEY] = meta
    return out
