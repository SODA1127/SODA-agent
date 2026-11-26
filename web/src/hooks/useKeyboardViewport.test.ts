import { describe, expect, it } from 'vitest'
import { installKeyboardViewport, KB_THRESHOLD_PX } from './useKeyboardViewport'

function fakeViewport(innerHeight = 844) {
  const vv = Object.assign(new EventTarget(), { height: innerHeight, width: 390, offsetTop: 0, offsetLeft: 0, scale: 1 })
  const win = { innerHeight, visualViewport: vv as unknown as VisualViewport }
  const set = (p: Partial<typeof vv>) => {
    Object.assign(vv, p)
    vv.dispatchEvent(new Event('resize'))
  }
  return { win, set }
}

describe('installKeyboardViewport', () => {
  it('sets kb-open and the viewport vars while the keyboard is up, and clears them after', () => {
    const root = document.createElement('html')
    const { win, set } = fakeViewport()
    const stop = installKeyboardViewport(win, root)
    expect(root.classList.contains('kb-open')).toBe(false)
    set({ height: 508, offsetTop: 12 })
    expect(root.classList.contains('kb-open')).toBe(true)
    expect(root.style.getPropertyValue('--vvh')).toBe('508px')
    expect(root.style.getPropertyValue('--vv-top')).toBe('12px')
    expect(root.style.getPropertyValue('--kb')).toBe('324px')
    set({ height: 844, offsetTop: 0 })
    expect(root.classList.contains('kb-open')).toBe(false)
    expect(root.style.getPropertyValue('--vvh')).toBe('')
    set({ height: 500 })
    stop()
    expect(root.classList.contains('kb-open')).toBe(false)
  })

  it('ignores small changes (URL bar) and pinch zoom', () => {
    const root = document.createElement('html')
    const { win, set } = fakeViewport()
    installKeyboardViewport(win, root)
    set({ height: 844 - KB_THRESHOLD_PX + 10 })
    expect(root.classList.contains('kb-open')).toBe(false)
    set({ height: 422, scale: 2 })
    expect(root.classList.contains('kb-open')).toBe(false)
  })

  it('does nothing without VisualViewport', () => {
    const root = document.createElement('html')
    expect(() => installKeyboardViewport({ innerHeight: 800, visualViewport: null }, root)()).not.toThrow()
  })
})
