/**
 * Shared post-preview flow for Excel / PDF / SQL.
 *
 * After format-specific extract + preview, every upload type uses the same
 * catalogue matchResult shape for: grouping → metadata → classify → publish.
 */

/** Preview review status for Source Table ID / Title. */
export function previewReviewStatus(t, savedIds) {
  const saved = savedIds?.has?.(t._uid)
  if (t.id_title_mismatch && !saved) return 'fix'
  if ((t.title_repaired_by_llm || t.table_id_repaired_by_llm) && !saved) return 'ai'
  return 'ok'
}

// Short government table code for a tab button — e.g. "Table : D-12 & D-13"
// → "D12, D13" — pulled from the source's own table-label row (`table.title`,
// which the extractor sets to that raw label, not a display title; see
// backend/extraction/extractor.py's _build_ddi_id for the same
// "letter-digits" pattern).
export function tableCode(table) {
  const src = table.title || ''
  const matches = [...src.matchAll(/\b([A-Za-z])-?(\d+(?:\.\d+)?)\b/g)]
  if (matches.length > 0) {
    const codes = [...new Set(matches.map((m) => `${m[1].toUpperCase()}${m[2]}`))]
    return codes.join(', ')
  }
  const sheet = String(table.sheet || '').trim()
  const genericSheet = !sheet || /^(catalogue|query|table|view|data|base table)$/i.test(sheet)
  if (!genericSheet) return sheet
  const title = String(table.title || '').trim()
  if (title) return title.length > 56 ? `${title.slice(0, 56)}…` : title
  return table.table_id || table.id || 'Table'
}

export function tablePickerLabel(table) {
  const code = tableCode(table)
  const rows = table.row_count != null ? `${table.row_count} rows` : ''
  return rows ? `${code} — ${rows}` : code
}

// Ports of backend title-base helpers — needed client-side so a title
// correction on preview can re-home tables into shared grouping buckets.
export function baseTitle(title) {
  const base = (title || '').replace(/\s*\([^)]*\)\s*$/, '').trim().replace(/\s+/g, ' ').toUpperCase()
  return base || (title || '').trim().toUpperCase()
}

const GROUP_NAME_NOISE = new Set(['sl', 'no'])

export function buildGroupName(base) {
  const title = (base || '').replace(/\s+/g, ' ').trim()
  if (!title) return 'Untitled group'
  const words = title.split(' ')
  while (words.length && GROUP_NAME_NOISE.has(words[0].replace(/[.,]+$/, '').toLowerCase())) {
    words.shift()
  }
  const cleaned = words.join(' ').trim().replace(/^[\s.,-]+|[\s.,-]+$/g, '') || title
  return cleaned.replace(/\S+/g, (w) => w[0].toUpperCase() + w.slice(1).toLowerCase())
}

export const EMPTY_GROUP_METADATA = {
  title: '', product: '', category: '', geography: '', frequency: '',
  time_period: '', data_source: '', description: '', last_updated: '',
  future_release: '', key_statistics: '', remarks: '',
}

/** PDF job grouping → catalogue matchResult (Excel/SQL shape). */
export function pdfGroupingToMatchResult(grouping, sourceFile = 'pdf', pdfJobId = null) {
  const groups = (grouping?.groups || []).map((g, wi) => ({
    workbook_index: wi,
    file_name: g.name || `Group ${wi + 1}`,
    metadata: { ...EMPTY_GROUP_METADATA },
    concepts: [],
    classifications: {},
    matched_tables: (g.tables || []).map((t) => ({
      table: {
        ...t,
        // Keep UUID pk for grouping membership; expose human id as dataset_id.
        _uid: t.id || t._uid || t.table_id,
        id: t.id || t._uid || t.table_id,
        dataset_id: t.dataset_id || t.table_id || t.id,
        table_id: t.table_id || t.dataset_id || t.id,
        source_file: sourceFile || t.source_file || 'pdf',
        source_type: t.source_type || 'pdf',
        sheet: t.sheet || t.title || t.table_id || 'data',
      },
      inventory_item: null,
      confidence: 'pdf',
    })),
  }))
  const unmatched_tables = (grouping?.unmatched_tables || grouping?.unmatched || []).map((t) => ({
    table: {
      ...t,
      _uid: t.id || t._uid || t.table_id,
      id: t.id || t._uid || t.table_id,
      dataset_id: t.dataset_id || t.table_id || t.id,
      table_id: t.table_id || t.dataset_id || t.id,
      source_file: sourceFile || t.source_file || 'pdf',
      source_type: t.source_type || 'pdf',
      sheet: t.sheet || t.title || t.table_id || 'data',
    },
    confidence: 'none',
  }))
  return {
    groups,
    unmatched_tables,
    unmatched_inventory: [],
    method: grouping?.method || null,
    pdf_job_id: pdfJobId || null,
  }
}

/** Catalogue matchResult → PDF PUT /api/pdf/jobs/.../grouping payload. */
export function matchResultToPdfSavePayload(matchResult) {
  return {
    groups: (matchResult?.groups || []).map((g) => ({
      name: g.file_name,
      table_pks: (g.matched_tables || []).map((mt) => mt.table.id || mt.table._uid),
    })),
  }
}

export function allTablesFromMatchResult(matchResult) {
  if (!matchResult) return []
  return (matchResult.groups || [])
    .flatMap((g) => (g.matched_tables || []).map((mt) => mt.table))
    .concat((matchResult.unmatched_tables || []).map((u) => u.table))
}

export function renameMatchGroup(matchResult, index, newName) {
  if (!matchResult) return matchResult
  return {
    ...matchResult,
    groups: matchResult.groups.map((g, i) => (i === index ? { ...g, file_name: newName } : g)),
  }
}

export function deleteMatchGroup(matchResult, index) {
  if (!matchResult) return matchResult
  const removed = matchResult.groups[index]
  const returned = (removed.matched_tables || []).map((mt) => ({
    table: mt.table,
    inventory_item: null,
    confidence: 'manual',
  }))
  return {
    ...matchResult,
    groups: matchResult.groups.filter((_, i) => i !== index),
    unmatched_tables: [...(matchResult.unmatched_tables || []), ...returned],
  }
}

export function moveMatchTable(matchResult, tableId, dest) {
  if (!matchResult) return matchResult
  const rowId = (table) => table?.id || table?._uid || table?.table_id
  let movedEntry = null
  const groups = matchResult.groups.map((g) => {
    const keep = []
    const take = []
    ;(g.matched_tables || []).forEach((mt) => {
      const id = rowId(mt.table)
      ;(id === tableId ? take : keep).push(mt)
    })
    if (take.length > 0) movedEntry = take[0]
    return { ...g, matched_tables: keep }
  })
  let unmatched_tables = matchResult.unmatched_tables || []
  if (!movedEntry) {
    const idx = unmatched_tables.findIndex((u) => rowId(u.table) === tableId)
    if (idx === -1) return matchResult
    movedEntry = unmatched_tables[idx]
    unmatched_tables = unmatched_tables.filter((_, i) => i !== idx)
  } else {
    unmatched_tables = unmatched_tables.filter((u) => rowId(u.table) !== tableId)
  }
  const table = movedEntry.table
  if (dest === 'unmatched') {
    unmatched_tables = [...unmatched_tables, { table, confidence: 'none' }]
  } else {
    const copy = [...groups]
    if (dest < 0 || dest >= copy.length) return matchResult
    copy[dest] = {
      ...copy[dest],
      matched_tables: [
        ...(copy[dest].matched_tables || []),
        { table, inventory_item: null, confidence: 'manual' },
      ],
    }
    return { ...matchResult, groups: copy, unmatched_tables }
  }
  return { ...matchResult, groups, unmatched_tables }
}

export function finishEditingMatchGroups(matchResult) {
  if (!matchResult) return matchResult
  return {
    ...matchResult,
    groups: matchResult.groups.filter((g) => (g.matched_tables || []).length > 0),
  }
}

export function createMatchGroup(matchResult, name, tableIds) {
  if (!matchResult) return matchResult
  const idSet = new Set(tableIds)
  const pulled = []
  const groups = matchResult.groups.map((g) => {
    const keep = []
    ;(g.matched_tables || []).forEach((mt) => {
      const id = mt.table.id || mt.table._uid
      if (idSet.has(id)) pulled.push({ table: mt.table, inventory_item: null, confidence: 'manual' })
      else keep.push(mt)
    })
    return { ...g, matched_tables: keep }
  })
  const unmatchedKeep = []
  ;(matchResult.unmatched_tables || []).forEach((u) => {
    const id = u.table.id || u.table._uid
    if (idSet.has(id)) pulled.push({ table: u.table, inventory_item: null, confidence: 'manual' })
    else unmatchedKeep.push(u)
  })
  groups.push({
    workbook_index: groups.length,
    file_name: name,
    metadata: { ...EMPTY_GROUP_METADATA },
    concepts: [],
    classifications: {},
    matched_tables: pulled,
  })
  return { ...matchResult, groups, unmatched_tables: unmatchedKeep }
}

export function startManualMatchGrouping(matchResult, allTables) {
  if (!matchResult) return matchResult
  return {
    ...matchResult,
    groups: [],
    unmatched_tables: (allTables || []).map((t) => ({ table: t, confidence: 'none' })),
  }
}

/**
 * Apply a steward-confirmed suggested merge of untitled tables into one group.
 * ``tableIds`` are pdf table primary keys / _uid values from suggested_merges.
 */
export function applySuggestedUntitledMerge(matchResult, tableIds, groupName) {
  if (!matchResult || !Array.isArray(tableIds) || tableIds.length < 2) return matchResult
  const want = new Set(tableIds.map((id) => String(id)))
  const rowId = (table) => String(table?.id || table?._uid || table?.table_id || '')
  const pulled = []
  const keptGroups = []

  for (const g of matchResult.groups || []) {
    const keep = []
    for (const mt of g.matched_tables || []) {
      const id = rowId(mt.table)
      if (want.has(id)) pulled.push(mt)
      else keep.push(mt)
    }
    if (keep.length) keptGroups.push({ ...g, matched_tables: keep })
  }

  let unmatched = matchResult.unmatched_tables || []
  const stillUnmatched = []
  for (const u of unmatched) {
    const id = rowId(u.table)
    if (want.has(id)) pulled.push(u)
    else stillUnmatched.push(u)
  }

  if (pulled.length < 2) return matchResult

  const name =
    (groupName && String(groupName).trim()) ||
    `Untitled merge (${pulled.length} tables)`

  keptGroups.push({
    workbook_index: keptGroups.length,
    file_name: name,
    metadata: { ...EMPTY_GROUP_METADATA },
    concepts: [],
    classifications: {},
    matched_tables: pulled,
  })

  return {
    ...matchResult,
    groups: keptGroups.map((g, i) => ({ ...g, workbook_index: i })),
    unmatched_tables: stillUnmatched,
  }
}

function applyMetadataPatches(groups, metaPatches, indexMap = null) {
  const aiFilledFieldsByGroup = {}
  if (!Array.isArray(metaPatches) || !metaPatches.length) {
    return { groups, aiFilledFieldsByGroup }
  }
  const nextGroups = groups.map((g, i) => {
    let patch = null
    if (indexMap && Object.prototype.hasOwnProperty.call(indexMap, i)) {
      patch = metaPatches.find((p) => p.index === indexMap[i]) || metaPatches[0]
    } else {
      patch = metaPatches.find((p) => p.index === i) || metaPatches[i]
    }
    if (!patch) return g
    const next = { ...g }
    if (patch.file_name) next.file_name = patch.file_name
    if (patch.filled && patch.metadata) {
      next.metadata = { ...(g.metadata || {}), ...patch.metadata }
    }
    if (patch.concept_metadata && Object.keys(patch.concept_metadata).length) {
      next.concept_metadata = { ...(g.concept_metadata || {}), ...patch.concept_metadata }
    }
    if (patch.catalogue_metadata && Object.keys(patch.catalogue_metadata).length) {
      next.catalogue_metadata = { ...(g.catalogue_metadata || {}), ...patch.catalogue_metadata }
    }
    if (patch.llm_filled) {
      next.llm_filled = true
      const fields = Array.isArray(patch.llm_filled_fields)
        ? patch.llm_filled_fields.filter((k) => String(next.metadata?.[k] || next.concept_metadata?.[k] || '').trim())
        : Object.keys(next.metadata || {}).filter((k) => String(next.metadata[k] || '').trim())
      next.llm_filled_fields = fields
      aiFilledFieldsByGroup[i] = fields
    }
    return next
  })
  return { groups: nextGroups, aiFilledFieldsByGroup }
}

function isAutofillWaitingError(err) {
  if (!err || typeof err !== 'object') return false
  if (err.waiting || err.code === 'waiting_for_file') return true
  const msg = String(err.error || '').toLowerCase()
  return msg.includes('waiting for the current file')
}

function buildAutofillToast({
  llmAutofillSkippedNoKey,
  autofillErrors,
  filledCount,
  llmFilledCount,
  cancelled,
  waiting,
  waitingMessage,
}) {
  if (cancelled) {
    return llmFilledCount > 0
      ? `Auto-fill cancelled after ${llmFilledCount} group${llmFilledCount !== 1 ? 's' : ''}. Remaining groups need manual entry.`
      : 'Auto-fill cancelled. Fill metadata manually below.'
  }
  if (waiting || (Array.isArray(autofillErrors) && autofillErrors.some(isAutofillWaitingError))) {
    return waitingMessage || 'waiting for the current file to finish'
  }
  if (llmAutofillSkippedNoKey) {
    return 'Add an LLM API key in Settings to auto-fill metadata, or fill fields manually on the next step.'
  }
  if (autofillErrors.length > 0) {
    const sample = autofillErrors[0]?.group || autofillErrors[0]?.error || 'unknown'
    return filledCount > 0
      ? `Auto-filled ${filledCount} group${filledCount !== 1 ? 's' : ''}; ${autofillErrors.length} need manual entry (${sample}).`
      : autofillErrors.length === 1
        ? `Auto-fill failed for 1 group (${sample}). Fill that group in manually.`
        : `Auto-fill failed for ${autofillErrors.length} groups. Fill those groups in manually.`
  }
  if (llmFilledCount > 0) {
    return `AI auto-filled metadata for ${llmFilledCount} group${llmFilledCount !== 1 ? 's' : ''}.`
  }
  return null
}

/**
 * Best-effort self-hosted model warm-up. Backend no-ops unless DHARA_METADATA_WARMUP=1.
 */
export async function warmMetadataLlm({
  withAuthHeaders,
  withLlmKeyHeaders,
  signal = null,
} = {}) {
  try {
    const res = await fetch(
      '/api/catalogue/warm-llm',
      withAuthHeaders(withLlmKeyHeaders({
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: '{}',
        signal,
      })),
    )
    if (!res.ok) return { ok: false, warmed: false }
    return res.json()
  } catch {
    return { ok: false, warmed: false }
  }
}

async function postFillGroupMetadata(groups, {
  withAuthHeaders,
  withLlmKeyHeaders,
  getMetadataStandard,
  signal,
}) {
  const res = await fetch(
    '/api/catalogue/fill-group-metadata',
    withAuthHeaders(withLlmKeyHeaders({
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ groups, standard: getMetadataStandard() }),
      signal,
    })),
  )
  if (!res.ok) {
    const err = await res.json().catch(() => ({ detail: 'Metadata autofill failed' }))
    const detail = typeof err.detail === 'string' ? err.detail : 'Metadata autofill failed'
    const error = new Error(detail)
    error.status = res.status
    throw error
  }
  return res.json()
}

/**
 * Call /api/catalogue/fill-group-metadata and merge patches into matchResult.
 * Always one bulk POST (cloud parallelizes server-side; self-hosted stays serial
 * workers=1) so KYDS / credentials / facts setup is not repeated per group.
 * Returns { matchResult, toast, ok, cancelled, waiting }.
 */
export async function fillGroupMetadataForMatchResult(matchResult, {
  withAuthHeaders,
  withLlmKeyHeaders,
  getMetadataStandard,
  isSelfHosted = false,
  onProgress = null,
  signal = null,
}) {
  const groups = Array.isArray(matchResult.groups) ? matchResult.groups : []
  const total = Math.max(groups.length, 1)

  if (isSelfHosted && groups.length > 1) {
    onProgress?.({
      current: 0,
      total,
      label: '',
      bulk: true,
      message: `Auto-filling ${groups.length} groups on the local model…`,
    })
  } else {
    onProgress?.({
      current: 1,
      total,
      label: groups[0]?.file_name || groups[0]?.name || '',
    })
  }

  try {
    const data = await postFillGroupMetadata(groups, {
      withAuthHeaders,
      withLlmKeyHeaders,
      getMetadataStandard,
      signal,
    })
    const autofillErrors = Array.isArray(data.autofill_errors) ? data.autofill_errors : []
    const waiting = Boolean(data.autofill_waiting) || autofillErrors.some(isAutofillWaitingError)
    const waitingMessage = data.autofill_waiting_message
      || (waiting ? 'waiting for the current file to finish' : null)
    const cancelledPartial = autofillErrors.some(
      (e) => e?.cancelled || String(e?.error || '').toLowerCase() === 'cancelled',
    )
    const metaPatches = Array.isArray(data.group_metadata) ? data.group_metadata : null
    let nextGroups = groups
    let aiFilledFieldsByGroup = {}
    if (metaPatches) {
      ;({ groups: nextGroups, aiFilledFieldsByGroup } = applyMetadataPatches(groups, metaPatches))
    } else if (Array.isArray(data.groups) && data.groups.length === groups.length) {
      nextGroups = groups.map((g, i) => ({
        ...g,
        file_name: data.groups[i]?.file_name || g.file_name,
        metadata: data.groups[i]?.metadata && Object.keys(data.groups[i].metadata).length
          ? { ...(g.metadata || {}), ...data.groups[i].metadata }
          : g.metadata,
        llm_filled: Boolean(data.groups[i]?._llm_filled || data.groups[i]?.llm_filled),
        llm_filled_fields: data.groups[i]?._llm_filled_fields || data.groups[i]?.llm_filled_fields || [],
      }))
      nextGroups.forEach((g, i) => {
        if (g.llm_filled) aiFilledFieldsByGroup[i] = g.llm_filled_fields || []
      })
    }
    const filledCount = Number(data.autofill_filled_count) || 0
    const llmFilledCount = Number(data.autofill_llm_filled_count) || Object.keys(aiFilledFieldsByGroup).length
    if (waiting) {
      onProgress?.({
        current: 0,
        total,
        waiting: true,
        message: waitingMessage,
      })
    } else {
      onProgress?.({
        current: total,
        total,
        bulk: Boolean(isSelfHosted && groups.length > 1),
        message: llmFilledCount > 0
          ? `AI filled ${llmFilledCount} of ${groups.length} group${groups.length !== 1 ? 's' : ''}.`
          : undefined,
      })
    }
    const toast = buildAutofillToast({
      llmAutofillSkippedNoKey: Boolean(data.llm_autofill_skipped_no_key),
      autofillErrors: cancelledPartial
        ? autofillErrors.filter((e) => !(e?.cancelled || String(e?.error || '').toLowerCase() === 'cancelled'))
        : autofillErrors,
      filledCount,
      llmFilledCount,
      waiting,
      waitingMessage,
      cancelled: cancelledPartial && llmFilledCount === 0,
    })
    return {
      ok: !waiting && !cancelledPartial && autofillErrors.filter((e) => !e?.cancelled).length === 0,
      cancelled: cancelledPartial && llmFilledCount === 0,
      waiting,
      toast: cancelledPartial && llmFilledCount > 0
        ? `Auto-fill stopped early; AI filled ${llmFilledCount} group${llmFilledCount !== 1 ? 's' : ''}. Remaining groups need manual entry or Retry.`
        : toast,
      matchResult: {
        ...matchResult,
        groups: nextGroups,
        autofill_attempted: !waiting,
        llm_autofill_skipped_no_key: Boolean(data.llm_autofill_skipped_no_key),
        kyds_missing: Boolean(data.kyds_missing),
        autofill_errors: waiting
          ? []
          : autofillErrors.filter((e) => !(e?.cancelled || String(e?.error || '').toLowerCase() === 'cancelled')),
        autofill_waiting: waiting,
        autofill_waiting_message: waitingMessage,
        autofill_filled_count: filledCount,
        autofill_llm_filled_count: llmFilledCount,
        ai_filled_fields_by_group: aiFilledFieldsByGroup,
      },
    }
  } catch (e) {
    if (signal?.aborted || e?.name === 'AbortError') {
      return {
        ok: false,
        cancelled: true,
        toast: buildAutofillToast({ cancelled: true, autofillErrors: [], filledCount: 0, llmFilledCount: 0 }),
        matchResult: {
          ...matchResult,
          autofill_attempted: true,
          autofill_errors: [{ group: 'all', error: 'Cancelled' }],
        },
      }
    }
    const detail = e?.message || 'Metadata autofill failed'
    return {
      ok: false,
      cancelled: false,
      toast: `${detail} — fill metadata in manually below.`,
      matchResult: {
        ...matchResult,
        autofill_attempted: true,
        llm_autofill_skipped_no_key: false,
        kyds_missing: false,
        autofill_errors: [{ group: 'all', error: detail }],
      },
    }
  }
}
