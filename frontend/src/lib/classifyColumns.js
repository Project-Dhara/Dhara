// Pure (no-React) helpers for Classify.jsx: collapsing/aliasing classification
// columns across metadata groups and code-row shape helpers. Extracted from
// Classify.jsx so the component file holds only UI/state.

// The classified columns (name/concept/note + code list) come from the real
// metadata-excel classification sheets, fetched by Classify.jsx — see
// backend/catalogue/classifications.py::get_metadata_group_classifications and
// backend/metadata/metadata_excel.py::parse_classifications. Code and
// definition are editable (a steward may want to rename/annotate them);
// value is what was actually found in the source data, so it stays fixed.

const OCCUPATION_ID_TOKENS = new Set(['id', 'code', 'number', 'no', 'num', 'key'])

/** Occupation and job columns are classified with NCO, not as a generic code list. */
export function isOccupationColumn(name) {
  const raw = String(name || '')
  if (/occupat/i.test(raw)) return true
  const tokens = raw.toLowerCase().split(/[^a-z]+/).filter(Boolean)
  if (!tokens.includes('job') && !tokens.includes('jobs')) return false
  return !tokens.some((token) => OCCUPATION_ID_TOKENS.has(token))
}

const LGD_ID_TOKENS = new Set(['id', 'code', 'number', 'no', 'num', 'key'])
const LGD_NAME_RE = /(?:^|_)(?:state|district|sub[_\s-]?districts?|tehsils?|taluks?|blocks?|villages?|wards?|local[_\s-]?bod(?:y|ies)|municipalit(?:y|ies)|corporations?|cantonments?|panchayats?|lgd)(?:_|$)/i

/** Geography / admin columns are classified with LGD (explorer Directory.search). */
export function isLgdColumn(name) {
  const raw = String(name || '').trim()
  if (!raw) return false
  if (isOccupationColumn(raw)) return false
  if (/lgd/i.test(raw)) return true
  if (!LGD_NAME_RE.test(raw) && !LGD_NAME_RE.test(raw.replace(/\s+/g, '_'))) return false
  const tokens = raw.toLowerCase().split(/[^a-z0-9]+/).filter(Boolean)
  // Bare id/code columns are not value lists to match against names.
  if (tokens.length <= 2 && tokens.some((token) => LGD_ID_TOKENS.has(token))) {
    const geo = tokens.some((t) =>
      /^(state|district|subdistrict|tehsil|taluk|block|village|ward|municipality|corporation|cantonment|panchayat|lgd)$/.test(t)
      || t === 'local' || t === 'body' || t === 'bodies',
    )
    if (geo && tokens.some((token) => LGD_ID_TOKENS.has(token))) return false
  }
  return true
}

/** Compact form for alias / keyword checks (M.C.D. → mcd). */
function compactLgdToken(text) {
  return String(text || '').toLowerCase().replace(/[^a-z0-9]+/g, '')
}

const LGD_VALUE_PHRASE_RE = /\b(?:local\s*bod(?:y|ies)|municipal(?:ity|ities)?|corporations?|councils?|panchayats?|cantonments?|wards?|districts?|tehsils?|taluks?|villages?|sub[-\s]?districts?)\b/i

const LGD_VALUE_COMPACT_ABBREVS = new Set([
  'mcd', 'ndmc', 'edmc', 'sdmc', 'dmc', 'ncmc', 'mcg', 'ulb',
])

/**
 * True when code-list values look like local bodies / admin geography
 * (e.g. Table10.4 Agency: M.C.D., N.D.M.C, New Delhi Municipal Council).
 * Does not treat every "Agency" header as LGD by name alone.
 */
export function valuesLookLikeLgd(codes) {
  const distinct = []
  const seen = new Set()
  for (const row of codes || []) {
    const v = String(row?.value ?? '').trim()
    if (!v) continue
    const key = v.toLowerCase()
    if (seen.has(key)) continue
    seen.add(key)
    distinct.push(v)
  }
  if (!distinct.length) return false

  let hits = 0
  for (const value of distinct) {
    if (LGD_VALUE_PHRASE_RE.test(value)) {
      hits += 1
      continue
    }
    const compact = compactLgdToken(value)
    if (compact && LGD_VALUE_COMPACT_ABBREVS.has(compact)) {
      hits += 1
    }
  }

  if (hits >= 2) return true
  if (distinct.length >= 3 && hits / distinct.length >= 0.4) return true
  return false
}

/** Show Suggest LGD when the header is geo-named or the values look like LGD entities. */
export function columnOffersLgdSuggest(name, codes) {
  if (isOccupationColumn(name)) return false
  return isLgdColumn(name) || valuesLookLikeLgd(codes)
}

export function rowMapped(row) {
  return Boolean(String(row?.code || '').trim()) && Boolean(String(row?.definition || '').trim())
}

/** Prefer a real code; clear identity placeholders only when still unfilled. */
function sanitizeCode(code, value, definition = '') {
  const c = String(code ?? '').trim()
  const v = String(value ?? '').trim()
  if (!c) return ''
  // code === value with no definition yet → leftover auto-fill, not steward work.
  if (v && c.toLowerCase() === v.toLowerCase() && !String(definition ?? '').trim()) return ''
  return String(code ?? '')
}

export function cloneCodeRows(codes) {
  return (codes || []).map((row) => {
    const value = row.value ?? ''
    const definition = row.definition ?? ''
    return {
      code: sanitizeCode(row.code, value, definition),
      value,
      definition,
    }
  })
}

export function codesFingerprint(codes) {
  return JSON.stringify(
    [...(codes || [])]
      .map((r) => String(r.value ?? r.code ?? '').trim().toLowerCase())
      .filter(Boolean)
      .sort()
  )
}

const NEAR_DUP_JACCARD = 0.85
const NEAR_DUP_CONTAINMENT = 0.9

/** Serial / TOC / page / identifier columns must never appear as Classify chips. */
const NON_CLASSIFICATION_NAME_RE = /(?:^|_)(?:sl_?no|s\.?no|sr_?no|serial(?:_?no(?:umber)?)?|row_?no|index|#|record_?id|row_?id)(?:_|$)|contents?|page(?:_?no(?:umber)?)?|chapter|particulars|remarks?|notes?|^description$|list_of_tables|table_of_contents|^title$|\b(?:record\s*id|row\s*id|uuid|guid)\b|^id$/i
/** PDF placeholder headers (Col_1) and bare numeric / year leaf names. */
const PLACEHOLDER_OR_NUMERIC_COL_RE = /^(?:col|column)[_\s-]?\d+$|^unnamed(?:[:\s._-]*\d+)?$|^\d+(?:[.,]\d+)?$|^\d{4}\s*[-–/]\s*\d{2,4}$|^\(\d+\)$/i

const IDENTIFIER_COMPACT_NAMES = new Set([
  'recordid', 'rowid', 'uuid', 'guid', 'pk', 'id',
  'slno', 'sno', 'srno', 'serialno', 'serialnumber', 'rowno', 'index',
  'page', 'pages', 'pageno', 'contents', 'content', 'chapter', 'title',
])

export function isNonClassificationColumn(name) {
  const raw = String(name || '').trim()
  if (!raw) return true
  if (PLACEHOLDER_OR_NUMERIC_COL_RE.test(raw)) return true
  const normalized = normalizeColumnName(name)
  if (!normalized) return true
  if (NON_CLASSIFICATION_NAME_RE.test(normalized)) return true
  const compact = normalized.replace(/[_\-./]+/g, '')
  if (IDENTIFIER_COMPACT_NAMES.has(compact)) return true
  if (compact.endsWith('recordid') || compact.endsWith('rowid')) return true
  return false
}

function valueSet(codes) {
  return new Set(
    (codes || [])
      .map((r) => String(r?.value ?? r?.code ?? '').trim().toLowerCase())
      .filter(Boolean),
  )
}

function jaccard(a, b) {
  if (!a?.size || !b?.size) return 0
  let inter = 0
  for (const v of a) if (b.has(v)) inter += 1
  if (inter === 0) return 0
  return inter / (a.size + b.size - inter)
}

function valueSetsNearDuplicate(a, b) {
  if (!a?.size || !b?.size) return false
  if (jaccard(a, b) >= NEAR_DUP_JACCARD) return true
  let inter = 0
  for (const v of a) if (b.has(v)) inter += 1
  return inter / Math.min(a.size, b.size) >= NEAR_DUP_CONTAINMENT
}

export function normalizeColumnName(name) {
  return String(name || '')
    .trim()
    .toLowerCase()
    .replace(/[\s-]+/g, '_')
}

export function pickCanonicalName(names) {
  return [...names].sort((a, b) => a.length - b.length || a.localeCompare(b))[0]
}

/** Union code lists by value; keep the first filled code/definition for each. */
export function mergeCodeLists(lists) {
  const byValue = new Map()
  for (const list of lists || []) {
    for (const row of list || []) {
      const key = String(row?.value ?? row?.code ?? '').trim().toLowerCase()
      if (!key) continue
      const prev = byValue.get(key)
      if (!prev) {
        byValue.set(key, {
          code: sanitizeCode(row.code, row.value, row.definition),
          value: row.value ?? '',
          definition: row.definition ?? '',
        })
        continue
      }
      if (!String(prev.code || '').trim() && row.code) {
        prev.code = sanitizeCode(row.code, prev.value || row.value, prev.definition || row.definition)
      }
      if (!String(prev.definition || '').trim() && row.definition) prev.definition = row.definition
    }
  }
  return [...byValue.values()]
}

export function aliasKey(a) {
  return `${a?._metadataId || ''}::${a?.name || ''}`
}

/**
 * Club classification columns for the chip list:
 *  0) drop serial/TOC/page junk names
 *  1) same value set (even if names differ) → one chip, aliases for harmonise
 *  1b) near-identical value sets (Jaccard) → one chip
 *  2) same column name across metadata groups → one chip (union values), extras in harmonise
 */
export function collapseEquivalentColumns(columns) {
  const cleaned = (columns || []).filter((c) => !isNonClassificationColumn(c?.name))

  // Pass 1 — identical value fingerprints
  const byFp = new Map()
  cleaned.forEach((c) => {
    const fp = codesFingerprint(c.codes)
    const key = isOccupationColumn(c.name)
      ? `occ:${fp || normalizeColumnName(c.name)}`
      : (fp ? `fp:${fp}` : `solo:${c._metadataId || ''}::${normalizeColumnName(c.name)}`)
    const list = byFp.get(key) || []
    list.push(c)
    byFp.set(key, list)
  })

  const fpCollapsed = [...byFp.values()].map((list) => {
    const names = list.map((c) => c.name)
    const occNames = names.filter(isOccupationColumn)
    const name = pickCanonicalName(occNames.length ? occNames : names)
    const primary = list.find((c) => c.name === name) || list[0]
    return {
      ...primary,
      name: primary.name,
      codes: mergeCodeLists(list.map((c) => c.codes)),
      aliases: list.map((c) => ({
        name: c.name,
        _metadataId: c._metadataId,
        _groupIndex: c._groupIndex,
      })),
    }
  })

  // Pass 1b — near-duplicate value sets (redundant chips with slight value drift)
  const nearMerged = []
  const used = new Set()
  for (let i = 0; i < fpCollapsed.length; i += 1) {
    if (used.has(i)) continue
    const base = fpCollapsed[i]
    const setI = valueSet(base.codes)
    const group = [base]
    for (let j = i + 1; j < fpCollapsed.length; j += 1) {
      if (used.has(j)) continue
      const other = fpCollapsed[j]
      if (isOccupationColumn(base.name) !== isOccupationColumn(other.name)) continue
      if (!valueSetsNearDuplicate(setI, valueSet(other.codes))) continue
      used.add(j)
      group.push(other)
    }
    used.add(i)
    if (group.length === 1) {
      nearMerged.push(base)
      continue
    }
    const names = group.map((c) => c.name)
    const occNames = names.filter(isOccupationColumn)
    const name = pickCanonicalName(occNames.length ? occNames : names)
    const primary = group.find((c) => c.name === name) || group[0]
    const aliases = []
    const seen = new Set()
    group.forEach((c) => {
      const parts = c.aliases?.length
        ? c.aliases
        : [{ name: c.name, _metadataId: c._metadataId, _groupIndex: c._groupIndex }]
      parts.forEach((a) => {
        const k = aliasKey(a)
        if (!a?.name || seen.has(k)) return
        seen.add(k)
        aliases.push(a)
      })
    })
    nearMerged.push({
      ...primary,
      name: primary.name,
      codes: mergeCodeLists(group.map((c) => c.codes)),
      aliases,
    })
  }

  // Pass 2 — same normalized name across groups (even if value sets differ)
  const byName = new Map()
  nearMerged.forEach((c) => {
    const key = `${isOccupationColumn(c.name) ? 'occ' : 'col'}:${normalizeColumnName(c.name)}`
    const list = byName.get(key) || []
    list.push(c)
    byName.set(key, list)
  })

  return [...byName.values()].map((list) => {
    const primary = [...list].sort((a, b) => (b.codes?.length || 0) - (a.codes?.length || 0))[0]
    const aliases = []
    const seen = new Set()
    list.forEach((c) => {
      const parts = c.aliases?.length
        ? c.aliases
        : [{ name: c.name, _metadataId: c._metadataId, _groupIndex: c._groupIndex }]
      parts.forEach((a) => {
        const k = aliasKey(a)
        if (!a?.name || seen.has(k)) return
        seen.add(k)
        aliases.push(a)
      })
    })
    const aliasNames = [...new Set(aliases.map((a) => a.name).filter((n) => n !== primary.name))]
    return {
      ...primary,
      name: primary.name,
      codes: mergeCodeLists(list.map((c) => c.codes)),
      aliases,
      aliasNames,
    }
  })
}

export function relatedAliasCount(column) {
  const primaryKey = aliasKey({
    name: column.name,
    _metadataId: column._metadataId,
  })
  return (column.aliases || []).filter((a) => aliasKey(a) !== primaryKey).length
}

export function isPrimaryHarmoniseAlias(column, alias) {
  return (alias.name || column.name) === column.name
    && (alias._metadataId || null) === (column._metadataId || null)
}

export function flattenForHarmonise(columns) {
  const out = []
  columns.forEach((c) => {
    const aliases = c.aliases?.length
      ? c.aliases
      : [{ name: c.name, _metadataId: c._metadataId, _groupIndex: c._groupIndex }]
    const seen = new Set()
    aliases.forEach((a) => {
      const name = a.name || c.name
      const key = `${a._metadataId || ''}::${name}`
      if (seen.has(key)) return
      seen.add(key)
      out.push({
        id: key,
        name,
        metadataId: a._metadataId,
        groupIndex: a._groupIndex ?? c._groupIndex,
        sourceName: c.name,
        isAlias: !isPrimaryHarmoniseAlias(c, a),
        column: c,
      })
    })
  })
  return out
}

/**
 * One list row per chip family: primary representation + related alias members
 * that still need a single verify to push codes to every related table.
 */
export function clubHarmoniseEntries(columns) {
  const aliases = flattenForHarmonise(columns).filter((e) => e.isAlias)
  const bySource = new Map()
  for (const entry of aliases) {
    const key = entry.sourceName || entry.name
    const list = bySource.get(key) || []
    list.push(entry)
    bySource.set(key, list)
  }
  return [...bySource.entries()].map(([sourceName, members]) => ({
    id: `club:${sourceName}`,
    name: sourceName,
    sourceName,
    members,
    relatedCount: members.length,
    column: members[0]?.column,
    isAlias: true,
    isClub: true,
  }))
}
