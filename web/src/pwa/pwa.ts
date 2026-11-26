// PWA glue: service worker registration and update flow, install prompt, standalone detection.
// Plain module state with subscribe/get so React can read it via useSyncExternalStore.

interface BeforeInstallPromptEvent extends Event {
  prompt(): Promise<void>
  userChoice: Promise<{ outcome: 'accepted' | 'dismissed' }>
}

export interface PwaState {
  /** A new service worker is installed and waiting for the user to accept the update. */
  updateReady: boolean
  /** Chromium's install prompt is available (Android, desktop Chrome/Edge). */
  canInstall: boolean
}

let state: PwaState = { updateReady: false, canInstall: false }
const listeners = new Set<() => void>()
let waiting: ServiceWorker | null = null
let installEvent: BeforeInstallPromptEvent | null = null
let reloadOnControllerChange = false

function set(patch: Partial<PwaState>): void {
  state = { ...state, ...patch }
  for (const l of listeners) l()
}

export const pwaStore = {
  subscribe(listener: () => void): () => void {
    listeners.add(listener)
    return () => listeners.delete(listener)
  },
  get: (): PwaState => state,
}

function markWaiting(worker: ServiceWorker | null): void {
  waiting = worker
  set({ updateReady: !!worker })
}

/** Watches a registration for a new worker that finishes installing while an old one controls the page. */
export function watchRegistration(reg: ServiceWorkerRegistration, container: ServiceWorkerContainer): void {
  if (reg.waiting && container.controller) markWaiting(reg.waiting)
  reg.addEventListener('updatefound', () => {
    const next = reg.installing
    if (!next) return
    next.addEventListener('statechange', () => {
      // No controller means this is the first install, not an update.
      if (next.state === 'installed' && container.controller) markWaiting(next)
    })
  })
}

/** The "업데이트" button: activate the waiting worker, then reload once it controls the page. */
export function applyUpdate(): void {
  if (!waiting) return
  reloadOnControllerChange = true
  waiting.postMessage({ type: 'SKIP_WAITING' })
}

/** Registers /sw.js. Call only in production builds. */
export async function registerServiceWorker(
  container: ServiceWorkerContainer | undefined = typeof navigator === 'undefined' ? undefined : navigator.serviceWorker,
  reload: () => void = () => window.location.reload(),
): Promise<ServiceWorkerRegistration | undefined> {
  if (!container) return undefined
  container.addEventListener('controllerchange', () => {
    // Only after the user asked: the first install also fires controllerchange (clients.claim).
    if (!reloadOnControllerChange) return
    reloadOnControllerChange = false
    reload()
  })
  const reg = await container.register('/sw.js', { scope: '/' })
  watchRegistration(reg, container)
  // Look for a new version when the app comes back to the foreground, and hourly.
  const check = () => void reg.update().catch(() => undefined)
  document.addEventListener('visibilitychange', () => document.visibilityState === 'visible' && check())
  setInterval(check, 60 * 60 * 1000)
  return reg
}

/** Keeps Chromium's install prompt for the Settings button. Call early: the event fires once, soon after load. */
export function captureInstallPrompt(target: Window = window): void {
  target.addEventListener('beforeinstallprompt', (e) => {
    e.preventDefault()
    installEvent = e as BeforeInstallPromptEvent
    set({ canInstall: true })
  })
  target.addEventListener('appinstalled', () => {
    installEvent = null
    set({ canInstall: false })
  })
}

export async function promptInstall(): Promise<'accepted' | 'dismissed' | 'unavailable'> {
  if (!installEvent) return 'unavailable'
  const e = installEvent
  installEvent = null
  set({ canInstall: false })
  await e.prompt()
  return (await e.userChoice).outcome
}

/** Running as an installed app (home screen), not in a browser tab. */
export function isStandalone(win: Window = window): boolean {
  const nav = win.navigator as Navigator & { standalone?: boolean }
  return nav.standalone === true || win.matchMedia('(display-mode: standalone)').matches
}

/** iPhone/iPad Safari: no install prompt, the user adds it from the Share sheet. */
export function isIos(nav: Navigator = navigator): boolean {
  return /iPhone|iPad|iPod/.test(nav.userAgent) || (nav.platform === 'MacIntel' && nav.maxTouchPoints > 1)
}

/** Test helper. */
export function resetPwaForTests(): void {
  state = { updateReady: false, canInstall: false }
  waiting = null
  installEvent = null
  reloadOnControllerChange = false
}
