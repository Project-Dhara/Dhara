import { EventEmitter } from 'node:events'
import { allDependencyTasks } from './dependencies'
import { setAiModelSetupJob } from './dependencies/ai-model'
import {
  markDependencyPersisted,
  markSetupComplete,
  readInstallState,
} from './dependency-persist'
import {
  DependencyManagerSnapshot,
  DependencyState,
  DependencyStatus,
  DependencyTask,
  DependencyTaskContext,
} from './dependency-types'
import { JobObject } from './job-object'
import { log } from './logger'

const STAGE_MESSAGES: Record<string, string> = {
  'python-runtime': 'Verifying Python…',
  'python-packages': 'Verifying Python packages…',
  'postgresql-runtime': 'Verifying database…',
  'dhara-backend': 'Verifying Dhara application…',
  'ollama-runtime': 'Setting up local AI engine…',
  'ai-model': 'Preparing AI model…',
}

export interface RunSetupOptions {
  job?: JobObject | null
  force?: boolean
  retryIds?: string[]
}

export interface RunSetupResult {
  ok: boolean
  error?: string
}

function initialState(task: DependencyTask): DependencyState {
  return {
    id: task.id,
    name: task.name,
    description: task.description,
    status: 'pending',
    progress: null,
    currentOperation: 'Waiting',
    canRetry: true,
    logs: [],
    weight: task.weight,
    dependsOn: [...task.dependsOn],
  }
}

/** @internal Exported for unit tests. */
export function topoLayers(tasks: DependencyTask[]): DependencyTask[][] {
  const byId = new Map(tasks.map((t) => [t.id, t]))
  const remaining = new Set(tasks.map((t) => t.id))
  const layers: DependencyTask[][] = []
  while (remaining.size) {
    const layer: DependencyTask[] = []
    for (const id of remaining) {
      const t = byId.get(id)!
      if (t.dependsOn.every((d) => !remaining.has(d))) layer.push(t)
    }
    if (!layer.length) throw new Error('Dependency cycle detected')
    layers.push(layer)
    for (const t of layer) remaining.delete(t.id)
  }
  return layers
}

/** @internal Exported for unit tests. */
export function overallFromStates(states: DependencyState[]): { percent: number; message: string } {
  const totalWeight = states.reduce((s, d) => s + d.weight, 0) || 1
  let acc = 0
  let active: DependencyState | null = null
  for (const d of states) {
    const w = d.weight / totalWeight
    if (d.status === 'completed' || d.status === 'skipped') {
      acc += w * 100
    } else if (d.status === 'failed') {
      acc += w * Math.min(d.progress ?? 0, 99)
    } else if (
      d.status === 'downloading' ||
      d.status === 'installing' ||
      d.status === 'checking' ||
      d.status === 'configuring'
    ) {
      const p = d.progress ?? 50
      acc += w * p
      if (!active) active = d
    }
  }
  const percent = Math.round(Math.min(100, Math.max(0, acc)))
  const message = active
    ? STAGE_MESSAGES[active.id] || active.currentOperation || 'Installing dependencies…'
    : percent >= 100
      ? 'Dependencies ready'
      : 'Preparing installation…'
  return { percent, message }
}

export class DependencyManager extends EventEmitter {
  private states = new Map<string, DependencyState>()
  private tasks: DependencyTask[] = []
  private running: Promise<RunSetupResult> | null = null
  private aborted = false

  constructor() {
    super()
    this.tasks = allDependencyTasks()
    for (const t of this.tasks) this.states.set(t.id, initialState(t))
  }

  snapshot(): DependencyManagerSnapshot {
    const dependencies = this.tasks.map((t) => ({ ...this.states.get(t.id)! }))
    const { percent, message } = overallFromStates(dependencies)
    const anyFailed = dependencies.some((d) => d.status === 'failed')
    const allDone = dependencies.every(
      (d) => d.status === 'completed' || d.status === 'skipped',
    )
    const persisted = readInstallState()
    let phase: DependencyManagerSnapshot['phase'] = 'idle'
    if (this.running) phase = 'running'
    else if (anyFailed) phase = 'failed'
    else if (allDone) phase = 'complete'
    return {
      dependencies,
      overallPercent: percent,
      overallMessage: message,
      phase,
      setupComplete: persisted.setupComplete && allDone && !anyFailed,
    }
  }

  private emitUpdate(): void {
    this.emit('update', this.snapshot())
  }

  private makeContext(id: string): DependencyTaskContext {
    const state = () => this.states.get(id)!
    return {
      log: (stage, message, exitCode) => {
        const s = state()
        s.logs.push({ at: new Date().toISOString(), stage, message, exitCode })
        log.info(`[dep:${id}] [${stage}] ${message}`)
        this.emitUpdate()
      },
      setStatus: (status: DependencyStatus, operation?: string) => {
        const s = state()
        s.status = status
        if (operation) s.currentOperation = operation
        if (status !== 'failed') s.error = undefined
        this.emitUpdate()
      },
      setProgress: (percent) => {
        state().progress = percent
        this.emitUpdate()
      },
      setError: (message) => {
        const s = state()
        s.error = message
        s.status = 'failed'
        this.emitUpdate()
      },
      isAborted: () => this.aborted,
    }
  }

  private shouldRunTask(task: DependencyTask, opts: RunSetupOptions): boolean {
    if (opts.force) return true
    if (opts.retryIds?.includes(task.id)) return true
    const persisted = readInstallState().dependencies[task.id]
    if (persisted?.status === 'completed' || persisted?.status === 'skipped') {
      const s = this.states.get(task.id)!
      s.status = persisted.status
      s.progress = 100
      s.currentOperation = persisted.status === 'skipped' ? 'Skipped' : 'Installed'
      return false
    }
    return true
  }

  private depsFailed(task: DependencyTask): boolean {
    return task.dependsOn.some((d) => this.states.get(d)?.status === 'failed')
  }

  private depsIncomplete(task: DependencyTask): boolean {
    return task.dependsOn.some((d) => {
      const st = this.states.get(d)?.status
      return st !== 'completed' && st !== 'skipped'
    })
  }

  async runSetup(opts: RunSetupOptions = {}): Promise<RunSetupResult> {
    if (this.running) return this.running
    this.aborted = false
    setAiModelSetupJob(opts.job ?? null)

    this.running = (async () => {
      try {
        const layers = topoLayers(this.tasks)
        for (const layer of layers) {
          const runnable = layer.filter((t) => {
            if (this.depsFailed(t) || this.depsIncomplete(t)) {
              const s = this.states.get(t.id)!
              if (s.status === 'pending') {
                const blocked = this.states.get(
                  t.dependsOn.find((d) => this.states.get(d)?.status === 'failed') || '',
                )
                s.status = 'failed'
                s.error = blocked?.error || 'A required dependency failed'
                s.canRetry = false
              }
              return false
            }
            return this.shouldRunTask(t, opts)
          })

          await Promise.all(
            runnable.map(async (task) => {
              const ctx = this.makeContext(task.id)
              const s = this.states.get(task.id)!
              try {
                ctx.setStatus('checking', 'Checking…')
                const action = await task.detect(ctx)
                if (action === 'skip' && !opts.force && !opts.retryIds?.includes(task.id)) {
                  if (task.verify) await task.verify(ctx)
                  s.status = 'completed'
                  s.progress = 100
                  s.currentOperation = 'Installed'
                  markDependencyPersisted(task.id, {
                    status: 'completed',
                    progress: 100,
                    completedAt: new Date().toISOString(),
                  })
                  this.emitUpdate()
                  return
                }
                await task.install(ctx)
                if (s.status === 'skipped') {
                  s.progress = 100
                  markDependencyPersisted(task.id, {
                    status: 'skipped',
                    progress: 100,
                    completedAt: new Date().toISOString(),
                  })
                } else {
                  if (task.verify) await task.verify(ctx)
                  s.status = 'completed'
                  s.progress = 100
                  s.currentOperation = 'Installed'
                  markDependencyPersisted(task.id, {
                    status: 'completed',
                    progress: 100,
                    completedAt: new Date().toISOString(),
                  })
                }
              } catch (err) {
                const msg = err instanceof Error ? err.message : String(err)
                if (!s.error) s.error = msg
                s.status = 'failed'
                s.canRetry = true
                markDependencyPersisted(task.id, {
                  status: 'failed',
                  progress: s.progress,
                  error: s.error,
                })
                log.error(`dependency ${task.id} failed: ${msg}`)
              }
              this.emitUpdate()
            }),
          )
        }

        const snap = this.snapshot()
        if (snap.dependencies.some((d) => d.status === 'failed')) {
          markSetupComplete(false)
          return {
            ok: false,
            error: snap.dependencies.find((d) => d.status === 'failed')?.error || 'Setup failed',
          }
        }
        markSetupComplete(true)
        return { ok: true }
      } finally {
        this.running = null
        this.emitUpdate()
      }
    })()

    return this.running
  }

  async retryDependency(id: string, opts: RunSetupOptions = {}): Promise<RunSetupResult> {
    const task = this.tasks.find((t) => t.id === id)
    if (!task) return { ok: false, error: 'Unknown dependency' }
    const s = this.states.get(id)!
    Object.assign(s, initialState(task))
    s.status = 'pending'
    return this.runSetup({ ...opts, retryIds: [id], force: true })
  }

  abort(): void {
    this.aborted = true
  }

  needsSetup(): boolean {
    if (process.platform !== 'win32') return false
    const st = readInstallState()
    if (!st.setupComplete) return true
    return false
  }
}

export const dependencyManager = new DependencyManager()