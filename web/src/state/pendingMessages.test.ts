import { describe, expect, it } from 'vitest'
import type { CmuxEvent } from '../api/types'
import { applyCmux, initialCmuxState, type CmuxChatState } from './cmuxReducer'
import { PENDING_TTL_MS, PendingStore, reconcile, statusOf } from './pendingMessages'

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
    const old = new Date(now.t - 10 * 60_000).toISOString()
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
