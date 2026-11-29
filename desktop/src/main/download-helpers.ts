import * as crypto from 'node:crypto'
import * as fs from 'node:fs'
import { createWriteStream } from 'node:fs'
import * as path from 'node:path'
import { Readable } from 'node:stream'

export interface DownloadProgress {
  received: number
  total: number | null
  percent: number | null
}

/**
 * Download a URL to disk with SHA256 verification and incremental progress callbacks.
 */
export async function downloadFileVerified(
  url: string,
  dest: string,
  expectedSha256: string,
  onProgress: (p: DownloadProgress) => void,
  signal?: AbortSignal,
): Promise<void> {
  const dir = path.dirname(dest)
  fs.mkdirSync(dir, { recursive: true })
  const tmp = `${dest}.partial`
  if (fs.existsSync(tmp)) fs.unlinkSync(tmp)

  const res = await fetch(url, { signal })
  if (!res.ok) throw new Error(`Download failed: HTTP ${res.status}`)
  const totalHeader = res.headers.get('content-length')
  const total = totalHeader ? Number.parseInt(totalHeader, 10) : null
  let received = 0

  const hash = crypto.createHash('sha256')
  const body = res.body
  if (!body) throw new Error('Empty response body')

  const nodeReadable = Readable.fromWeb(body as import('stream/web').ReadableStream<Uint8Array>)
  const out = createWriteStream(tmp)

  await new Promise<void>((resolve, reject) => {
    nodeReadable.on('data', (chunk: Buffer) => {
      received += chunk.length
      hash.update(chunk)
      const percent =
        total && total > 0 ? Math.min(100, Math.round((received / total) * 100)) : null
      onProgress({ received, total, percent })
    })
    nodeReadable.on('error', reject)
    out.on('error', reject)
    out.on('finish', resolve)
    nodeReadable.pipe(out)
  })

  const digest = hash.digest('hex').toLowerCase()
  const expected = expectedSha256.toLowerCase()
  if (digest !== expected) {
    fs.unlinkSync(tmp)
    throw new Error(`Checksum mismatch (expected ${expected}, got ${digest})`)
  }
  fs.renameSync(tmp, dest)
}