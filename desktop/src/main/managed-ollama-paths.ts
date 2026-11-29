import * as fs from 'node:fs'
import * as path from 'node:path'
import { ensureDir, runtime, userDataRoot } from './paths'

/** User-managed Ollama runtime (downloaded at setup when not bundled). */
export function managedOllamaDir(): string {
  return ensureDir(path.join(userDataRoot(), 'runtime', 'ollama'))
}

export function managedOllamaExe(): string {
  return path.join(managedOllamaDir(), 'ollama.exe')
}

export function managedOllamaVersionFile(): string {
  return path.join(managedOllamaDir(), 'DHARA_OLLAMA_VERSION.txt')
}

export function managedOllamaPresent(): boolean {
  try {
    return fs.existsSync(managedOllamaExe())
  } catch {
    return false
  }
}

/**
 * Prefer a DHARA-provisioned runtime under userData, then the bundled extraResource copy.
 */
export function resolveOllamaExe(): string {
  if (managedOllamaPresent()) return managedOllamaExe()
  return runtime.ollamaExe()
}

export function resolveOllamaDir(): string {
  if (managedOllamaPresent()) return managedOllamaDir()
  return runtime.ollamaDir()
}

export function resolveOllamaBundledOrManagedPresent(): boolean {
  return managedOllamaPresent() || fs.existsSync(runtime.ollamaExe())
}