/**
 * Fixture: PS and Node hashes match; changing RETRIEVED date does not change hash.
 */
import { copyFileSync, mkdtempSync, readFileSync, writeFileSync, rmSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join, dirname } from 'node:path'
import { fileURLToPath } from 'node:url'
import { spawnSync } from 'node:child_process'
import { getGemmaTermsHash } from './lib/gemma-terms-hash.mjs'

const __dirname = dirname(fileURLToPath(import.meta.url))
const licenses = join(__dirname, '..', 'resources', 'licenses')
const termsPath = join(licenses, 'gemma-terms-of-use.txt')
const prohibitedPath = join(licenses, 'gemma-prohibited-use-policy.txt')

const nodeHash = getGemmaTermsHash(termsPath, prohibitedPath)
if (!/^[a-f0-9]{64}$/.test(nodeHash)) {
  console.error('Invalid node hash', nodeHash)
  process.exit(1)
}

const psScript = `
. '${join(__dirname, 'lib', 'gemma-terms-hash.ps1').replace(/'/g, "''")}'
Write-Output (Get-GemmaTermsHash -TermsPath '${termsPath.replace(/'/g, "''")}' -ProhibitedPath '${prohibitedPath.replace(/'/g, "''")}')
`
const ps = spawnSync(
  'powershell.exe',
  ['-NoProfile', '-ExecutionPolicy', 'Bypass', '-Command', psScript],
  { encoding: 'utf8' },
)
if (ps.status !== 0) {
  console.error(ps.stderr || ps.stdout)
  process.exit(1)
}
const psHash = String(ps.stdout || '').trim().toLowerCase()
if (psHash !== nodeHash) {
  console.error(`PS/Node hash mismatch:\n  node=${nodeHash}\n  ps  =${psHash}`)
  process.exit(1)
}

// Date change must not affect hash.
const dir = mkdtempSync(join(tmpdir(), 'gemma-hash-'))
try {
  const t2 = join(dir, 'terms.txt')
  const p2 = join(dir, 'prohibited.txt')
  copyFileSync(termsPath, t2)
  copyFileSync(prohibitedPath, p2)
  let text = readFileSync(t2, 'utf8')
  text = text.replace(/^RETRIEVED:.*$/m, 'RETRIEVED: 2099-01-01')
  writeFileSync(t2, text, 'utf8')
  const datedHash = getGemmaTermsHash(t2, p2)
  if (datedHash !== nodeHash) {
    console.error('Hash changed after RETRIEVED date update')
    process.exit(1)
  }
} finally {
  rmSync(dir, { recursive: true, force: true })
}

console.log(`gemma-terms-hash ok: ${nodeHash}`)
