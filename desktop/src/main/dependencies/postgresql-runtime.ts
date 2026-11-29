import * as fs from 'node:fs'
import { DependencyTask } from '../dependency-types'
import { runtime } from '../paths'

const REQUIRED = [
  'postgres.exe',
  'initdb.exe',
  'pg_ctl.exe',
  'pg_dump.exe',
  'pg_restore.exe',
  'psql.exe',
  'pg_isready.exe',
]

export const postgresqlRuntimeDependency: DependencyTask = {
  id: 'postgresql-runtime',
  name: 'Database Runtime',
  description: 'Local PostgreSQL database bundled with Dhara',
  weight: 1.2,
  dependsOn: [],

  async detect(ctx) {
    const missing = REQUIRED.filter((f) => !fs.existsSync(runtime.pgBin(f)))
    if (missing.length) {
      ctx.log('detect', `Missing: ${missing.join(', ')}`)
      return 'install'
    }
    const shareBki = `${runtime.pgsqlRoot()}\\share\\postgres.bki`
    if (!fs.existsSync(shareBki)) return 'install'
    return 'skip'
  },

  async install(ctx) {
    ctx.setStatus('checking', 'Verifying database runtime…')
    const missing = REQUIRED.filter((f) => !fs.existsSync(runtime.pgBin(f)))
    if (missing.length) {
      ctx.setError('Database components are missing or damaged. Please reinstall Dhara.')
      throw new Error(`pgsql missing: ${missing.join(', ')}`)
    }
    const vec = `${runtime.pgsqlRoot()}\\lib\\vector.dll`
    if (!fs.existsSync(vec)) {
      ctx.log('verify', 'pgvector extension not bundled — semantic features may be limited')
    }
    ctx.setProgress(100)
  },
}