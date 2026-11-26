import { afterEach, describe, expect, it, vi } from 'vitest'
import { applyUpdate, captureInstallPrompt, isIos, isStandalone, promptInstall, pwaStore, registerServiceWorker, resetPwaForTests } from './pwa'

class FakeTarget extends EventTarget {}

function fakeWorker(state = 'installing') {
  const w = new FakeTarget() as FakeTarget & { state: string; postMessage: ReturnType<typeof vi.fn> }
  w.state = state
  w.postMessage = vi.fn()
  return w
}

function fakeContainer(controller: unknown) {
  const reg = new FakeTarget() as FakeTarget & {
    waiting: unknown
    installing: unknown
    update: ReturnType<typeof vi.fn>
  }
  reg.waiting = null
  reg.installing = null
  reg.update = vi.fn(async () => {})
  const container = new FakeTarget() as FakeTarget & { controller: unknown; register: ReturnType<typeof vi.fn> }
  container.controller = controller
  container.register = vi.fn(async () => reg)
  return { reg, container }
}

afterEach(() => resetPwaForTests())

describe('service worker updates', () => {
  it('first install is not an update and does not reload', async () => {
    const { reg, container } = fakeContainer(null)
    const reload = vi.fn()
    await registerServiceWorker(container as unknown as ServiceWorkerContainer, reload)
    expect(container.register).toHaveBeenCalledWith('/sw.js', { scope: '/' })
    const w = fakeWorker()
    reg.installing = w
    reg.dispatchEvent(new Event('updatefound'))
    w.state = 'installed'
    w.dispatchEvent(new Event('statechange'))
    expect(pwaStore.get().updateReady).toBe(false)
    container.dispatchEvent(new Event('controllerchange')) // clients.claim on first visit
    expect(reload).not.toHaveBeenCalled()
  })

  it('a new worker waiting under a controller shows the banner; 업데이트 activates and reloads once', async () => {
    const { reg, container } = fakeContainer({})
    const reload = vi.fn()
    await registerServiceWorker(container as unknown as ServiceWorkerContainer, reload)
    const w = fakeWorker()
    reg.installing = w
    reg.dispatchEvent(new Event('updatefound'))
    w.state = 'installed'
    w.dispatchEvent(new Event('statechange'))
    expect(pwaStore.get().updateReady).toBe(true)
    applyUpdate()
    expect(w.postMessage).toHaveBeenCalledWith({ type: 'SKIP_WAITING' })
    container.dispatchEvent(new Event('controllerchange'))
    container.dispatchEvent(new Event('controllerchange'))
    expect(reload).toHaveBeenCalledTimes(1)
  })

  it('a worker already waiting at load is offered too', async () => {
    const { reg, container } = fakeContainer({})
    reg.waiting = fakeWorker('installed')
    await registerServiceWorker(container as unknown as ServiceWorkerContainer, vi.fn())
    expect(pwaStore.get().updateReady).toBe(true)
  })
})

describe('install prompt and standalone', () => {
  it('keeps beforeinstallprompt for the Settings button', async () => {
    const win = new FakeTarget()
    captureInstallPrompt(win as unknown as Window)
    const e = Object.assign(new Event('beforeinstallprompt', { cancelable: true }), {
      prompt: vi.fn(async () => {}),
      userChoice: Promise.resolve({ outcome: 'accepted' as const }),
    })
    win.dispatchEvent(e)
    expect(e.defaultPrevented).toBe(true)
    expect(pwaStore.get().canInstall).toBe(true)
    expect(await promptInstall()).toBe('accepted')
    expect(e.prompt).toHaveBeenCalled()
    expect(pwaStore.get().canInstall).toBe(false)
    expect(await promptInstall()).toBe('unavailable')
  })

  it('detects standalone and iOS', () => {
    const win = (standalone: boolean, media: boolean) =>
      ({ navigator: { standalone }, matchMedia: () => ({ matches: media }) }) as unknown as Window
    expect(isStandalone(win(true, false))).toBe(true)
    expect(isStandalone(win(false, true))).toBe(true)
    expect(isStandalone(win(false, false))).toBe(false)
    const nav = (userAgent: string, platform = '', maxTouchPoints = 0) => ({ userAgent, platform, maxTouchPoints }) as Navigator
    expect(isIos(nav('Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X)'))).toBe(true)
    expect(isIos(nav('Mozilla/5.0 (Macintosh)', 'MacIntel', 5))).toBe(true) // iPadOS
    expect(isIos(nav('Mozilla/5.0 (Linux; Android 15)'))).toBe(false)
  })
})
