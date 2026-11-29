/**
 * Gemma Terms of Use acceptance (main-owned).
 *
 * Installer HKCU marker is convenience only. userData acceptance JSON is the
 * source of truth. Embedder loader checks acceptance file hash via env.
 */
import { createHash } from 'node:crypto'
import * as fs from 'node:fs'
import * as path from 'node:path'
import { app } from 'electron'
import { log } from './logger'
import { dirs, ensureDir, resourcesRoot } from './paths'

export const GEMMA_NOTICE_STRING =
  'Gemma is provided under and subject to the Gemma Terms of Use found at gemma.ai/resources/terms'

const REG_KEY = 'HKCU\\Software\\Dhara'
const REG_VALUE = 'GemmaTermsHash'

export type GemmaTermsStatus = {
  accepted: boolean
  declined: boolean
  hash: string
  needsAcceptance: boolean
  embeddingsBundled: boolean
  termsText: string
  prohibitedText: string
  notice: string
}

type AcceptanceRecord = {
  hash: string
  acceptedAt?: string
  declinedAt?: string
  appVersion?: string
  source?: 'installer' | 'in-app' | string
}

function licensesDir(): string {
  const packaged = path.join(resourcesRoot(), 'licenses')
  if (fs.existsSync(packaged)) return packaged
  return path.join(__dirname, '..', '..', 'resources', 'licenses')
}

function termsPath(): string {
  return path.join(licensesDir(), 'gemma-terms-of-use.txt')
}

function prohibitedPath(): string {
  return path.join(licensesDir(), 'gemma-prohibited-use-policy.txt')
}

export function acceptanceFilePath(): string {
  return path.join(dirs.root(), 'gemma-terms-accepted.json')
}

function getLicenseBody(filePath: string): string {
  let raw = fs.readFileSync(filePath, 'utf8')
  if (raw.charCodeAt(0) === 0xfeff) raw = raw.slice(1)
  raw = raw.replace(/\r\n/g, '\n').replace(/\r/g, '\n')
  const idx = raw.indexOf('\n\n')
  if (idx < 0) throw new Error(`Gemma license missing header blank line: ${filePath}`)
  const header = raw.slice(0, idx)
  const lines = header.split('\n')
  if (!lines[0]?.startsWith('SOURCE:') || !lines[1]?.startsWith('RETRIEVED:')) {
    throw new Error(`Gemma license missing SOURCE/RETRIEVED header: ${filePath}`)
  }
  return raw.slice(idx + 2).replace(/\n+$/, '') + '\n'
}

export function computeGemmaTermsHash(): string {
  const combined = getLicenseBody(termsPath()) + getLicenseBody(prohibitedPath())
  return createHash('sha256').update(combined, 'utf8').digest('hex')
}

function readAcceptance(): AcceptanceRecord | null {
  try {
    const p = acceptanceFilePath()
    if (!fs.existsSync(p)) return null
    const raw = JSON.parse(fs.readFileSync(p, 'utf8')) as AcceptanceRecord
    if (!raw || typeof raw.hash !== 'string') return null
    return raw
  } catch {
    return null
  }
}

function writeAcceptance(record: AcceptanceRecord): void {
  ensureDir(dirs.root())
  fs.writeFileSync(acceptanceFilePath(), JSON.stringify(record, null, 2), 'utf8')
}

function readInstallerMarkerHash(): string | null {
  try {
    // Prefer Electron's registry helper when available; fall back to powershell.
    // eslint-disable-next-line @typescript-eslint/no-require-imports
    const { execFileSync } = require('node:child_process') as typeof import('node:child_process')
    const out = execFileSync(
      'reg',
      ['query', 'HKCU\\Software\\Dhara', '/v', REG_VALUE],
      { encoding: 'utf8', windowsHide: true },
    )
    const m = /GemmaTermsHash\s+REG_SZ\s+(\S+)/i.exec(out)
    return m?.[1]?.trim().toLowerCase() || null
  } catch {
    return null
  }
}

export function embeddingsBundled(): boolean {
  try {
    const modelDir = path.join(resourcesRoot(), 'win-x64', 'models', 'embeddinggemma-300m')
    const skip = path.join(resourcesRoot(), 'win-x64', 'models', '.skip-embeddings')
    if (fs.existsSync(skip)) return false
    return fs.existsSync(path.join(modelDir, 'config.json'))
  } catch {
    return false
  }
}

function displayBodies(): { termsText: string; prohibitedText: string } {
  try {
    return {
      termsText: getLicenseBody(termsPath()).trimEnd(),
      prohibitedText: getLicenseBody(prohibitedPath()).trimEnd(),
    }
  } catch (err) {
    log.warn(`gemma terms texts unavailable: ${String(err)}`)
    return { termsText: '', prohibitedText: '' }
  }
}

/**
 * Sync installer marker → userData on startup. Returns current status.
 */
export function syncGemmaTermsOnStartup(): GemmaTermsStatus {
  const hash = (() => {
    try {
      return computeGemmaTermsHash()
    } catch (err) {
      log.warn(`gemma terms hash unavailable: ${String(err)}`)
      return ''
    }
  })()
  const bundled = embeddingsBundled()
  const bodies = displayBodies()
  const rec = readAcceptance()

  if (hash && rec?.hash === hash && rec.acceptedAt && !rec.declinedAt) {
    return {
      accepted: true,
      declined: false,
      hash,
      needsAcceptance: false,
      embeddingsBundled: bundled,
      notice: GEMMA_NOTICE_STRING,
      ...bodies,
    }
  }

  if (hash && rec?.hash === hash && rec.declinedAt && !rec.acceptedAt) {
    return {
      accepted: false,
      declined: true,
      hash,
      needsAcceptance: false,
      embeddingsBundled: bundled,
      notice: GEMMA_NOTICE_STRING,
      ...bodies,
    }
  }

  // Convenience: installer marker for current hash → write userData accept.
  if (hash) {
    const marker = readInstallerMarkerHash()
    if (marker && marker === hash) {
      writeAcceptance({
        hash,
        acceptedAt: new Date().toISOString(),
        appVersion: app.getVersion(),
        source: 'installer',
      })
      return {
        accepted: true,
        declined: false,
        hash,
        needsAcceptance: false,
        embeddingsBundled: bundled,
        notice: GEMMA_NOTICE_STRING,
        ...bodies,
      }
    }
  }

  const needsAcceptance = Boolean(hash && bundled)
  return {
    accepted: false,
    declined: Boolean(rec?.declinedAt && rec.hash === hash),
    hash,
    needsAcceptance: needsAcceptance && !(rec?.declinedAt && rec.hash === hash),
    embeddingsBundled: bundled,
    notice: GEMMA_NOTICE_STRING,
    ...bodies,
  }
}

export function getGemmaTermsStatus(): GemmaTermsStatus {
  return syncGemmaTermsOnStartup()
}

export function acceptGemmaTerms(displayedHash: unknown): { ok: true } | { ok: false; error: string } {
  let current = ''
  try {
    current = computeGemmaTermsHash()
  } catch (err) {
    return { ok: false, error: err instanceof Error ? err.message : String(err) }
  }
  const shown = String(displayedHash || '').trim().toLowerCase()
  if (!shown || shown !== current) {
    return { ok: false, error: 'Terms hash mismatch — reload and try again.' }
  }
  writeAcceptance({
    hash: current,
    acceptedAt: new Date().toISOString(),
    appVersion: app.getVersion(),
    source: 'in-app',
  })
  return { ok: true }
}

export function declineGemmaTerms(): { ok: true } | { ok: false; error: string } {
  let current = ''
  try {
    current = computeGemmaTermsHash()
  } catch (err) {
    return { ok: false, error: err instanceof Error ? err.message : String(err) }
  }
  writeAcceptance({
    hash: current,
    declinedAt: new Date().toISOString(),
    appVersion: app.getVersion(),
    source: 'in-app',
  })
  return { ok: true }
}

export function isGemmaTermsAcceptedForCurrentHash(): boolean {
  try {
    const hash = computeGemmaTermsHash()
    const rec = readAcceptance()
    return Boolean(rec?.hash === hash && rec.acceptedAt && !rec.declinedAt)
  } catch {
    return false
  }
}

/** Env vars for the NCO worker embedder gate (always set model path; gate via acceptance). */
export function gemmaAcceptanceEnv(): Record<string, string> {
  let hash = ''
  try {
    hash = computeGemmaTermsHash()
  } catch {
    hash = ''
  }
  return {
    DHARA_GEMMA_TERMS_ACCEPTANCE_FILE: acceptanceFilePath(),
    DHARA_GEMMA_TERMS_EXPECTED_HASH: hash,
  }
}

// Silence unused — REG_KEY kept for documentation / future Electron registry API.
void REG_KEY
