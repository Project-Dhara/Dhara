import * as fs from 'node:fs'
import { DependencyStatus } from './dependency-types'
import { ensureDir, userDataRoot } from './paths'

const FILE = 'install-state.json'

export interface PersistedDependencyRecord {
  status: DependencyStatus
  progress: number | null
  completedAt?: string
  error?: string
}

export interface InstallStateFile {
  schemaVersion: 1
  setupComplete: boolean
  dependencies: Record<string, PersistedDependencyRecord>
  updatedAt?: string
}

function statePath(): string {
  return `${ensureDir(userDataRoot())}/${FILE}`
}

export function readInstallState(): InstallStateFile {
  const p = statePath()
  if (!fs.existsSync(p)) {
    return { schemaVersion: 1, setupComplete: false, dependencies: {} }
  }
  try {
    const raw = JSON.parse(fs.readFileSync(p, 'utf8')) as InstallStateFile
    return { schemaVersion: 1, setupComplete: !!raw.setupComplete, dependencies: raw.dependencies ?? {} }
  } catch {
    return { schemaVersion: 1, setupComplete: false, dependencies: {} }
  }
}

export function writeInstallState(patch: Partial<InstallStateFile>): InstallStateFile {
  const next: InstallStateFile = {
    ...readInstallState(),
    ...patch,
    schemaVersion: 1,
    updatedAt: new Date().toISOString(),
  }
  const p = statePath()
  const tmp = `${p}.tmp`
  fs.writeFileSync(tmp, JSON.stringify(next, null, 2), 'utf8')
  fs.renameSync(tmp, p)
  return next
}

export function markDependencyPersisted(
  id: string,
  record: PersistedDependencyRecord,
): void {
  const cur = readInstallState()
  writeInstallState({
    dependencies: { ...cur.dependencies, [id]: record },
  })
}

export function markSetupComplete(complete: boolean): void {
  writeInstallState({ setupComplete: complete })
}