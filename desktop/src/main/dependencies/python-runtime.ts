import * as fs from 'node:fs'
import * as path from 'node:path'
import { DependencyTask } from '../dependency-types'
import { runtime } from '../paths'

const PY_VERSION_HINT = '3.11'

export const pythonRuntimeDependency: DependencyTask = {
  id: 'python-runtime',
  name: 'Python Runtime',
  description: 'Embedded Python used to run Dhara services locally',
  weight: 1.2,
  dependsOn: [],

  async detect(ctx) {
    const exe = runtime.pythonExe()
    ctx.log('detect', `Checking ${exe}`)
    if (!fs.existsSync(exe)) return 'install'
    return 'skip'
  },

  async install(ctx) {
    ctx.setStatus('checking', 'Verifying Python runtime…')
    const dir = runtime.pythonDir()
    const exe = runtime.pythonExe()
    if (!fs.existsSync(exe)) {
      ctx.setError('Python runtime is missing from this installation. Please reinstall Dhara.')
      throw new Error('python.exe missing')
    }
  },

  async verify(ctx) {
    ctx.setStatus('configuring', 'Validating Python version…')
    const dir = runtime.pythonDir()
    const major = path.basename(dir)
    ctx.log('verify', `Python embeddable present (${PY_VERSION_HINT}.x expected)`)
    const pth = fs.readdirSync(dir).find((f) => f.endsWith('._pth'))
    if (!pth) {
      ctx.setError('Python configuration file is missing. Please reinstall Dhara.')
      throw new Error('python._pth missing')
    }
    ctx.setProgress(100)
  },
}