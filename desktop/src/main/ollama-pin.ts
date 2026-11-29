/** Pinned Ollama Windows standalone distribution (must match scripts/fetch-ollama.ps1). */
export const OLLAMA_PIN = {
  version: '0.40.18',
  sha256: 'ca97292ac1e9acc77fcf473bb2741fa6acd12e3798f261b419680068b7cc4c16',
  zipName: 'ollama-windows-amd64.zip',
  tag(version: string): string {
    return version.startsWith('v') ? version : `v${version}`
  },
  downloadUrl(version: string): string {
    const tag = OLLAMA_PIN.tag(version)
    return `https://github.com/ollama/ollama/releases/download/${tag}/${OLLAMA_PIN.zipName}`
  },
} as const