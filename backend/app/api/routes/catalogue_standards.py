"""Excel/SQL extraction, matching, metadata autofill, catalogue push, and
classification/NCO routes."""
import asyncio
import base64
import concurrent.futures
import json as _json
from typing import Optional

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import Response
from sqlalchemy.orm import Session

from app.api.dependencies import (
    CurrentUser,
    _extractor_for,
    get_db,
    require_user,
    require_user_email,
)
from app.core.permissions import MUTATING_ROLES, READ_ROLES, require_roles
from app.db.repositories import kyds as kyds_repo
from app.db.repositories import pdf_jobs as pdf_jobs_repo
from app.db.session import dbapi_connection, session_scope
from app.services.catalogue.group_export import build_group_download_zip
from app.services.catalogue.query import (
    get_catalogue_group as query_catalogue_group,
    list_catalogue_datasets as query_catalogue_datasets,
    list_catalogue_groups as query_catalogue_groups,
)
from app.storage.upload_archive import archive_upload_bytes
from app.services.classification.classifications import (
    _is_occupation_name,
    get_definition_facts,
    get_metadata_group_classifications,
    get_recent_classification_columns,
    update_metadata_group_classification_column,
)
from app.services.classification.nco_aliases import (
    clear_learned_nco_aliases,
    delete_nco_alias,
    list_nco_aliases,
    upsert_nco_aliases,
)
from app.services.datasets.datasets import push_to_catalogue
from app.services.grouping.matching import match_tables_to_metadata
from app.services.standards.classification_standards import (
    create_generic_standard as create_generic_classification_standard,
    create_standard as create_classification_standard,
    delete_standard as delete_classification_standard,
    ensure_bundled_nco_standard as ensure_bundled_classification_standard,
    ensure_selected_loaded as ensure_classification_standard_loaded,
    list_standards as list_classification_standards,
    select_standard as select_classification_standard,
)
from app.services.standards.reference_standards import list_reference_standards
from app.storage.object_store import (
    upload_excel_to_gcs as _upload_excel_to_gcs,
    upload_original_sheet_to_gcs as _upload_original_sheet_to_gcs,
    upload_table_excel_to_gcs as _upload_table_excel_to_gcs,
)
from app.services.metadata.metadata_excel import parse_metadata_workbook, parse_concept_file
from app.services.metadata.metadata_fill import (
    METADATA_FIELDS,
    SDG_METADATA_FIELDS,
    _fill_empty_group_metadata,
    _group_metadata_is_empty,
)
from app.services.ingestion.wizard.original_sheet_export import extract_sheet_with_formatting_from_bytes
from app.services.ingestion.wizard.sql_extract import extract_tables_from_sql
from app.services.ingestion.wizard.table_export import table_to_excel_bytes
from app.services.metadata.table_id_title import _catalogue_table_title, _validate_tables
from app.schemas.catalogue import (
    ConfirmationLogRequest,
    FillDefinitionsRequest,
    MatchLgdRequest,
    MatchOccupationsRequest,
    NcoAliasesRequest,
)

router = APIRouter(tags=["Catalogue"])
@router.post("/api/catalogue/fill-definitions")
async def fill_definitions(
    request: Request,
    body: FillDefinitionsRequest,
    user_email: str = Depends(require_user_email),
    db: Session = Depends(get_db),
):
    """Fill classification definitions from values + catalogue/excel facts.
    Occupation columns are skipped by default (NCO matching owns those).
    Pass allow_occupation=true when no classification standard is selected and
    the steward chooses Fill with AI as a fallback.

    Returns partial per-column maps when some LLM batches fail; see ``errors``.
    """
    import time

    from app.services.llm_client import resolve_chat_model
    from app.services.metadata.definitions_llm import (
        DEFINITION_COLUMN_DEADLINE_SEC,
        fill_classification_definitions,
        resolve_definitions_compact,
    )

    data = body.model_dump()
    columns = data.get("columns") or []
    if not isinstance(columns, list):
        raise HTTPException(400, "columns must be a list")
    allow_occupation = bool(data.get("allow_occupation"))
    extractor = _extractor_for(request, user_email, db=db)
    if extractor.skip_llm:
        raise HTTPException(400, "Configure an LLM key in Settings to fill definitions.")

    self_hosted = bool(getattr(extractor, "_self_hosted", False))
    chat_model = resolve_chat_model(
        provider="self-hosted" if self_hosted else getattr(extractor, "_raw_provider", None),
        model=getattr(extractor, "model_override", None),
        base_url=getattr(extractor, "base_url", None),
    )
    compact = resolve_definitions_compact(self_hosted=self_hosted, model=chat_model)

    def _run():
        with session_scope() as session:
            out: dict = {}
            errors: list = []
            facts_by_id: dict = {}
            for col in columns:
                name = (col.get("name") or "").strip()
                if not name:
                    continue
                if not allow_occupation and _is_occupation_name(name):
                    continue
                values = [str(v) for v in (col.get("values") or []) if v is not None and str(v).strip()]
                if not values:
                    continue
                mid = col.get("metadata_id")
                if mid not in facts_by_id:
                    facts_by_id[mid] = get_definition_facts(dbapi_connection(session), mid)
                deadline = time.monotonic() + DEFINITION_COLUMN_DEADLINE_SEC
                try:
                    defs, batch_errors = fill_classification_definitions(
                        extractor._complete,
                        name,
                        values,
                        facts_by_id[mid],
                        compact=compact,
                        deadline_monotonic=deadline,
                    )
                    if defs:
                        out[name] = defs
                    errors.extend(batch_errors)
                except Exception as e:
                    # Column-level unexpected failure: keep any prior columns;
                    # do not invent an empty map that hides the error.
                    msg = str(e).strip() or e.__class__.__name__
                    errors.append({"column": name, "error": msg})
            return out, errors

    definitions, errors = await asyncio.to_thread(_run)
    return {"definitions": definitions, "errors": errors}


@router.get("/api/catalogue/classification-standards")
async def get_classification_standards(user_email: str = Depends(require_user_email)):
    """List classification standards (uploads + bundled NCO 2015)."""

    def _run():
        with session_scope() as session:
            # Re-check in case backend NCO data appeared after first schema init.
            ensure_bundled_classification_standard(dbapi_connection(session))
            return list_classification_standards(dbapi_connection(session))

    standards = await asyncio.to_thread(_run)
    # Read-only bundled code lists (LGD). Kept out of ``standards`` so NCO selection is unaffected.
    reference_standards = await asyncio.to_thread(list_reference_standards)
    from app.services.classification.taxonomy_flags import classification_flags_payload

    return {
        "standards": standards,
        "reference_standards": reference_standards,
        "flags": classification_flags_payload(),
    }


@router.post("/api/catalogue/classification-standards/preview")
async def preview_classification_standard(
    file: UploadFile = File(...),
    user_email: str = Depends(require_user_email),
):
    """Preview CSV columns for convert-spec mapping (flag on only)."""
    from app.services.classification.taxonomy_flags import generic_taxonomy_enabled
    from app.services.standards.generic_csv import preview_concordance_csv

    if not generic_taxonomy_enabled():
        raise HTTPException(409, "Generic taxonomy preview requires DHARA_GENERIC_TAXONOMY=1")
    raw = await file.read()
    if not raw:
        raise HTTPException(400, "Empty file")
    try:
        return await asyncio.to_thread(preview_concordance_csv, raw)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e


@router.post("/api/catalogue/classification-standards")
async def upload_classification_standard(
    name: str = Form(...),
    file: UploadFile = File(...),
    description: str = Form(""),
    select: str = Form("true"),
    taxonomy_mapping: str = Form(""),
    user_email: str = Depends(require_user_email),
):
    """Upload a classification CSV, name it, and optionally select it for Classify.

    When ``taxonomy_mapping`` is a JSON array of ordered levels (flag on), creates
    a generic convert-spec standard. Otherwise requires NCO column layout.
    """
    import json as _json

    from app.services.classification.taxonomy_flags import generic_taxonomy_enabled

    raw = await file.read()
    if not raw:
        raise HTTPException(400, "Empty file")
    fname = file.filename or "classification.csv"
    if not fname.lower().endswith(".csv"):
        raise HTTPException(400, "Upload a .csv file")
    archive_upload_bytes(fname, raw)
    do_select = str(select).strip().lower() not in ("0", "false", "no")

    mapping = None
    if (taxonomy_mapping or "").strip():
        try:
            mapping = _json.loads(taxonomy_mapping)
        except Exception as e:
            raise HTTPException(400, f"taxonomy_mapping must be JSON: {e}") from e
        if not isinstance(mapping, list) or not mapping:
            raise HTTPException(400, "taxonomy_mapping must be a non-empty JSON array")

    def _run():
        with session_scope() as session:
            conn = dbapi_connection(session)
            if mapping is not None:
                if not generic_taxonomy_enabled():
                    raise ValueError("Generic taxonomy upload requires DHARA_GENERIC_TAXONOMY=1")
                return create_generic_classification_standard(
                    conn,
                    name=name,
                    csv_bytes=raw,
                    mapping=mapping,
                    original_filename=fname,
                    description=description or None,
                    uploaded_by=user_email,
                    select=do_select,
                )
            return create_classification_standard(
                conn,
                name=name,
                csv_bytes=raw,
                original_filename=fname,
                description=description or None,
                uploaded_by=user_email,
                select=do_select,
            )

    try:
        standard = await asyncio.to_thread(_run)
    except ValueError as e:
        raise HTTPException(400, str(e))
    except Exception as e:
        raise HTTPException(500, f"Failed to store classification standard: {e}")
    return {"standard": standard}


@router.post("/api/catalogue/classification-standards/{standard_id}/select")
async def select_classification_standard_route(
    standard_id: int,
    user_email: str = Depends(require_user_email),
):
    """Make this uploaded standard the active source for occupation matching."""

    def _run():
        with session_scope() as session:
            return select_classification_standard(dbapi_connection(session), standard_id)

    try:
        result = await asyncio.to_thread(_run)
    except ValueError as e:
        raise HTTPException(404, str(e))
    return result


@router.delete("/api/catalogue/classification-standards/{standard_id}")
async def delete_classification_standard_route(
    standard_id: int,
    user_email: str = Depends(require_user_email),
):
    def _run():
        with session_scope() as session:
            return delete_classification_standard(dbapi_connection(session), standard_id)

    try:
        result = await asyncio.to_thread(_run)
    except ValueError as e:
        raise HTTPException(404, str(e))
    return result


@router.post("/api/catalogue/match-nco")
async def match_nco(
    request: Request,
    body: MatchOccupationsRequest,
    user_email: str = Depends(require_user_email),
    db: Session = Depends(get_db),
):
    """Match occupation labels to NCO 2015 occupation codes from the selected standard.

    Local hybrid retrieval scores the whole list. The chat model is used only
    for a few ambiguous rows, and only to choose among retrieved codes.

    On desktop (``DHARA_DESKTOP=1``) returns a ``job_id`` immediately; the worker
    runs matching. Docker / non-desktop keeps the sync ``{matches, …}`` body.
    """
    import os

    from app.services.classification import nco_matching as _nco
    from app.services.classification.nco_embedder import retrieval_status

    data = body.model_dump()
    values = data.get("values") or []
    if not isinstance(values, list):
        raise HTTPException(400, "values must be a list of strings")
    unique = []
    for v in values:
        s = str(v).strip() if v is not None else ""
        if s and s not in unique:
            unique.append(s)
    context = data.get("context") if isinstance(data.get("context"), dict) else None
    # Optional suggestion-source pin; validate or fall back to is_selected.
    req_standard_id = data.get("standard_id")
    req_standard_version = data.get("standard_version")
    # DHARA_NCO_LLM defaults off: local retrieval only; chat never auto-fills.
    nco_llm_on = (os.environ.get("DHARA_NCO_LLM") or "off").strip().lower() in (
        "1", "true", "yes", "on",
    )
    extractor = _extractor_for(request, user_email, db=db) if nco_llm_on else None
    desktop = (os.environ.get("DHARA_DESKTOP") or "").strip() in ("1", "true", "yes")

    def _resolve_standard_pin():
        from app.services.classification.taxonomy_versions import resolve_standard_id

        with session_scope() as session:
            return resolve_standard_id(
                dbapi_connection(session),
                int(req_standard_id) if req_standard_id is not None else None,
            )

    try:
        pinned = await asyncio.to_thread(_resolve_standard_pin)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    standard_id = pinned["id"] if pinned else None
    standard_version = (
        int(req_standard_version)
        if req_standard_version is not None
        else (int(pinned["current_version"]) if pinned and pinned.get("current_version") else 1)
    )

    if desktop:
        from app.api.dependencies import resolve_llm_credentials
        from app.services.classification.nco_match_jobs import (
            enqueue_or_attach,
            maintenance,
            read_worker_status,
        )

        llm = {"api_key": "", "provider": None, "base_url": None, "model": None}
        if nco_llm_on:
            creds = resolve_llm_credentials(request, user_email, db=db)
            llm = {
                "api_key": creds.api_key or "",
                "provider": creds.provider,
                "base_url": creds.base_url,
                "model": creds.model,
            }

        try:
            maintenance(db)
            payload = enqueue_or_attach(
                db,
                owner=user_email,
                values=unique,
                context=context,
                llm=llm,
                standard_id=standard_id,
                standard_version=standard_version,
                content_hash=pinned.get("content_hash") if pinned else None,
                llm_on=nco_llm_on,
            )
        except Exception as e:
            raise HTTPException(500, str(e).strip() or "Failed to enqueue NCO match") from e

        worker = read_worker_status()
        payload["worker"] = worker
        # Already done (fingerprint reuse): include matches for convenience.
        if str(payload.get("status") or "") == "done":
            return payload
        return payload

    def _run():
        from app.services.classification.match_dispatch import match_classification_values

        with session_scope() as session:
            conn = dbapi_connection(session)
            ensure_classification_standard_loaded(conn)
            matches, meta = match_classification_values(
                conn,
                unique,
                extractor=extractor,
                context=context,
                standard_id=standard_id,
                standard_version=standard_version,
            )
            status = retrieval_status()
            return matches, status, meta

    matches, status, meta = await asyncio.to_thread(_run)
    return {
        "matches": matches,
        "llm_used": bool(extractor is not None and not getattr(extractor, "skip_llm", True)),
        "retrieval_mode": status.get("retrieval_mode") or "keyword-only",
        "retrieval_reason": status.get("retrieval_reason") or "",
        "standard_id": meta.get("standard_id") or standard_id,
        "standard_version": meta.get("standard_version") or standard_version,
        "profile": meta.get("profile"),
    }


@router.get("/api/catalogue/match-nco/{job_id}")
async def get_match_nco_job(
    job_id: str,
    user_email: str = Depends(require_user_email),
    db: Session = Depends(get_db),
):
    from app.services.classification.nco_match_jobs import (
        get_job_for_owner,
        job_public,
        read_worker_status,
    )

    job = get_job_for_owner(db, job_id=job_id, owner=user_email, touch_poll=True)
    if job is None:
        # Missing or wrong owner — 404 either way (no existence leak).
        raise HTTPException(404, "NCO match job not found")
    pub = job_public(job)
    pub["worker"] = read_worker_status()
    if not pub["worker"].get("fresh"):
        pub["worker_message"] = "processing service isn't running"
    elif str(pub["worker"].get("state") or "").startswith("busy:pdf"):
        pub["worker_message"] = "waiting for the current file to finish"
    else:
        pub["worker_message"] = ""
    return pub


@router.delete("/api/catalogue/match-nco/{job_id}")
async def delete_match_nco_job(
    job_id: str,
    attach_token: str = Query(...),
    user_email: str = Depends(require_user_email),
    db: Session = Depends(get_db),
):
    """Stop waiting — removes this client's attach token only (idempotent)."""
    from app.services.classification.nco_match_jobs import detach_token

    ok = detach_token(
        db, job_id=job_id, owner=user_email, attach_token=attach_token
    )
    if not ok:
        raise HTTPException(404, "NCO match job not found")
    return {"ok": True}


@router.post("/api/catalogue/match-lgd")
async def match_lgd(
    body: MatchLgdRequest,
    user_email: str = Depends(require_user_email),
):
    """Match geography labels to LGD codes via the explorer Directory.search cascade.

    No LLM and no Settings standard — uses the bundled hierarchy_lgd.json index.
    """
    from app.services.classification import lgd_matching as _lgd

    data = body.model_dump()
    values = data.get("values") or []
    if not isinstance(values, list):
        raise HTTPException(400, "values must be a list of strings")

    def _run():
        return _lgd.match_lgd_values(values)

    try:
        matches = await asyncio.to_thread(_run)
    except FileNotFoundError as e:
        raise HTTPException(503, str(e)) from e
    return {"matches": matches, "llm_used": False}


@router.post("/api/catalogue/confirmation-log")
async def write_confirmation_log(
    body: ConfirmationLogRequest,
    user_email: str = Depends(require_user_email),
):
    """Append steward Confirm events (Phase 5). No-op-safe if migration absent."""
    entries = body.entries if hasattr(body, "entries") else []
    if not isinstance(entries, list) or not entries:
        return {"saved": 0}

    def _run():
        saved = 0
        with session_scope() as session:
            conn = dbapi_connection(session)
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT 1 FROM information_schema.tables
                     WHERE table_name = 'classification_confirmation_log'
                    """
                )
                if not cur.fetchone():
                    return 0
                for e in entries:
                    if not isinstance(e, dict):
                        continue
                    cur.execute(
                        """
                        INSERT INTO classification_confirmation_log (
                            metadata_id, column_id, column_name, source_value,
                            standard_id, standard_version, chosen_code, chosen_level,
                            chosen_title, rank, score, user_email
                        ) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                        """,
                        (
                            e.get("metadata_id"),
                            e.get("column_id"),
                            e.get("column_name"),
                            e.get("source_value"),
                            e.get("standard_id"),
                            e.get("standard_version"),
                            e.get("chosen_code"),
                            e.get("chosen_level"),
                            e.get("chosen_title"),
                            e.get("rank"),
                            e.get("score"),
                            user_email,
                        ),
                    )
                    saved += 1
            conn.commit()
        return saved

    n = await asyncio.to_thread(_run)
    return {"saved": n}


@router.post("/api/catalogue/provenance/backfill")
async def backfill_classification_provenance(
    user_email: str = Depends(require_user_email),
):
    """Phase 3 upgrade: stamp bundled NCO provenance on confirmed columns."""

    def _run():
        with session_scope() as session:
            from app.services.classification.provenance import backfill_conn

            return backfill_conn(dbapi_connection(session))

    return await asyncio.to_thread(_run)


@router.post("/api/catalogue/nco-aliases")
async def save_nco_aliases(
    body: NcoAliasesRequest,
    user_email: str = Depends(require_user_email),
):
    """Learn occupation → NCO mappings from steward Verify in Classify.

    Disabled when generic taxonomy is on (unless ``DHARA_NCO_ALIASES=1``).
    Only steward-verified items are accepted — never llm / nco_pipeline rows.
    Returns 409 when aliases are disabled so callers cannot treat a no-op as saved.
    """
    from app.services.classification.taxonomy_flags import classification_aliases_enabled

    aliases = body.aliases
    if not isinstance(aliases, list):
        raise HTTPException(400, "aliases must be a list")
    if not classification_aliases_enabled():
        raise HTTPException(
            status_code=409,
            detail={
                "message": "Classification aliases are disabled for this deployment.",
                "aliases_disabled": True,
            },
        )

    def _run():
        with session_scope() as session:
            return upsert_nco_aliases(dbapi_connection(session), aliases, source="steward")

    result = await asyncio.to_thread(_run)
    return result


@router.get("/api/catalogue/nco-aliases")
async def get_nco_aliases(user_email: str = Depends(require_user_email)):
    """List steward-learned NCO value aliases for Settings audit."""

    def _run():
        with session_scope() as session:
            rows = list_nco_aliases(dbapi_connection(session))
            for row in rows:
                if row.get("updated_at") is not None:
                    row["updated_at"] = row["updated_at"].isoformat()
            return rows

    return {"aliases": await asyncio.to_thread(_run)}


@router.delete("/api/catalogue/nco-aliases")
async def remove_nco_alias(
    normalized_value: str = Query(..., description="Normalized occupation label key"),
    user_email: str = Depends(require_user_email),
):
    """Delete one alias by normalized value (query param)."""
    if not (normalized_value or "").strip():
        raise HTTPException(400, "normalized_value is required")

    def _run():
        with session_scope() as session:
            return delete_nco_alias(dbapi_connection(session), normalized_value)

    ok = await asyncio.to_thread(_run)
    if not ok:
        raise HTTPException(404, "alias not found")
    return {"deleted": True, "normalized_value": normalized_value}


@router.post("/api/catalogue/nco-aliases/clear-learned")
async def clear_learned_aliases(user_email: str = Depends(require_user_email)):
    """Explicit steward action: clear non-seed learned aliases. Not a migration."""

    def _run():
        with session_scope() as session:
            return clear_learned_nco_aliases(dbapi_connection(session), keep_seed=True)

    deleted = await asyncio.to_thread(_run)
    return {"deleted": deleted}
