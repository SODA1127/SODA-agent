import { afterEach, describe, expect, it } from 'vitest'
import type { CmuxEvent } from '../api/types'
import { applyCmux, initialCmuxState, type CmuxChatState } from './cmuxReducer'
import { forgetSeen, knownIds, noteChat, PENDING_TTL_MS, PendingStore, reconcile, statusOf } from './pendingMessages'

afterEach(() => forgetSeen())

class MemStorage {
  data = new Map<string, string>()
  getItem = (k: string) => this.data.get(k) ?? null
  setItem = (k: string, v: string) => void this.data.set(k, v)
  removeItem = (k: string) => void this.data.delete(k)
}

const SID = 's1'
const cmux = (seq: number, messageId: string, text: string, ts?: string): CmuxEvent => ({
  seq,
  sub: 0,
  kind: 'message',
  role: 'user',
  text,
  via: 'cmux',
  from: 'SODA 콘솔',
  messageId,
  ...(ts ? { ts } : {}),
})
const chatWith = (...events: CmuxEvent[]): CmuxChatState => applyCmux(initialCmuxState(), { type: 'events', events })

function makeStore(now = { t: 1_000_000 }) {
  const storage = new MemStorage()
  const store = new PendingStore(() => storage as unknown as Storage, () => now.t)
  return { store, storage, now }
}

describe('pending messages', () => {
  it('optimistic → queued → reconciled by cmux id', () => {
    const { store } = makeStore()
    const p = store.add(SID, '빌드 다시 돌려줘')
    expect(store.get(SID)).toMatchObject([{ status: 'sending', text: '빌드 다시 돌려줘' }])
    store.update(SID, p.localId, { status: statusOf('queued'), messageId: 'm-1' })
    expect(store.get(SID)[0]).toMatchObject({ status: 'queued', messageId: 'm-1' })
    // Another message with the same text does not reconcile it: only the id counts.
    store.reconcile(SID, chatWith(cmux(1, 'm-other', '빌드 다시 돌려줘')))
    expect(store.get(SID)).toHaveLength(1)
    store.reconcile(SID, chatWith(cmux(2, 'm-1', '빌드 다시 돌려줘')))
    expect(store.get(SID)).toEqual([])
  })

  it('delivered state and the text fallback when the runner gave no id', () => {
    expect(statusOf('delivered')).toBe('delivered')
    expect(statusOf(undefined)).toBe('delivered')
    const { store, now } = makeStore()
    const p = store.add(SID, '  같은 글  ')
    // Still sending: never matched by text.
    expect(reconcile(store.get(SID), chatWith(cmux(1, 'a', '같은 글'))).done).toEqual([])
    store.update(SID, p.localId, { status: 'delivered' })
    const old = new Date(now.t - 30 * 60_000).toISOString()
    expect(reconcile(store.get(SID), chatWith(cmux(1, 'a', '같은 글', old))).done).toEqual([]) // sent before it
    const fresh = new Date(now.t + 1000).toISOString()
    expect(reconcile(store.get(SID), chatWith(cmux(1, 'a', '같은 글', fresh))).done).toHaveLength(1)
  })

  it('failure keeps the bubble with its error; retry state is up to the caller', () => {
    const { store } = makeStore()
    const p = store.add(SID, 'x')
    store.update(SID, p.localId, { status: 'failed', error: 'cmux가 메시지를 전하지 못했습니다.' })
    expect(reconcile(store.get(SID), chatWith(cmux(1, 'a', 'x'))).open).toHaveLength(1)
    store.update(SID, p.localId, { status: 'sending', error: undefined })
    store.update(SID, p.localId, { status: 'delivered', messageId: 'a' })
    store.reconcile(SID, chatWith(cmux(1, 'a', 'x')))
    expect(store.get(SID)).toEqual([])
  })

  it('survives a reload through sessionStorage; in-flight sends become failed; 24 h expiry', () => {
    const { store, storage, now } = makeStore()
    store.add(SID, 'in flight')
    const q = store.add('s2', 'queued one')
    store.update('s2', q.localId, { status: 'queued', messageId: 'q' })
    const again = new PendingStore(() => storage as unknown as Storage, () => now.t)
    expect(again.get(SID)).toMatchObject([{ text: 'in flight', status: 'failed' }])
    expect(again.get('s2')).toMatchObject([{ status: 'queued', messageId: 'q' }])
    now.t += PENDING_TTL_MS + 1
    expect(new PendingStore(() => storage as unknown as Storage, () => now.t).get('s2')).toEqual([])
  })

  it('works when storage throws or holds junk', () => {
    const throwing = {
      getItem: () => {
        throw new Error('denied')
      },
      setItem: () => {
        throw new Error('denied')
      },
      removeItem: () => {
        throw new Error('denied')
      },
    } as unknown as Storage
    const store = new PendingStore(() => throwing)
    store.add(SID, 'memory only')
    expect(store.get(SID)).toHaveLength(1)
    const junk = new MemStorage()
    junk.setItem('soda.cmux.pending.v1', '{"s1":[{"localId":1}],"s2":"x"}')
    expect(new PendingStore(() => junk as unknown as Storage).get(SID)).toEqual([])
    junk.setItem('soda.cmux.pending.v1', 'not json')
    expect(new PendingStore(() => junk as unknown as Storage).get(SID)).toEqual([])
  })
})

describe('pending bubble reconcile: order and history', () => {
  it('transcript event BEFORE the send result: dropped as soon as the id arrives, no chat render needed', () => {
    const { store } = makeStore()
    const p = store.add(SID, '먼저 도착')
    // The chat sees the transcript line while the bubble is still "sending" (no id yet).
    noteChat(SID, chatWith(cmux(40, 'early-id', '먼저 도착')), store)
    expect(store.get(SID)).toHaveLength(1)
    // Then the command result: the store drops it in the same update.
    store.update(SID, p.localId, { status: 'queued', messageId: 'early-id' })
    expect(store.get(SID)).toEqual([])
  })

  it('a result without an id and a transcript line much later (busy session): matched by text', () => {
    const { store, now } = makeStore()
    const p = store.add(SID, '오래 기다린 메시지')
    store.update(SID, p.localId, { status: 'queued' }) // older runner: no messageId
    const muchLater = new Date(now.t + 3 * 60 * 60_000).toISOString()
    store.reconcile(SID, chatWith(cmux(900, 'late', '오래 기다린 메시지', muchLater)))
    expect(store.get(SID)).toEqual([])
  })

  it('backlog replay / stream reset: ids seen before still count', () => {
    const { store } = makeStore()
    noteChat(SID, { cmuxIds: {}, lastSeq: 120 }, store)
    const p = store.add(SID, '리셋 뒤에도')
    expect(p.afterSeq).toBe(120)
    store.update(SID, p.localId, { status: 'queued', messageId: 'R-1' })
    // The line arrives (upper-case id from some path), then the hub resets the stream: cmuxIds empty.
    noteChat(SID, chatWith(cmux(130, 'R-1', '리셋 뒤에도')), store)
    expect(store.get(SID)).toEqual([])
    const afterReset = applyCmux(chatWith(cmux(130, 'r-1', 'x')), { type: 'reset' })
    expect(afterReset.cmuxIds).toEqual({})
    expect(knownIds(SID).has('r-1')).toBe(true)
    // A bubble restored from sessionStorage later is dropped against the remembered ids.
    const again = store.add(SID, 'again')
    store.update(SID, again.localId, { status: 'queued', messageId: 'r-1' })
    expect(store.get(SID)).toEqual([])
  })

  it('session switch: ids of another session never reconcile this one', () => {
    const { store } = makeStore()
    const p = store.add('session-a', 'A에 보냄')
    store.update('session-a', p.localId, { status: 'queued', messageId: 'shared' })
    noteChat('session-b', chatWith(cmux(5, 'shared', 'A에 보냄')), store)
    store.reconcile('session-b', chatWith(cmux(5, 'shared', 'A에 보냄')))
    expect(store.get('session-a')).toHaveLength(1)
    noteChat('session-a', chatWith(cmux(9, 'shared', 'A에 보냄')), store)
    expect(store.get('session-a')).toEqual([])
  })
})

describe('pending bubble expiry', () => {
  it('drops bubbles after 6 h, on load and on any change', () => {
    expect(PENDING_TTL_MS).toBe(6 * 60 * 60 * 1000)
    const { store, storage, now } = makeStore()
    store.add(SID, 'old one')
    now.t += 5 * 60 * 60 * 1000
    store.add(SID, 'newer')
    expect(store.get(SID)).toHaveLength(2)
    now.t += 60 * 60 * 1000 + 1 // the first is now 6 h old
    store.add(SID, 'newest')
    expect(store.get(SID).map((p) => p.text)).toEqual(['newer', 'newest'])
    now.t += 6 * 60 * 60 * 1000
    expect(new PendingStore(() => storage as unknown as Storage, () => now.t).get(SID)).toEqual([])
  })
})

describe('dismiss and undo', () => {
  it('dismiss drops the bubble from memory and sessionStorage; restore puts it back in order', () => {
    const { store, storage, now } = makeStore()
    const a = store.add(SID, 'first')
    now.t += 1000
    const b = store.add(SID, 'failed one')
    now.t += 1000
    store.add(SID, 'third')
    store.update(SID, b.localId, { status: 'failed', error: 'x' })
    const gone = store.dismiss(SID, b.localId)!
    expect(gone.text).toBe('failed one')
    expect(store.get(SID).map((p) => p.text)).toEqual(['first', 'third'])
    expect(storage.getItem('soda.cmux.pending.v1')).not.toContain('failed one')
    expect(store.dismiss(SID, 'nope')).toBeUndefined()
    store.restore(SID, gone)
    expect(store.get(SID).map((p) => p.text)).toEqual(['first', 'failed one', 'third'])
    expect(store.get(SID)[1]).toMatchObject({ status: 'failed', error: 'x' })
    store.restore(SID, gone) // twice: no duplicate
    expect(store.get(SID)).toHaveLength(3)
    expect(new PendingStore(() => storage as unknown as Storage, () => now.t).get(SID)).toHaveLength(3)
    expect(a.localId).toBeTruthy()
  })
})
