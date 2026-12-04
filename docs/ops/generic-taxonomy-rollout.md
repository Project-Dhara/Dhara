# Generic taxonomy matching — rollout

Phased enablement for multi-standard classification (see plan
`generic_taxonomy_matching_*.plan.md`).

| Phase | What | Gate |
|------|------|------|
| 0 | `DHARA_GENERIC_TAXONOMY` flag (default **off**) | No behaviour change when unset |
| 1 | NCO group-level fix; dead alias weight 0.10; shadow/LLM regressions | `test_nco_*` + concordance shadow pairs |
| 2 | TaxonomySpec, headers on standard, version tables, dual-write | Migration `010`; create_standard dual-writes |
| 3 | Provenance backfill + `standard_id` validation/fallback | `POST /provenance/backfill`; export headers unchanged |
| 4 | Confirm-only pipeline (flag on), candidates ~8, pinned crosswalk, embed prep | No `auto_fill` when flag on |
| 5 | Source × Classification UI; Confirm all exact; clear/undo; confirmation log | Classify dimensions |
| 6 | Export uses snapped headers; uniquify same-standard columns | Download regression |
| 7 | Turn flag **on** in release | Full acceptance matrix |

## Env vars

- `DHARA_GENERIC_TAXONOMY` — Confirm-only + convert-spec upload + generic matcher (default **off**).
- `DHARA_NCO_ALIASES` — override for **NCO legacy** value-alias match/learn only:
  - While generic flag is **off**, aliases default **on** (legacy NCO).
  - While generic flag is **on**, aliases default **off**.
  - Set `DHARA_NCO_ALIASES=1` or `0` to force either way for NCO.
  - **Generic / convert-spec standards never use aliases**, even if `DHARA_NCO_ALIASES=1`.

## Convert-spec (any-code) upload

When the flag is on:

1. `POST /api/catalogue/classification-standards/preview` with CSV → columns + suggested pairs.
2. Map ordered levels (leaf last) in Settings.
3. `POST /api/catalogue/classification-standards` with `taxonomy_mapping` JSON.
4. Suggest loads pinned version nodes via shared matcher (`profile=generic`).

NIC quality calibration is **out of scope** — plumbing e2e only proves the engine.

## Aliases API

- `POST /api/catalogue/nco-aliases` returns **409** with `aliases_disabled` when aliases are off.
- Writes require `steward_verified`; `match_source` of `llm` / `nco_pipeline` / `auto` is rejected.
- Classify reads `flags.classification_aliases` from `GET /api/catalogue/classification-standards`.

## Schema (Phase 2)

- `classification_standards`: `header_code`, `header_definition`, `taxonomy_spec`, `current_version`, `content_hash`, `assignment`
- Bundled NCO seeded to **`NCO 2015 codes`** / **`NCO definition`**
- `classification_standard_versions` + `classification_standard_version_codes` (dual-write)
- `classification_confirmation_log`

## Provenance (Phase 3)

- Column meta: `confirmedClassificationStandardId`, version, snapped headers, `suggestionSourceStandardId`, `columnId`
- `POST /api/catalogue/provenance/backfill` stamps bundled NCO on confirmed columns
- Match requests: omit `standard_id` → `is_selected`; invalid id → 400

## Fixtures

- `backend/tests/fixtures/nco_search_text_identity.json` — occupation + hierarchy `search_text` byte-identity and content hash

## Enabling the flag

Leave **off** until Phase 7 gates are green in your environment (`alembic upgrade head`, backfill, acceptance matrix). Then set `DHARA_GENERIC_TAXONOMY=1`.
