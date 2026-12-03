'use client'

import { useEffect, useState } from 'react'
import { createPortal } from 'react-dom'
import Button from './ui/Button'

/**
 * Shared Gemma Terms + Prohibited Use dialog (shell first-run and Settings).
 * Acceptance is main-process owned; pass status from gemma.termsStatus().
 */
export default function GemmaTermsDialog({
  open,
  status,
  onAccepted,
  onDeclined,
  allowDecline = true,
}) {
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')

  useEffect(() => {
    if (open) setError('')
  }, [open])

  if (!open || typeof document === 'undefined') return null

  const hash = status?.hash || ''
  const termsText = status?.termsText || 'Gemma Terms of Use could not be loaded.'
  const prohibitedText = status?.prohibitedText || 'Gemma Prohibited Use Policy could not be loaded.'

  const accept = async () => {
    setBusy(true)
    setError('')
    try {
      const res = await window.dharaDesktop?.gemma?.acceptTerms?.(hash)
      if (!res?.ok) throw new Error(res?.error || 'Could not record acceptance')
      onAccepted?.()
    } catch (e) {
      setError(e.message || 'Accept failed')
    } finally {
      setBusy(false)
    }
  }

  const decline = async () => {
    if (!allowDecline) return
    setBusy(true)
    setError('')
    try {
      const res = await window.dharaDesktop?.gemma?.declineTerms?.()
      if (!res?.ok) throw new Error(res?.error || 'Could not record decline')
      onDeclined?.()
    } catch (e) {
      setError(e.message || 'Decline failed')
    } finally {
      setBusy(false)
    }
  }

  return createPortal(
    <div className="fixed inset-0 z-[1200] flex items-center justify-center bg-black/40 p-4" role="dialog" aria-modal="true" aria-labelledby="gemma-terms-title">
      <div className="flex max-h-[min(720px,92vh)] w-full max-w-3xl flex-col gap-3 rounded-xl bg-surface p-5 shadow-dhara">
        <div>
          <h2 id="gemma-terms-title" className="m-0 text-[17px] font-bold text-ink">
            Gemma Terms of Use
          </h2>
          <p className="m-0 mt-1.5 text-[13px] leading-snug text-ink-soft">
            EmbeddingGemma (NCO matching) and the optional local Gemma chat model are provided under
            Google&apos;s Gemma terms. Please review both documents before continuing.
          </p>
        </div>

        <div className="grid min-h-0 flex-1 gap-3 md:grid-cols-2">
          <section className="flex min-h-0 flex-col gap-1.5">
            <div className="flex items-center justify-between gap-2">
              <h3 className="m-0 text-[13px] font-semibold text-ink">Terms of Use</h3>
              <button
                type="button"
                className="text-[12px] font-semibold text-teal underline-offset-2 hover:underline"
                onClick={() => void window.dharaDesktop?.gemma?.openExternalTerms?.('terms')}
              >
                Open online
              </button>
            </div>
            <pre className="m-0 max-h-[280px] min-h-[160px] flex-1 overflow-auto whitespace-pre-wrap rounded-lg border border-line bg-[#FBF9F4] p-3 font-sans text-[11.5px] leading-relaxed text-ink">
              {termsText}
            </pre>
          </section>
          <section className="flex min-h-0 flex-col gap-1.5">
            <div className="flex items-center justify-between gap-2">
              <h3 className="m-0 text-[13px] font-semibold text-ink">Prohibited Use Policy</h3>
              <button
                type="button"
                className="text-[12px] font-semibold text-teal underline-offset-2 hover:underline"
                onClick={() => void window.dharaDesktop?.gemma?.openExternalTerms?.('prohibited')}
              >
                Open online
              </button>
            </div>
            <pre className="m-0 max-h-[280px] min-h-[160px] flex-1 overflow-auto whitespace-pre-wrap rounded-lg border border-line bg-[#FBF9F4] p-3 font-sans text-[11.5px] leading-relaxed text-ink">
              {prohibitedText}
            </pre>
          </section>
        </div>

        {error ? <div className="text-[13px] text-[#a15c00]">{error}</div> : null}

        <div className="flex flex-wrap items-center justify-end gap-2.5">
          {allowDecline ? (
            <Button type="button" variant="secondary" disabled={busy} onClick={() => void decline()}>
              Decline
            </Button>
          ) : null}
          <Button type="button" variant="primary" disabled={busy || !hash} onClick={() => void accept()}>
            {busy ? 'Saving…' : 'Accept'}
          </Button>
        </div>
      </div>
    </div>,
    document.body,
  )
}
