import { useSyncExternalStore } from 'react'
import { CONSOLE_SENDER } from '../api/types'
import type { CmuxChatState } from './cmuxReducer'

/**
 * Messages sent from the console composer, shown at once as "optimistic" bubbles until the
 * session transcript shows the same message (matched by cmux message id).
 *
 * Kept per session in memory and in sessionStorage, so a bubble survives moving around the app
 * (and a reload). A bubble is dropped when the transcript shows its message (live or in an older
 * page), or after 6 h.
 */

export type PendingStatus = 'sending' | 'queued' | 'delivered' | 'failed'

export interface PendingMessage {
  localId: string
  text: string
  /** ms since epoch */
  createdAt: number
  status: PendingStatus
  /** cmux message id from the send result. */
  messageId?: string
  /** Why the send failed (shown under the bubble). */
  error?: string
  /** The chat's last transcript seq when it was sent. */
  afterSeq?: number
}

/** A "전달 대기" bubble this old may be hidden by hand (it only hides it on this device). */
export const STALE_QUEUED_MS = 10 * 60 * 1000

/** A bubble the transcript never confirmed is dropped after this. */
export const PENDING_TTL_MS = 6 * 60 * 60 * 1000
/** A transcript event older than the send (minus phone/Mac clock skew) never matches by text. Later is fine. */
const TEXT_MATCH_SKEW_MS = 10 * 60 * 1000
const STORAGE_KEY = 'soda.cmux.pending.v1'

export const STATUS_TEXT: Record<PendingStatus, string> = {
  sending: '보내는 중',
  queued: '전달 대기',
  delivered: '전달됨',
  failed: '전송 실패',
}

/** The status a send result means: cmux answers `queued` while Claude is busy. */
export const statusOf = (state?: string): PendingStatus => (state === 'queued' ? 'queued' : 'delivered')

/**
 * Splits pending bubbles into those the transcript already shows and those still to show.
 * Match by cmux message id. A bubble without an id (older runner, unparsed cmux output) that was
 * accepted matches the first console message with the same text sent after it.
 */
export function reconcile(
  pending: PendingMessage[],
  chat: Pick<CmuxChatState, 'items' | 'cmuxIds'>,
  /** Ids this tab has seen in the session before (they survive a stream reset). */
  known?: ReadonlySet<string>,
): { open: PendingMessage[]; done: PendingMessage[] } {
  const open: PendingMessage[] = []
  const done: PendingMessage[] = []
  const claimed = new Set(pending.map((p) => p.messageId?.toLowerCase()).filter((x): x is string => !!x))
  const shown = (id: string) => !!chat.cmuxIds[id] || !!known?.has(id)
  for (const p of [...pending].sort((a, b) => a.createdAt - b.createdAt)) {
    if (p.messageId) {
      ;(shown(p.messageId.toLowerCase()) ? done : open).push(p)
      continue
    }
    if (p.status !== 'queued' && p.status !== 'delivered') {
      open.push(p)
      continue
    }
    const text = p.text.trim()
    const match = chat.items.find(
      (i) =>
        i.kind === 'message' &&
        i.via === 'cmux' &&
        i.from === CONSOLE_SENDER &&
        !!i.messageId &&
        !claimed.has(i.messageId.toLowerCase()) &&
        i.text.trim() === text &&
        (!i.ts || Date.parse(i.ts) >= p.createdAt - TEXT_MATCH_SKEW_MS),
    )
    if (match && match.kind === 'message' && match.messageId) {
      claimed.add(match.messageId.toLowerCase())
      done.push(p)
    } else open.push(p)
  }
  return { open, done }
}

type Listener = () => void
const EMPTY: PendingMessage[] = []

/**
 * What this tab has seen of each session's transcript: cmux message ids (kept across stream
 * resets and remounts) and the last seq. The chat reports here on every update.
 */
const seenIds = new Map<string, Set<string>>()
const seenSeq = new Map<string, number>()

export function knownIds(sessionId: string): ReadonlySet<string> {
  return seenIds.get(sessionId) ?? new Set()
}

/** Records the chat's ids and seq, then drops bubbles that are now shown. */
export function noteChat(sessionId: string, chat: Pick<CmuxChatState, 'cmuxIds' | 'lastSeq'>, store: PendingStore = pendingStore): void {
  let ids = seenIds.get(sessionId)
  if (!ids) seenIds.set(sessionId, (ids = new Set()))
  for (const id of Object.keys(chat.cmuxIds)) ids.add(id.toLowerCase())
  seenSeq.set(sessionId, Math.max(seenSeq.get(sessionId) ?? 0, chat.lastSeq))
  store.reconcileKnown(sessionId)
}

/** Tests only. */
export function forgetSeen(): void {
  seenIds.clear()
  seenSeq.clear()
}


export class PendingStore {
  private bySession: Record<string, PendingMessage[]> = {}
  private listeners = new Set<Listener>()
  private seq = 0

  constructor(
    private readonly storage: () => Storage | undefined = () => (typeof window === 'undefined' ? undefined : window.sessionStorage),
    private readonly now: () => number = Date.now,
  ) {
    this.bySession = this.load()
  }

  subscribe = (l: Listener) => {
    this.listeners.add(l)
    return () => {
      this.listeners.delete(l)
    }
  }

  get(sessionId: string): PendingMessage[] {
    return this.bySession[sessionId] ?? EMPTY
  }

  add(sessionId: string, text: string): PendingMessage {
    const afterSeq = seenSeq.get(sessionId) ?? 0
    const p: PendingMessage = {
      localId: `p${this.now().toString(36)}-${(this.seq++).toString(36)}`,
      text,
      createdAt: this.now(),
      status: 'sending',
      // Where the chat was when it was sent (diagnostics; the stream never starts from it).
      ...(afterSeq > 0 ? { afterSeq } : {}),
    }
    this.set(sessionId, [...this.get(sessionId), p])
    return p
  }

  update(sessionId: string, localId: string, patch: Partial<Omit<PendingMessage, 'localId'>>): void {
    const list = this.get(sessionId)
    if (!list.some((p) => p.localId === localId)) return
    this.set(
      sessionId,
      list.map((p) => (p.localId === localId ? { ...p, ...patch } : p)),
    )
  }

  /** The user dismissed a bubble (✕): gone from memory and sessionStorage. Returns it for undo. */
  dismiss(sessionId: string, localId: string): PendingMessage | undefined {
    const p = this.get(sessionId).find((x) => x.localId === localId)
    if (p) this.remove(sessionId, [localId])
    return p
  }

  /** Undo of a dismiss: back in its place (by send time), unless already back or now shown. */
  restore(sessionId: string, p: PendingMessage): void {
    const list = this.get(sessionId)
    if (list.some((x) => x.localId === p.localId)) return
    this.set(sessionId, [...list, p].sort((a, b) => a.createdAt - b.createdAt))
  }

  remove(sessionId: string, localIds: string[]): void {
    const list = this.get(sessionId)
    const next = list.filter((p) => !localIds.includes(p.localId))
    if (next.length !== list.length) this.set(sessionId, next)
  }

  /** Drops the bubbles the transcript now shows. */
  reconcile(sessionId: string, chat: Pick<CmuxChatState, 'items' | 'cmuxIds'>): void {
    const { done } = reconcile(this.get(sessionId), chat, knownIds(sessionId))
    if (done.length) this.remove(sessionId, done.map((p) => p.localId))
  }

  /** Drops bubbles whose id this tab has already seen in the transcript (no chat needed). */
  reconcileKnown(sessionId: string): void {
    const known = knownIds(sessionId)
    if (!known.size) return
    const done = this.get(sessionId).filter((p) => p.messageId && known.has(p.messageId.toLowerCase()))
    if (done.length) this.remove(sessionId, done.map((p) => p.localId))
  }

  /** Tests only. */
  clear(): void {
    this.bySession = {}
    this.save()
    this.emit()
  }

  private set(sessionId: string, list: PendingMessage[]): void {
    // A send result can arrive after its transcript line (or while the chat is closed): drop
    // what is already shown right here, whatever order things came in.
    const known = knownIds(sessionId)
    const fresh = list.filter(
      (p) => this.now() - p.createdAt < PENDING_TTL_MS && !(p.messageId && known.has(p.messageId.toLowerCase())),
    )
    const next = { ...this.bySession }
    if (fresh.length) next[sessionId] = fresh
    else delete next[sessionId]
    this.bySession = next
    this.save()
    this.emit()
  }

  private emit(): void {
    for (const l of this.listeners) l()
  }

  private load(): Record<string, PendingMessage[]> {
    let raw: string | null = null
    try {
      raw = this.storage()?.getItem(STORAGE_KEY) ?? null
    } catch {
      return {}
    }
    if (!raw) return {}
    const out: Record<string, PendingMessage[]> = {}
    try {
      const v: unknown = JSON.parse(raw)
      if (typeof v !== 'object' || v === null) return {}
      for (const [sid, list] of Object.entries(v as Record<string, unknown>)) {
        if (!Array.isArray(list)) continue
        const items = list.filter(isPending).filter((p) => this.now() - p.createdAt < PENDING_TTL_MS)
        // A send that was in flight when the page went away: its result is unknown.
        const fixed = items.map((p) =>
          p.status === 'sending' ? { ...p, status: 'failed' as const, error: '전송 결과를 확인하지 못했습니다.' } : p,
        )
        if (fixed.length) out[sid] = fixed
      }
    } catch {
      return {}
    }
    return out
  }

  private save(): void {
    try {
      const s = this.storage()
      if (!s) return
      if (Object.keys(this.bySession).length === 0) s.removeItem(STORAGE_KEY)
      else s.setItem(STORAGE_KEY, JSON.stringify(this.bySession))
    } catch {
      // private mode, quota, blocked storage: memory still works
    }
  }
}

function isPending(v: unknown): v is PendingMessage {
  if (typeof v !== 'object' || v === null) return false
  const p = v as Record<string, unknown>
  return (
    typeof p.localId === 'string' &&
    typeof p.text === 'string' &&
    typeof p.createdAt === 'number' &&
    typeof p.status === 'string' &&
    p.status in STATUS_TEXT &&
    (p.messageId === undefined || typeof p.messageId === 'string') &&
    (p.afterSeq === undefined || (typeof p.afterSeq === 'number' && Number.isSafeInteger(p.afterSeq) && p.afterSeq >= 0))
  )
}

export const pendingStore = new PendingStore()

export function usePendingMessages(sessionId: string, store: PendingStore = pendingStore): PendingMessage[] {
  return useSyncExternalStore(store.subscribe, () => store.get(sessionId))
}
