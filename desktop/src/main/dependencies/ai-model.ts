import { JobObject } from '../job-object'
import { isGemmaTermsAcceptedForCurrentHash } from '../gemma-terms'
import { DependencyTask } from '../dependency-types'
import { ensureOllamaRunning } from '../ollama-process'
import {
  LOCAL_MODEL_ID,
  getPullStatus,
  isLocalModelPresent,
  ollamaStatus,
  pullStart,
} from '../ollama'
import { log } from '../logger'

let setupJob: JobObject | null = null

export function setAiModelSetupJob(job: JobObject | null): void {
  setupJob = job
}

function sleep(ms: number): Promise<void> {
  return new Promise((r) => setTimeout(r, ms))
}

export const aiModelDependency: DependencyTask = {
  id: 'ai-model',
  name: 'AI Model',
  description: `Local language model (${LOCAL_MODEL_ID}) for optional on-device features`,
  weight: 2.5,
  dependsOn: ['ollama-runtime'],

  async detect(ctx) {
    if (!isGemmaTermsAcceptedForCurrentHash()) {
      ctx.log('detect', 'Gemma terms not accepted — model download will be skipped')
      return 'install'
    }
    ctx.setStatus('checking', 'Checking for AI model…')
    const st = await ollamaStatus({ ensure: false, job: setupJob })
    if (st.modelPresent) {
      ctx.log('detect', `${LOCAL_MODEL_ID} already present`)
      return 'skip'
    }
    return 'install'
  },

  async install(ctx) {
    if (!isGemmaTermsAcceptedForCurrentHash()) {
      ctx.setStatus('skipped', 'Skipped — accept Gemma Terms in Settings to download')
      ctx.setProgress(100)
      return
    }

    ctx.setStatus('configuring', 'Starting local AI engine…')
    const started = await ensureOllamaRunning(setupJob ?? undefined)
    if (!started.reachable) {
      ctx.setError(started.error || 'Could not start the local AI engine')
      throw new Error('ollama not reachable for model pull')
    }

    const st = await ollamaStatus({ ensure: false, job: setupJob })
    if (st.modelPresent) {
      ctx.setProgress(100)
      return
    }

    if (!st.diskOk) {
      ctx.setError(st.diskMessage || 'Not enough disk space to download the AI model')
      throw new Error('disk full')
    }

    ctx.setStatus('downloading', `Downloading ${LOCAL_MODEL_ID}…`)
    await pullStart(null, { job: setupJob ?? undefined })

    const deadline = Date.now() + 6 * 60 * 60_000
    while (Date.now() < deadline) {
      if (ctx.isAborted()) throw new Error('setup aborted')
      const pull = getPullStatus()
      if (pull.phase === 'success') {
        ctx.setProgress(100)
        return
      }
      if (pull.phase === 'error' || pull.phase === 'cancelled') {
        ctx.setError(pull.error || 'Model download failed')
        throw new Error(pull.error || 'model pull failed')
      }
      if (pull.percent != null) ctx.setProgress(pull.percent)
      else ctx.setProgress(null)
      if (pull.status) ctx.setStatus('downloading', pull.status)

      const status = await ollamaStatus({ ensure: false, job: setupJob })
      if (status.modelPresent) {
        ctx.setProgress(100)
        return
      }
      await sleep(500)
    }
    log.warn('ai-model dependency: pull timed out waiting for completion')
    const final = await ollamaStatus({ ensure: false, job: setupJob })
    if (isLocalModelPresent(final.models)) {
      ctx.setProgress(100)
      return
    }
    ctx.setError('Model download is taking longer than expected. You can retry from the installer.')
    throw new Error('model pull timeout')
  },
}