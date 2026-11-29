import { DependencyTask } from '../dependency-types'
import { aiModelDependency } from './ai-model'
import { dharaBackendDependency } from './dhara-backend'
import { ollamaRuntimeDependency } from './ollama-runtime'
import { postgresqlRuntimeDependency } from './postgresql-runtime'
import { pythonPackagesDependency } from './python-packages'
import { pythonRuntimeDependency } from './python-runtime'

export function allDependencyTasks(): DependencyTask[] {
  return [
    pythonRuntimeDependency,
    postgresqlRuntimeDependency,
    pythonPackagesDependency,
    dharaBackendDependency,
    ollamaRuntimeDependency,
    aiModelDependency,
  ]
}