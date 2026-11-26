// Saving a fetched blob: the share sheet on touch devices that can share files (iOS "파일에 저장",
// 사진 앱), otherwise an <a download> on a blob URL.

export type SaveResult = 'shared' | 'downloaded' | 'cancelled'

/** Touch-first device (phones, tablets): the share sheet is the way to keep a file. */
export function prefersShareSheet(): boolean {
  if (typeof navigator === 'undefined') return false
  const ua = navigator.userAgent || ''
  const ios = /iPad|iPhone|iPod/.test(ua) || (/Macintosh/.test(ua) && navigator.maxTouchPoints > 1)
  const coarse = typeof window !== 'undefined' && typeof window.matchMedia === 'function' && window.matchMedia('(pointer: coarse)').matches
  return ios || coarse
}

export function downloadBlob(blob: Blob, name: string): void {
  const url = URL.createObjectURL(blob)
  const a = document.createElement('a')
  a.href = url
  a.download = name
  a.rel = 'noopener'
  a.style.display = 'none'
  document.body.append(a)
  a.click()
  a.remove()
  setTimeout(() => URL.revokeObjectURL(url), 60_000)
}

export async function saveBlob(blob: Blob, name: string): Promise<SaveResult> {
  if (prefersShareSheet() && typeof navigator.share === 'function' && typeof File !== 'undefined') {
    const file = new File([blob], name, { type: blob.type })
    if (typeof navigator.canShare !== 'function' || navigator.canShare({ files: [file] })) {
      try {
        await navigator.share({ files: [file] })
        return 'shared'
      } catch (e) {
        if (e instanceof Error && e.name === 'AbortError') return 'cancelled'
        // NotAllowedError (no user gesture left) and friends: fall back to a download
      }
    }
  }
  downloadBlob(blob, name)
  return 'downloaded'
}

const EXT: Record<string, string> = {
  'image/png': 'png', 'image/jpeg': 'jpg', 'image/webp': 'webp', 'image/gif': 'gif',
  'video/mp4': 'mp4', 'video/quicktime': 'mov', 'video/webm': 'webm',
}

/** File name to save under: the caption, else `claude-<ref>.<ext>`. */
export function saveName(name: string | undefined, ref: string, mime: string): string {
  if (name) return name
  return `claude-${ref.replace(/[^a-z0-9]+/gi, '-')}.${EXT[mime] ?? 'bin'}`
}
