/** Lifecycle status for a single installable dependency. */
export type DependencyStatus =
  | 'pending'
  | 'checking'
  | 'downloading'
  | 'installing'
  | 'configuring'
  | 'completed'
  | 'failed'
  | 'skipped'

export interface DependencyLogEntry {
  at: string
  stage: string
  message: string
  exitCode?: number | null
}

export interface DependencyState {
  id: string
  name: string
  description: string
  status: DependencyStatus
  /** 0–100 when known; null = indeterminate */
  progress: number | null
  currentOperation: string
  error?: string
  canRetry: boolean
  logs: DependencyLogEntry[]
  /** Relative weight for overall progress (default 1). */
  weight: number
  dependsOn: string[]
}

export interface DependencyManagerSnapshot {
  dependencies: DependencyState[]
  overallPercent: number
  overallMessage: string
  phase: 'idle' | 'running' | 'complete' | 'failed'
  setupComplete: boolean
}

export type DependencyProgressListener = (snapshot: DependencyManagerSnapshot) => void

export interface DependencyTaskContext {
  log(stage: string, message: string, exitCode?: number | null): void
  setStatus(status: DependencyStatus, operation?: string): void
  setProgress(percent: number | null): void
  setError(message: string): void
  isAborted(): boolean
}

export interface DependencyTask {
  id: string
  name: string
  description: string
  weight: number
  dependsOn: string[]
  detect(ctx: DependencyTaskContext): Promise<'skip' | 'install' | 'repair'>
  install(ctx: DependencyTaskContext): Promise<void>
  verify?(ctx: DependencyTaskContext): Promise<void>
}