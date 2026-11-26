// Pure decisions of the RunnerHub: when to (un)subscribe toward the runner.
// The viewer count of a session is the number of open console sockets tagged with it,
// so the count survives hibernation; only the event buffers are lost then.

import type { BufferInfo } from './buffer'

export type SubscribePlan = { subscribe: false } | { subscribe: true; since?: number }

/** Can the buffer alone serve a viewer that already has every event up to `since`? */
export function bufferCovers(buffer: BufferInfo | undefined, since: number): boolean {
  if (!buffer || buffer.size === 0) return false
  // since=0 means "recent history": only a backlog from the runner gives that.
  if (since === 0) return buffer.primed
  return buffer.firstSeq <= since + 1
}

/**
 * A console socket joins a session stream.
 * - First viewer: subscribe (from the buffer's end when it covers the viewer, else from `since`).
 * - More viewers: subscribe again only when the buffer cannot serve the newcomer,
 *   e.g. after hibernation emptied it. The runner treats a repeated subscribe as
 *   "send the backlog again and keep following".
 */
export function planJoin({
  viewersBefore,
  buffer,
  since,
}: {
  viewersBefore: number
  buffer: BufferInfo | undefined
  since: number
}): SubscribePlan {
  const covers = bufferCovers(buffer, since)
  if (viewersBefore > 0 && covers) return { subscribe: false }
  if (covers) return { subscribe: true, since: buffer!.lastSeq }
  return since > 0 ? { subscribe: true, since } : { subscribe: true }
}

/** A console socket left. Unsubscribe when it was the last one. */
export function planLeave(remainingViewers: number): boolean {
  return remainingViewers <= 0
}

/** After the runner says hello, subscribe again to every session someone is watching. */
export function planResubscribe(
  watched: Iterable<string>,
  bufferOf: (sessionId: string) => BufferInfo | undefined,
): { sessionId: string; since?: number }[] {
  const out: { sessionId: string; since?: number }[] = []
  for (const sessionId of watched) {
    const b = bufferOf(sessionId)
    out.push(b && b.primed && b.size > 0 ? { sessionId, since: b.lastSeq } : { sessionId })
  }
  return out
}

/** The runner counts as online while its socket is open and it was heard from recently. */
export const RUNNER_STALE_MS = 90_000

export function runnerOnline(hasSocket: boolean, lastSeenMs: number, nowMs: number): boolean {
  return hasSocket && nowMs - lastSeenMs < RUNNER_STALE_MS
}

/** Parses `?since=`: a non-negative integer, else 0. */
export function parseSince(raw: string | null): number {
  if (raw === null || !/^\d{1,15}$/.test(raw)) return 0
  return Number(raw)
}
