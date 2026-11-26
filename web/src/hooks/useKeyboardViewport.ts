import { useEffect } from 'react'

/** The visual viewport is this much shorter than the layout viewport: the on-screen keyboard is up. */
export const KB_THRESHOLD_PX = 120

type Win = Pick<Window, 'innerHeight' | 'visualViewport'>

/**
 * iOS keeps the layout viewport (and `100dvh`, `env(safe-area-inset-bottom)`) as it is while the
 * keyboard is open; only the visual viewport shrinks. This follows the visual viewport and sets on
 * `<html>`:
 *
 * - class `kb-open` while the keyboard is up (not on pinch zoom),
 * - `--vvh` (visible height), `--vv-top` (its offset in the layout viewport) and `--kb` (keyboard height).
 *
 * CSS (index.css) then hides the tab bar, drops the safe-area padding and pins `[data-kb-fit]`
 * screens (cmux chat, the code sheet) to the visible area, so the composer sits right on the keyboard.
 * Android Chrome resizes the layout instead (`interactive-widget=resizes-content`); this then stays off.
 */
export function installKeyboardViewport(win: Win = window, root: HTMLElement = document.documentElement): () => void {
  const vv = win.visualViewport
  if (!vv) return () => {}
  const clear = () => {
    root.classList.remove('kb-open')
    for (const p of ['--vvh', '--vv-top', '--kb']) root.style.removeProperty(p)
  }
  const update = () => {
    const scale = vv.scale || 1
    const hidden = win.innerHeight - vv.height
    if (scale > 1.01 || hidden <= KB_THRESHOLD_PX) {
      clear()
      return
    }
    root.classList.add('kb-open')
    root.style.setProperty('--vvh', `${Math.round(vv.height)}px`)
    root.style.setProperty('--vv-top', `${Math.round(vv.offsetTop)}px`)
    root.style.setProperty('--kb', `${Math.max(0, Math.round(hidden - vv.offsetTop))}px`)
  }
  vv.addEventListener('resize', update)
  vv.addEventListener('scroll', update)
  update()
  return () => {
    vv.removeEventListener('resize', update)
    vv.removeEventListener('scroll', update)
    clear()
  }
}

export function useKeyboardViewport(): void {
  useEffect(() => installKeyboardViewport(), [])
}
