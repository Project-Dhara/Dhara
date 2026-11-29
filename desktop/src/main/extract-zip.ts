import * as fs from 'node:fs'
import * as path from 'node:path'
import { runToCompletion } from './managed-process'

const OLLAMA_GPU_DIRS = new Set(['cuda_v11', 'cuda_v12', 'cuda_v13', 'rocm', 'mlx'])

/**
 * Extract a zip into dest using Windows tar.exe (available on supported Dhara targets).
 */
export async function extractZipWindows(zipPath: string, destDir: string): Promise<void> {
  if (fs.existsSync(destDir)) fs.rmSync(destDir, { recursive: true, force: true })
  fs.mkdirSync(destDir, { recursive: true })
  const tar = 'tar.exe'
  const r = await runToCompletion(tar, ['-xf', zipPath, '-C', destDir], { timeoutMs: 30 * 60_000 })
  if (r.code !== 0) throw new Error(`Archive extraction failed (exit ${r.code})`)
}

export function findFileRecursive(root: string, fileName: string): string | null {
  const direct = path.join(root, fileName)
  if (fs.existsSync(direct)) return direct
  const stack = [root]
  while (stack.length) {
    const dir = stack.pop()!
    let entries: fs.Dirent[]
    try {
      entries = fs.readdirSync(dir, { withFileTypes: true })
    } catch {
      continue
    }
    for (const e of entries) {
      const full = path.join(dir, e.name)
      if (e.isFile() && e.name.toLowerCase() === fileName.toLowerCase()) return full
      if (e.isDirectory()) stack.push(full)
    }
  }
  return null
}

/** Remove large GPU runner trees from a provisioned Ollama directory (CPU desktop build). */
export function pruneOllamaGpuPayload(ollamaRoot: string): void {
  const stack = [ollamaRoot]
  while (stack.length) {
    const dir = stack.pop()!
    let entries: fs.Dirent[]
    try {
      entries = fs.readdirSync(dir, { withFileTypes: true })
    } catch {
      continue
    }
    for (const e of entries) {
      if (!e.isDirectory()) continue
      const full = path.join(dir, e.name)
      if (OLLAMA_GPU_DIRS.has(e.name)) {
        fs.rmSync(full, { recursive: true, force: true })
      } else {
        stack.push(full)
      }
    }
  }
}

export function copyTreeContents(srcDir: string, destDir: string): void {
  fs.mkdirSync(destDir, { recursive: true })
  for (const name of fs.readdirSync(srcDir)) {
    const from = path.join(srcDir, name)
    const to = path.join(destDir, name)
    fs.cpSync(from, to, { recursive: true, force: true })
  }
}