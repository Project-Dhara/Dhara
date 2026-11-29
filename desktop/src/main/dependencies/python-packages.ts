import * as fs from 'node:fs'
import * as path from 'node:path'
import { DependencyTask } from '../dependency-types'
import { runtime } from '../paths'

const KEY_PACKAGES = ['uvicorn', 'sqlalchemy', 'fastapi', 'alembic']

export const pythonPackagesDependency: DependencyTask = {
  id: 'python-packages',
  name: 'Python Packages',
  description: 'Dhara backend libraries for the embedded Python environment',
  weight: 1.5,
  dependsOn: ['python-runtime'],

  async detect(ctx) {
    const site = path.join(runtime.pythonDir(), 'Lib', 'site-packages')
    const stamp = path.join(runtime.pythonDir(), '.requirements.sha256')
    const missing = KEY_PACKAGES.filter((p) => !fs.existsSync(path.join(site, p)))
    if (missing.length) {
      ctx.log('detect', `Missing packages: ${missing.join(', ')}`)
      return 'install'
    }
    if (!fs.existsSync(stamp)) {
      ctx.log('detect', 'Requirements stamp missing — treating environment as valid if packages exist')
    }
    return 'skip'
  },

  async install(ctx) {
    ctx.setStatus('checking', 'Verifying Python packages…')
    const site = path.join(runtime.pythonDir(), 'Lib', 'site-packages')
    const missing = KEY_PACKAGES.filter((p) => !fs.existsSync(path.join(site, p)))
    if (missing.length) {
      ctx.setError(
        `Required Python packages are missing (${missing.join(', ')}). Please reinstall Dhara.`,
      )
      throw new Error(`packages missing: ${missing.join(', ')}`)
    }
    ctx.setProgress(100)
  },
}