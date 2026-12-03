/**
 * Shared Gemma terms hash rule (body-only SHA-256).
 * Must match scripts/lib/gemma-terms-hash.ps1.
 *
 * Header: SOURCE:, RETRIEVED:, blank line.
 * Body: UTF-8 without BOM, LF, one trailing newline.
 * Hash = SHA-256(Terms body || Prohibited body).
 */
import { createHash } from 'node:crypto'
import { readFileSync } from 'node:fs'

export const GEMMA_NOTICE_STRING =
  'Gemma is provided under and subject to the Gemma Terms of Use found at gemma.ai/resources/terms'

export function getGemmaLicenseBody(path) {
  let raw = readFileSync(path, 'utf8')
  if (raw.charCodeAt(0) === 0xfeff) raw = raw.slice(1)
  raw = raw.replace(/\r\n/g, '\n').replace(/\r/g, '\n')
  const idx = raw.indexOf('\n\n')
  if (idx < 0) {
    throw new Error(`Gemma license file missing blank line after header: ${path}`)
  }
  const header = raw.slice(0, idx)
  const headerLines = header.split('\n')
  if (headerLines.length < 2 || !headerLines[0].startsWith('SOURCE:')) {
    throw new Error(`Gemma license file missing SOURCE header: ${path}`)
  }
  if (!headerLines[1].startsWith('RETRIEVED:')) {
    throw new Error(`Gemma license file missing RETRIEVED header: ${path}`)
  }
  let body = raw.slice(idx + 2)
  body = body.replace(/\n+$/, '') + '\n'
  return body
}

export function getGemmaTermsHash(termsPath, prohibitedPath) {
  const combined = getGemmaLicenseBody(termsPath) + getGemmaLicenseBody(prohibitedPath)
  return createHash('sha256').update(combined, 'utf8').digest('hex')
}
