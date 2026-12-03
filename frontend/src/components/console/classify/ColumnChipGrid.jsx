'use client'

import { useEffect, useMemo, useState } from 'react'
import { createPortal } from 'react-dom'
import { ChevronDown, ChevronUp } from 'lucide-react'
import Combobox from '../../ui/Combobox'
import Button from '../../ui/Button'
import { relatedAliasCount } from '../../../lib/classifyColumns'

const cardHeadClass = 'flex flex-wrap items-center gap-2 border-b border-line px-[18px] py-2.5 text-[14px] font-semibold text-ink'
const cardNoteClass = 'text-[12px] font-normal text-[#8E9398]'
const CHIP_CAP = 12

/**
 * Column locator: searchable combobox + color-coded chips
 * (green = mapped, coral/red = unmapped; stronger red when highlightIncomplete).
 */
export default function ColumnChipGrid({
  columns,
  selectedCol,
  onSelect,
  saving,
  incompleteNames,
  highlightIncomplete = false,
  skippedNames,
  fillAllAiLoading = false,
  fillAiBusy = false,
  fillAllAiError = '',
  canFillAll = false,
  onFillAllAi,
  onApplySkippedColumns,
}) {
  const unmapped = incompleteNames instanceof Set ? incompleteNames : new Set(incompleteNames || [])
  const skipped = skippedNames instanceof Set ? skippedNames : new Set(skippedNames || [])
  const [expanded, setExpanded] = useState(false)
  const [skipDialogOpen, setSkipDialogOpen] = useState(false)
  const [skipDraft, setSkipDraft] = useState(() => new Set())

  const ordered = useMemo(() => {
    const list = [...(columns || [])]
    list.sort((a, b) => {
      const aSkipped = skipped.has(a.name) ? 1 : 0
      const bSkipped = skipped.has(b.name) ? 1 : 0
      if (aSkipped !== bSkipped) return aSkipped - bSkipped
      // Among unskipped (and among skipped): unmapped first, then more codes, then name
      const aOpen = unmapped.has(a.name) ? 0 : 1
      const bOpen = unmapped.has(b.name) ? 0 : 1
      if (aOpen !== bOpen) return aOpen - bOpen
      const aLen = (a.codes || []).length
      const bLen = (b.codes || []).length
      if (aLen !== bLen) return bLen - aLen
      return String(a.name).localeCompare(String(b.name))
    })
    return list
  }, [columns, unmapped, skipped])

  useEffect(() => {
    if (ordered.length <= CHIP_CAP) setExpanded(false)
  }, [ordered.length])

  const options = useMemo(
    () => ordered.map((c) => {
      const n = (c.codes || []).length
      const isSkipped = skipped.has(c.name)
      const isUnmapped = !isSkipped && unmapped.has(c.name)
      return {
        value: c.name,
        label: `${c.name} (${n})`,
        badge: isSkipped ? 'Skipped' : (isUnmapped ? 'Unmapped' : 'Mapped'),
        badgeTone: isSkipped ? 'muted' : (isUnmapped ? 'warn' : 'ok'),
      }
    }),
    [ordered, unmapped, skipped],
  )

  const visible = useMemo(() => {
    if (expanded || ordered.length <= CHIP_CAP) return ordered
    const head = ordered.slice(0, CHIP_CAP)
    if (!selectedCol || head.some((c) => c.name === selectedCol)) return head
    // Keep the active chip visible even when it sits past the cap.
    const selected = ordered.find((c) => c.name === selectedCol)
    if (!selected) return head
    return [...head.slice(0, CHIP_CAP - 1), selected]
  }, [expanded, ordered, selectedCol])

  const hiddenCount = Math.max(0, ordered.length - CHIP_CAP)
  const mappedCount = Math.max(0, columns.length - unmapped.size)
  const canToggle = ordered.length > CHIP_CAP

  const openSkipDialog = () => {
    setSkipDraft(new Set(skipped))
    setSkipDialogOpen(true)
  }

  const toggleSkipDraft = (name) => {
    setSkipDraft((prev) => {
      const next = new Set(prev)
      if (next.has(name)) next.delete(name)
      else next.add(name)
      return next
    })
  }

  const confirmSkipDialog = () => {
    onApplySkippedColumns?.([...skipDraft])
    setSkipDialogOpen(false)
  }

  return (
    <>
      <div className={`${cardHeadClass} justify-between`}>
        <div className="flex min-w-0 flex-wrap items-center gap-2">
          <span>Classified columns</span>
          <span className={cardNoteClass}>
            {mappedCount}/{columns.length} mapped
            {unmapped.size > 0 ? ` · ${unmapped.size} unmapped` : ''}
            {skipped.size > 0 ? ` · ${skipped.size} skipped` : ''}
            {saving ? ' · saving…' : ''}
            {fillAllAiError ? ` · ${fillAllAiError}` : ''}
          </span>
        </div>
        <div className="flex flex-none flex-wrap items-center justify-end gap-2">
          {onApplySkippedColumns && (
            <button
              type="button"
              className="h-8 flex-none rounded-md border border-line bg-white px-3 text-[12.5px] font-semibold text-ink-soft transition-colors hover:border-teal/40 hover:text-teal-deep disabled:cursor-default disabled:opacity-45"
              disabled={!columns?.length || fillAiBusy || fillAllAiLoading}
              onClick={openSkipDialog}
              title="Skip columns so they are not required for code and definition assignment"
            >
              Skip
            </button>
          )}
          {onFillAllAi && (
            <button
              type="button"
              className="h-8 flex-none rounded-md border-0 bg-teal px-3 text-[12.5px] font-semibold text-white transition-colors hover:enabled:bg-teal-dark disabled:cursor-default disabled:bg-[#ece4d6] disabled:text-[#a49c8e]"
              disabled={fillAiBusy || !canFillAll}
              onClick={onFillAllAi}
              title="Fill definitions for every classified column (codes stay manual unless NCO matching fills them)"
            >
              {fillAllAiLoading ? 'Filling all…' : 'Fill all with AI'}
            </button>
          )}
        </div>
      </div>

      <div className="flex flex-col gap-2.5 border-b border-line px-[18px] py-3.5">
        <Combobox
          options={options}
          value={selectedCol ?? ''}
          onChange={(next) => onSelect(next)}
          placeholder="Find a column…"
          ariaLabel="Select classified column"
          menuMinWidth={420}
        />

        <div
          className={`grid grid-cols-[repeat(auto-fill,minmax(10.5rem,1fr))] gap-1.5 ${
            expanded ? 'max-h-[min(16rem,40vh)] overflow-y-auto' : ''
          }`}
          aria-label="Classified columns"
        >
          {visible.map((c) => {
            const selected = c.name === selectedCol
            const isSkipped = skipped.has(c.name)
            const isUnmapped = !isSkipped && unmapped.has(c.name)
            const needsAttention = highlightIncomplete && isUnmapped
            const n = (c.codes || []).length
            const related = relatedAliasCount(c)
            const chipTone = selected
              ? isSkipped
                ? 'border-[#cfc6b4] bg-[#ece4d6]/80 text-ink-soft ring-2 ring-[#cfc6b4]/40'
                : isUnmapped
                  ? needsAttention
                    ? 'border-coral bg-[rgba(217,91,104,0.22)] text-coral ring-2 ring-coral/30'
                    : 'border-coral bg-[rgba(217,91,104,0.14)] text-coral'
                  : 'border-green bg-[rgba(45,138,90,0.14)] text-green'
              : isSkipped
                ? 'border-[#d7cdb9] bg-[#F4EFE3] text-ink-soft hover:border-[#cfc6b4]'
                : isUnmapped
                  ? needsAttention
                    ? 'border-coral bg-[rgba(217,91,104,0.14)] text-coral hover:border-coral hover:bg-[rgba(217,91,104,0.2)]'
                    : 'border-coral/50 bg-[rgba(217,91,104,0.07)] text-coral hover:border-coral hover:bg-[rgba(217,91,104,0.12)]'
                  : 'border-green/40 bg-[rgba(45,138,90,0.07)] text-green hover:border-green hover:bg-[rgba(45,138,90,0.12)]'
            const badgeTone = isSkipped
              ? 'bg-[#cfc6b4]/50 text-ink-soft'
              : isUnmapped
                ? needsAttention
                  ? 'bg-coral/25 text-coral'
                  : 'bg-coral/15 text-coral'
                : 'bg-green/15 text-green'
            const statusLabel = isSkipped ? 'skipped' : (isUnmapped ? 'unmapped' : 'mapped')
            return (
              <button
                key={`${c._metadataId || ''}:${c.name}`}
                type="button"
                className={`flex h-8 w-full min-w-0 items-center gap-1.5 rounded-md border px-2.5 text-left transition-colors ${chipTone}`}
                onClick={() => onSelect(c.name)}
                title={
                  related > 0
                    ? `${c.name} · ${n} codes · ${statusLabel} · +${related} related`
                    : `${c.name} · ${n} codes · ${statusLabel}`
                }
              >
                <span className="min-w-0 flex-1 truncate text-[12.5px] font-semibold leading-none">
                  {c.name}
                </span>
                {isSkipped ? (
                  <span className={`flex h-[18px] flex-none items-center justify-center rounded px-1.5 text-[10px] font-semibold leading-none ${badgeTone}`}>
                    Skip
                  </span>
                ) : (
                  <span
                    className={`flex h-[18px] min-w-[18px] flex-none items-center justify-center rounded px-1.5 text-[10.5px] font-semibold tabular-nums leading-none ${badgeTone}`}
                  >
                    {n}
                  </span>
                )}
              </button>
            )
          })}
        </div>

        {canToggle && (
          <div className="flex justify-center pt-0.5">
            <button
              type="button"
              className="inline-flex items-center gap-1.5 rounded-md border border-line bg-[#FBF9F4] px-3.5 py-1.5 text-[12.5px] font-semibold text-ink-soft transition-colors hover:border-teal/40 hover:bg-sage/60 hover:text-teal-deep"
              onClick={() => setExpanded((v) => !v)}
              aria-expanded={expanded}
            >
              {expanded ? 'Show less' : `Show more (${hiddenCount})`}
              {expanded ? (
                <ChevronUp className="h-3.5 w-3.5" strokeWidth={2.25} aria-hidden />
              ) : (
                <ChevronDown className="h-3.5 w-3.5" strokeWidth={2.25} aria-hidden />
              )}
            </button>
          </div>
        )}
      </div>

      {skipDialogOpen && typeof document !== 'undefined' && createPortal(
        <div className="fixed inset-0 z-[1100] flex items-center justify-center bg-black/35 p-4" role="dialog" aria-modal="true">
          <div className="flex max-h-[min(560px,85vh)] w-full max-w-lg flex-col gap-3.5 rounded-xl bg-surface p-5 shadow-dhara">
            <div className="text-[16px] font-bold text-ink">Skip columns</div>
            <div className="text-[14px] leading-snug text-ink-soft">
              Select columns needed to be skipped for code-definition assignment.
            </div>
            <div className="min-h-0 flex-1 overflow-y-auto rounded-md border border-line">
              {(columns || []).map((c) => {
                const checked = skipDraft.has(c.name)
                return (
                  <label
                    key={`${c._metadataId || ''}:${c.name}`}
                    className="flex cursor-pointer items-center gap-2.5 border-b border-line px-3 py-2.5 last:border-b-0 hover:bg-[#FBF7EF]"
                  >
                    <input
                      type="checkbox"
                      className="h-4 w-4 accent-teal"
                      checked={checked}
                      onChange={() => toggleSkipDraft(c.name)}
                    />
                    <span className="min-w-0 flex-1 truncate text-[13.5px] font-medium text-ink">{c.name}</span>
                    <span className="flex-none text-[12px] text-ink-soft">{(c.codes || []).length} values</span>
                  </label>
                )
              })}
            </div>
            <div className="flex flex-none items-center justify-end gap-2.5">
              <Button variant="secondary" onClick={() => setSkipDialogOpen(false)}>Cancel</Button>
              <Button variant="primary" onClick={confirmSkipDialog}>OK</Button>
            </div>
          </div>
        </div>,
        document.body,
      )}
    </>
  )
}
