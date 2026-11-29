// Sandboxed preload for the splash window. Only `electron` may be required here.
import { contextBridge, ipcRenderer } from 'electron'

type Action = 'start' | 'open-logs' | 'copy-diagnostics' | 'quit' | 'setup-retry'

contextBridge.exposeInMainWorld('dharaSplash', {
  /** Last splash state (progress and/or dependency snapshot). */
  ready: () => ipcRenderer.invoke('splash:ready'),
  onProgress: (cb: (evt: unknown) => void) => {
    const handler = (_e: unknown, payload: unknown) => cb(payload)
    ipcRenderer.on('splash:progress', handler)
    return () => ipcRenderer.removeListener('splash:progress', handler)
  },
  onDependencies: (cb: (snap: unknown) => void) => {
    const handler = (_e: unknown, payload: unknown) => cb(payload)
    ipcRenderer.on('splash:dependencies', handler)
    return () => ipcRenderer.removeListener('splash:dependencies', handler)
  },
  action: (a: Action) => ipcRenderer.invoke('splash:action', a),
  retryDependency: (id: string) => ipcRenderer.invoke('splash:retry-dependency', id),
})