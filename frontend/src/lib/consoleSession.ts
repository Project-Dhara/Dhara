import { clearKydsSavedThisSession, resetMineKyds } from './kydsFilled'

const CONSOLE_RETURN_PATH_KEY = 'dhara_console_return_path'
const APPEND_FILES_KEY = 'dhara_console_append_files_v1'
const WORKSPACE_USER_EMAIL_KEY = 'dhara_workspace_user_email'
const CONSOLE_STATE_KEY = 'dhara_console_state_v1'
const CLASSIFY_DRAFT_KEY = 'dhara_classify_draft_v1'
const PDF_PIPELINE_PREFIX = 'dhara_pdf_pipeline_v1_'
const NCO_JOB_PREFIX = 'dhara:nco-job:'
const CONSOLE_TABLE_EDIT_PREFIX = 'dhara_console_table_edit_v1_'
const KYDS_SAVED_SESSION_KEY = 'dhara_kyds_saved_v1'

const WORKSPACE_LOCAL_KEYS = [
  'dhara.datasetIdConfig',
  'dhara.metadataRequiredFields',
  'dhara.metadataStandard',
  'dhara.llmProvider',
  'dhara-console-table-edit',
  'dhara-pdf-table-edit',
] as const

function normalizeEmail(email: string | null | undefined): string {
  return String(email || '').trim().toLowerCase()
}

function removeSessionKeysByPrefix(prefix: string) {
  try {
    const keys: string[] = []
    for (let i = 0; i < sessionStorage.length; i += 1) {
      const key = sessionStorage.key(i)
      if (key && key.startsWith(prefix)) keys.push(key)
    }
    keys.forEach((key) => sessionStorage.removeItem(key))
  } catch {
    // best-effort
  }
}

function sessionHasPrefix(prefix: string): boolean {
  try {
    for (let i = 0; i < sessionStorage.length; i += 1) {
      const key = sessionStorage.key(i)
      if (key && key.startsWith(prefix)) return true
    }
  } catch {
    // best-effort
  }
  return false
}

export function getWorkspaceUserEmail(): string | null {
  try {
    const raw = sessionStorage.getItem(WORKSPACE_USER_EMAIL_KEY)
    const email = normalizeEmail(raw)
    return email || null
  } catch {
    return null
  }
}

export function setWorkspaceUserEmail(email: string) {
  try {
    const next = normalizeEmail(email)
    if (!next) {
      sessionStorage.removeItem(WORKSPACE_USER_EMAIL_KEY)
      return
    }
    sessionStorage.setItem(WORKSPACE_USER_EMAIL_KEY, next)
  } catch {
    // best-effort
  }
}

/** True if any wipeable workspace key exists (used for untagged migration). */
export function hasWorkspaceBrowserData(): boolean {
  try {
    if (
      sessionStorage.getItem(CONSOLE_STATE_KEY)
      || sessionStorage.getItem(CLASSIFY_DRAFT_KEY)
      || sessionStorage.getItem(CONSOLE_RETURN_PATH_KEY)
      || sessionStorage.getItem(APPEND_FILES_KEY)
      || sessionStorage.getItem(KYDS_SAVED_SESSION_KEY)
    ) {
      return true
    }
  } catch {
    // best-effort
  }
  if (sessionHasPrefix(PDF_PIPELINE_PREFIX)) return true
  if (sessionHasPrefix(NCO_JOB_PREFIX)) return true
  if (sessionHasPrefix(CONSOLE_TABLE_EDIT_PREFIX)) return true
  try {
    for (const key of WORKSPACE_LOCAL_KEYS) {
      if (localStorage.getItem(key)) return true
    }
  } catch {
    // best-effort
  }
  return false
}

/** Wipe non-catalogue browser workspace and clear the owner tag. */
export function clearUserWorkspaceBrowserState() {
  try {
    sessionStorage.removeItem(CONSOLE_STATE_KEY)
    sessionStorage.removeItem(CLASSIFY_DRAFT_KEY)
    sessionStorage.removeItem(WORKSPACE_USER_EMAIL_KEY)
  } catch {
    // best-effort
  }
  clearConsoleReturnPath()
  clearAllPdfPipelineState()
  clearAppendFilesMode()
  removeSessionKeysByPrefix(NCO_JOB_PREFIX)
  removeSessionKeysByPrefix(CONSOLE_TABLE_EDIT_PREFIX)
  clearKydsSavedThisSession()
  try {
    for (const key of WORKSPACE_LOCAL_KEYS) {
      localStorage.removeItem(key)
    }
  } catch {
    // best-effort
  }
}

/**
 * Apply ownership on credential login (not restoreSession).
 * Untagged leftover data is treated as unknown ownership and cleared once.
 */
export function applyWorkspaceOwnershipOnLogin(email: string) {
  const next = normalizeEmail(email)
  const prev = getWorkspaceUserEmail()
  if (prev) {
    if (prev !== next) {
      clearUserWorkspaceBrowserState()
    }
  } else if (hasWorkspaceBrowserData()) {
    clearUserWorkspaceBrowserState()
  }
  setWorkspaceUserEmail(next)
}

/** Full-page table editors — never treat these as the Console landing target. */
function isConsoleEditorPath(pathname: string) {
  return pathname.includes('/edit')
}

/**
 * Keep the latest Console location so AppShell → Console restores the same
 * place (Excel/SQL `/console` step flow, or a PDF processing/review/grouping
 * deep link). Visiting `/console` itself must overwrite any older PDF job
 * path — otherwise sidebar return jumps back to a stale preview.
 */
export function rememberConsoleReturnPath(pathname: string) {
  try {
    if (!pathname.startsWith('/console')) return
    if (isConsoleEditorPath(pathname)) return
    sessionStorage.setItem(CONSOLE_RETURN_PATH_KEY, pathname)
  } catch {
    // best-effort
  }
}

export function getConsoleReturnPath(): string | null {
  try {
    const path = sessionStorage.getItem(CONSOLE_RETURN_PATH_KEY)
    if (!path || !path.startsWith('/console')) return null
    if (isConsoleEditorPath(path)) return '/console'
    return path
  } catch {
    return null
  }
}

export function clearConsoleReturnPath() {
  try {
    sessionStorage.removeItem(CONSOLE_RETURN_PATH_KEY)
  } catch {
    // best-effort
  }
}

/** Clear every PDF pipeline snapshot (one key per jobId). */
export function clearAllPdfPipelineState() {
  removeSessionKeysByPrefix(PDF_PIPELINE_PREFIX)
}

export type AppendFilesMode = {
  jobId: string
  existingFilenames: string[]
  returnPath?: string | null
}

export function clearAppendFilesMode() {
  try {
    sessionStorage.removeItem(APPEND_FILES_KEY)
  } catch {
    // best-effort
  }
}

/** Alias for goToConsoleFiles — same wipe as auth workspace clear. */
export function clearConsoleSession() {
  clearUserWorkspaceBrowserState()
}

/** Leave a PDF (or finished) job and open a fresh Files screen. */
export function goToConsoleFiles(router: { push: (href: string) => void }) {
  clearConsoleSession()
  // Drop any prior upload's KYDS so Preview/Files don't show a stale dataset name.
  void resetMineKyds()
  rememberConsoleReturnPath('/console')
  router.push('/console')
}

/** Drop cached grouping so new tables are picked up after an append extract. */
function invalidatePdfGroupingCache(jobId: string) {
  try {
    const key = `${PDF_PIPELINE_PREFIX}${jobId}`
    const raw = sessionStorage.getItem(key)
    if (!raw) return
    const parsed = JSON.parse(raw)
    if (!parsed || typeof parsed !== 'object') return
    delete parsed.matchResult
    delete parsed.autoSnapshot
    parsed.manualGrouping = false
    sessionStorage.setItem(key, JSON.stringify(parsed))
  } catch {
    // best-effort
  }
}

/** Keep the current job and open Files in "add more" mode (no session wipe). */
export function beginAppendFilesMode(
  router: { push: (href: string) => void },
  opts: AppendFilesMode,
) {
  try {
    sessionStorage.setItem(APPEND_FILES_KEY, JSON.stringify({
      jobId: opts.jobId,
      existingFilenames: sanitizeExistingFilenames(opts.existingFilenames || []),
      returnPath: opts.returnPath || null,
    }))
  } catch {
    // best-effort
  }
  if (opts.jobId) invalidatePdfGroupingCache(opts.jobId)
  // Clear Excel/SQL console snapshot so Files opens at step 1; keep PDF pipeline.
  try {
    sessionStorage.removeItem(CONSOLE_STATE_KEY)
    sessionStorage.removeItem(CLASSIFY_DRAFT_KEY)
  } catch {
    // best-effort
  }
  rememberConsoleReturnPath('/console')
  router.push('/console')
}

function sanitizeExistingFilenames(list: unknown): string[] {
  const out: string[] = []
  const seen = new Set<string>()
  for (const raw of Array.isArray(list) ? list : []) {
    const s = String(raw || '').trim()
    if (!s) continue
    // Drop batch summary labels left over from earlier appends.
    if (/^\d+\s+files?$/i.test(s)) continue
    if (/;\s*\+/.test(s) || (s.includes(';') && /\+\S/.test(s))) continue
    if (seen.has(s)) continue
    seen.add(s)
    out.push(s)
  }
  return out
}

export function getAppendFilesMode(): AppendFilesMode | null {
  try {
    const raw = sessionStorage.getItem(APPEND_FILES_KEY)
    if (!raw) return null
    const parsed = JSON.parse(raw)
    if (!parsed?.jobId) return null
    return {
      jobId: String(parsed.jobId),
      existingFilenames: sanitizeExistingFilenames(parsed.existingFilenames),
      returnPath: parsed.returnPath ? String(parsed.returnPath) : null,
    }
  } catch {
    return null
  }
}

/** Highest stage reached for a PDF job (session). Defaults to Preview (2). */
export function pdfPipelineMaxStepReached(jobId: string | null | undefined): number {
  if (!jobId) return 0
  try {
    const raw = sessionStorage.getItem(`${PDF_PIPELINE_PREFIX}${jobId}`)
    if (raw) {
      const parsed = JSON.parse(raw)
      const n = Number(parsed?.maxStepReached)
      if (Number.isFinite(n) && n >= 1) return n
    }
  } catch {
    // best-effort
  }
  // Append mode is entered from review/grouping — Preview is always valid.
  return 2
}

/**
 * Leave "add more files" and open a PDF pipeline stage for the same job.
 * Stage 2 → review; 3+ → grouping (later steps live on that page).
 */
export function leaveAppendFilesToPdfStep(
  router: { push: (href: string) => void },
  opts: { jobId: string; targetStep?: number; returnPath?: string | null },
) {
  clearAppendFilesMode()
  const jobId = opts.jobId
  const target = opts.targetStep
  const q = `jobId=${encodeURIComponent(jobId)}`
  if (target == null || target <= 1) {
    router.push(opts.returnPath || `/console/review?${q}`)
    return
  }
  if (target === 2) {
    router.push(`/console/review?${q}`)
    return
  }
  router.push(`/console/grouping?${q}`)
}
