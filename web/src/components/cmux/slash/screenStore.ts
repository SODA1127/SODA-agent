import { useSyncExternalStore } from 'react'

/** The terminal screen an interactive command left (one per session). Console memory only. */
export interface ScreenCard {
  /** Command name without `/`, e.g. `status`. */
  command: string
  screen: string
  /** ISO time the runner read the screen. */
  at: string
}

type Listener = () => void

/** Per-session card, not part of the transcript; gone on reload. */
export function createScreenStore() {
  const cards = new Map<string, ScreenCard>()
  const listeners = new Set<Listener>()
  const emit = () => listeners.forEach((l) => l())
  return {
    get: (sessionId: string) => cards.get(sessionId),
    set(sessionId: string, card: ScreenCard) {
      cards.set(sessionId, card)
      emit()
    },
    /** A new screen for the card that is there (refresh, after Esc). */
    update(sessionId: string, screen: string, at: string) {
      const c = cards.get(sessionId)
      if (!c) return
      cards.set(sessionId, { ...c, screen, at })
      emit()
    },
    remove(sessionId: string) {
      if (cards.delete(sessionId)) emit()
    },
    clear() {
      cards.clear()
      emit()
    },
    subscribe(l: Listener) {
      listeners.add(l)
      return () => void listeners.delete(l)
    },
  }
}

export type ScreenStore = ReturnType<typeof createScreenStore>
export const screenStore = createScreenStore()

export function useScreenCard(sessionId: string, store: ScreenStore = screenStore): ScreenCard | undefined {
  return useSyncExternalStore(store.subscribe, () => store.get(sessionId))
}
