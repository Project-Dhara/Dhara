import { withAuthHeaders } from './auth'

/** Keep browser/Electron download leaf short for Windows Explorer extract. */
const MAX_DOWNLOAD_LEAF = 60

function truncateDownloadFilename(name) {
  const raw = String(name || 'download.zip').trim() || 'download.zip'
  if (raw.length <= MAX_DOWNLOAD_LEAF) return raw
  const match = /\.([A-Za-z0-9]+)$/.exec(raw)
  const ext = match ? `.${match[1]}` : '.zip'
  const budget = Math.max(1, MAX_DOWNLOAD_LEAF - ext.length)
  const stem = raw.slice(0, -ext.length).slice(0, budget).replace(/[._-]+$/g, '') || 'download'
  return `${stem}${ext}`
}

function saveZipBlob(blob, filename) {
  const url = URL.createObjectURL(blob)
  const a = document.createElement('a')
  a.href = url
  a.download = truncateDownloadFilename(filename)
  a.click()
  URL.revokeObjectURL(url)
}

/**
 * Prefer short ASCII filename= over long filename*= so Windows paths stay short.
 * Fall back to a compact title/id stem when the header is missing.
 */
function filenameFromResponse(res, title, id) {
  const cd = res.headers.get('Content-Disposition') || ''
  const match = /filename\s*=\s*"([^"]+)"/i.exec(cd)
    || /filename\s*=\s*([^;]+)/i.exec(cd)
  if (match?.[1]) {
    return truncateDownloadFilename(match[1].trim().replace(/^["']|["']$/g, ''))
  }
  const star = /filename\*\s*=\s*UTF-8''([^;]+)/i.exec(cd)
  if (star?.[1]) {
    try {
      return truncateDownloadFilename(decodeURIComponent(star[1].trim()))
    } catch {
      /* fall through */
    }
  }
  const asciiId = String(id || 'release').replace(/[^A-Za-z0-9._-]+/g, '_').replace(/^_+|_+$/g, '') || 'release'
  const asciiTitle = String(title || '')
    .normalize('NFKD')
    .replace(/[^\x00-\x7F]/g, '')
    .replace(/[/\\?%*:|"<>]+/g, '_')
    .replace(/[^A-Za-z0-9._-]+/g, '_')
    .replace(/^_+|_+$/g, '')
    .slice(0, 40)
  const stem = (asciiTitle && asciiTitle.length <= 40 ? asciiTitle : asciiId).slice(0, 40)
  return truncateDownloadFilename(`${stem}_release.zip`)
}

/**
 * Download the published release ZIP for a metadata group
 * (tables + Metadata + NMDS sheets per workbook).
 * @returns {Promise<void>}
 */
export async function downloadCatalogueGroupZip(metadataId, title = '') {
  const id = String(metadataId || '').trim()
  if (!id) {
    throw new Error('No published release id to download')
  }
  const res = await fetch(
    `/api/catalogue/groups/${encodeURIComponent(id)}/download`,
    withAuthHeaders(),
  )
  if (!res.ok) {
    const text = await res.text().catch(() => '')
    throw new Error(text || `Download failed (${res.status})`)
  }
  const blob = await res.blob()
  saveZipBlob(blob, filenameFromResponse(res, title, id))
}

/**
 * Download one ZIP for every table across all metadata groups in a publish session.
 * @param {string[]} metadataIds
 * @param {string} [title]
 * @returns {Promise<void>}
 */
export async function downloadCatalogueGroupsZip(metadataIds, title = '') {
  const ids = (Array.isArray(metadataIds) ? metadataIds : [metadataIds])
    .map((id) => String(id || '').trim())
    .filter(Boolean)
  const unique = [...new Set(ids)]
  if (!unique.length) {
    throw new Error('No published release ids to download')
  }
  if (unique.length === 1) {
    return downloadCatalogueGroupZip(unique[0], title)
  }
  const res = await fetch(
    '/api/catalogue/groups/download',
    withAuthHeaders({
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ metadata_ids: unique }),
    }),
  )
  if (!res.ok) {
    const text = await res.text().catch(() => '')
    throw new Error(text || `Download failed (${res.status})`)
  }
  const blob = await res.blob()
  saveZipBlob(blob, filenameFromResponse(res, title, unique[0]))
}
