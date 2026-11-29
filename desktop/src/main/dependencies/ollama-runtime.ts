import * as fs from 'node:fs'
import * as path from 'node:path'
import { downloadFileVerified } from '../download-helpers'
import {
  copyTreeContents,
  extractZipWindows,
  findFileRecursive,
  pruneOllamaGpuPayload,
} from '../extract-zip'
import { DependencyTask } from '../dependency-types'
import {
  managedOllamaDir,
  managedOllamaExe,
  managedOllamaPresent,
  managedOllamaVersionFile,
} from '../managed-ollama-paths'
import { MIN_OLLAMA_VERSION, isVersionAtLeast, parseOllamaVersion } from '../ollama'
import { OLLAMA_PIN } from '../ollama-pin'
import { OLLAMA_ORIGIN, runtime } from '../paths'

async function pingOllama(timeoutMs = 2500): Promise<{ ok: boolean; version: string }> {
  try {
    const tags = await fetch(`${OLLAMA_ORIGIN}/api/tags`, { signal: AbortSignal.timeout(timeoutMs) })
    if (!tags.ok) return { ok: false, version: '' }
    const verRes = await fetch(`${OLLAMA_ORIGIN}/api/version`, { signal: AbortSignal.timeout(timeoutMs) })
    if (!verRes.ok) return { ok: true, version: 'unknown' }
    const json = (await verRes.json()) as { version?: string }
    return { ok: true, version: typeof json.version === 'string' ? json.version.trim() : 'unknown' }
  } catch {
    return { ok: false, version: '' }
  }
}

function bundledOllamaOk(): boolean {
  return fs.existsSync(runtime.ollamaExe())
}

function readManagedVersion(): string | null {
  try {
    if (!fs.existsSync(managedOllamaVersionFile())) return null
    return fs.readFileSync(managedOllamaVersionFile(), 'utf8').trim() || null
  } catch {
    return null
  }
}

export const ollamaRuntimeDependency: DependencyTask = {
  id: 'ollama-runtime',
  name: 'Ollama Runtime',
  description: 'Local AI engine (runs silently in the background)',
  weight: 2,
  dependsOn: [],

  async detect(ctx) {
    ctx.setStatus('checking', 'Checking for local AI engine…')
    const ping = await pingOllama()
    if (ping.ok) {
      if (ping.version && ping.version !== 'unknown') {
        const ok = isVersionAtLeast(ping.version, MIN_OLLAMA_VERSION)
        if (ok === false) {
          ctx.log('detect', `Incompatible Ollama ${ping.version} on port 11434`)
          return 'repair'
        }
      }
      ctx.log('detect', 'Compatible Ollama API already listening on 127.0.0.1:11434')
      if (bundledOllamaOk() || managedOllamaPresent()) return 'skip'
      return 'skip'
    }
    if (bundledOllamaOk() || managedOllamaPresent()) return 'install'
    ctx.log('detect', 'Ollama runtime not present — will download')
    return 'install'
  },

  async install(ctx) {
    const ping = await pingOllama()
    if (ping.ok) {
      const atLeast =
        ping.version && ping.version !== 'unknown'
          ? isVersionAtLeast(ping.version, MIN_OLLAMA_VERSION)
          : null
      if (atLeast !== false) {
        ctx.setProgress(100)
        ctx.log('install', 'Reusing existing Ollama API on localhost')
        return
      }
      ctx.setError(
        `Port 11434 is in use by an incompatible service (version ${ping.version}). ` +
          'Stop that program or change its port, then retry.',
      )
      throw new Error('incompatible ollama on 11434')
    }

    if (bundledOllamaOk()) {
      ctx.setStatus('configuring', 'Using bundled Ollama runtime')
      ctx.setProgress(100)
      ctx.log('install', `Bundled runtime at ${runtime.ollamaExe()}`)
      return
    }

    if (managedOllamaPresent()) {
      const ver = readManagedVersion()
      if (ver === OLLAMA_PIN.version) {
        ctx.setProgress(100)
        return
      }
    }

    ctx.setStatus('downloading', 'Downloading Ollama runtime…')
    const cacheDir = path.join(managedOllamaDir(), '..', 'cache')
    fs.mkdirSync(cacheDir, { recursive: true })
    const zipDest = path.join(cacheDir, `ollama-${OLLAMA_PIN.tag(OLLAMA_PIN.version)}.zip`)
    const url = OLLAMA_PIN.downloadUrl(OLLAMA_PIN.version)

    await downloadFileVerified(
      url,
      zipDest,
      OLLAMA_PIN.sha256,
      (p) => {
        if (p.percent != null) ctx.setProgress(p.percent)
        else ctx.setProgress(null)
      },
    )

    ctx.setStatus('installing', 'Extracting Ollama runtime…')
    const work = path.join(cacheDir, 'extract')
    await extractZipWindows(zipDest, work)
    const exe = findFileRecursive(work, 'ollama.exe')
    if (!exe) {
      fs.rmSync(work, { recursive: true, force: true })
      ctx.setError('Downloaded Ollama archive did not contain ollama.exe')
      throw new Error('ollama.exe not in zip')
    }
    const srcRoot = path.dirname(exe)
    const dest = managedOllamaDir()
    if (fs.existsSync(dest)) fs.rmSync(dest, { recursive: true, force: true })
    fs.mkdirSync(dest, { recursive: true })
    copyTreeContents(srcRoot, dest)
    pruneOllamaGpuPayload(dest)
    fs.rmSync(work, { recursive: true, force: true })

    fs.writeFileSync(managedOllamaVersionFile(), OLLAMA_PIN.version, 'utf8')
    ctx.log('install', `Provisioned Ollama ${OLLAMA_PIN.version} at ${managedOllamaExe()}`)

    if (!fs.existsSync(managedOllamaExe())) {
      ctx.setError('Ollama extraction failed')
      throw new Error('managed ollama missing after extract')
    }
    ctx.setProgress(100)
  },

  async verify(ctx) {
    ctx.setStatus('configuring', 'Validating Ollama binary…')
    if (!bundledOllamaOk() && !managedOllamaPresent()) {
      ctx.setError('Ollama runtime is not available after installation')
      throw new Error('no ollama binary')
    }
    const ver = readManagedVersion()
    if (ver && parseOllamaVersion(ver) === null) {
      ctx.log('verify', `Managed version file: ${ver}`)
    }
    ctx.setProgress(100)
  },
}