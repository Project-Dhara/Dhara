import * as fs from 'node:fs'
import * as path from 'node:path'
import { DependencyTask } from '../dependency-types'
import { runtime } from '../paths'

export const dharaBackendDependency: DependencyTask = {
  id: 'dhara-backend',
  name: 'DHARA Backend',
  description: 'Application server and background worker sources',
  weight: 1,
  dependsOn: ['python-packages'],

  async detect(ctx) {
    const mainPy = path.join(runtime.backendDir(), 'main.py')
    const alembic = path.join(runtime.backendDir(), 'alembic.ini')
    const migrations = path.join(runtime.backendDir(), 'migrations')
    if (!fs.existsSync(mainPy) || !fs.existsSync(alembic) || !fs.existsSync(migrations)) {
      return 'install'
    }
    const ui = path.join(runtime.frontendDir(), 'index.html')
    if (!fs.existsSync(ui)) return 'install'
    return 'skip'
  },

  async install(ctx) {
    ctx.setStatus('checking', 'Verifying Dhara application files…')
    const checks: Array<[string, string]> = [
      ['main.py', path.join(runtime.backendDir(), 'main.py')],
      ['alembic.ini', path.join(runtime.backendDir(), 'alembic.ini')],
      ['migrations/', path.join(runtime.backendDir(), 'migrations')],
      ['frontend UI', path.join(runtime.frontendDir(), 'index.html')],
    ]
    for (const [label, p] of checks) {
      if (!fs.existsSync(p)) {
        ctx.setError(`Dhara is missing ${label}. Please reinstall.`)
        throw new Error(`missing ${p}`)
      }
    }
    ctx.setProgress(100)
  },
}