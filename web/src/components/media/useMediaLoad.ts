import { useCallback, useEffect, useRef, useState } from 'react'
import { MediaFetchError } from '../../api/mediaTransfer'
import type { CachedMedia, SessionMedia } from './mediaStore'

export type MediaLoad =
  | { status: 'idle' }
  | { status: 'loading'; received: number; total: number }
  | { status: 'ready'; media: CachedMedia }
  | { status: 'error'; reason: string }

/** Loads one ref (or its poster) once `enabled` turns true. `retry` starts over after an error. */
export function useMediaLoad(
  store: SessionMedia,
  ref: string,
  variant: 'poster' | undefined,
  enabled: boolean,
): { load: MediaLoad; retry: () => void; cancel: () => void } {
  const [load, setLoad] = useState<MediaLoad>(() => {
    const hit = store.peek(ref, variant)
    return hit ? { status: 'ready', media: hit } : { status: 'idle' }
  })
  const [attempt, setAttempt] = useState(0)
  const live = useRef(true)

  useEffect(() => {
    live.current = true
    return () => {
      live.current = false
    }
  }, [])

  useEffect(() => {
    if (!enabled || load.status === 'ready' || load.status === 'error') return
    let current = true
    let last = 0
    setLoad((s) => (s.status === 'loading' ? s : { status: 'loading', received: 0, total: 0 }))
    store
      .load(ref, variant, (received, total) => {
        const now = Date.now()
        if (!current || (received < total && now - last < 80)) return
        last = now
        setLoad({ status: 'loading', received, total })
      })
      .then(
        (media) => current && setLoad({ status: 'ready', media }),
        (e: unknown) => current && setLoad({ status: 'error', reason: e instanceof MediaFetchError ? e.reason : 'failed' }),
      )
    return () => {
      current = false
    }
    // `load.status` is read only to skip finished loads; a new attempt resets it to idle.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [store, ref, variant, enabled, attempt])

  const retry = useCallback(() => {
    setLoad({ status: 'idle' })
    setAttempt((n) => n + 1)
  }, [])

  const cancel = useCallback(() => {
    store.cancel(ref, variant)
    if (live.current) setLoad({ status: 'idle' })
  }, [store, ref, variant])

  return { load, retry, cancel }
}

/** True once the element has come near the viewport (lazy loading). */
export function useNearViewport<T extends Element>(): [React.RefObject<T>, boolean] {
  const el = useRef<T>(null)
  const [near, setNear] = useState(() => typeof IntersectionObserver === 'undefined')
  useEffect(() => {
    if (near || !el.current || typeof IntersectionObserver === 'undefined') return
    const io = new IntersectionObserver(
      (entries) => {
        if (entries.some((e) => e.isIntersecting)) {
          setNear(true)
          io.disconnect()
        }
      },
      { rootMargin: '300px 0px' },
    )
    io.observe(el.current)
    return () => io.disconnect()
  }, [near])
  return [el, near]
}
