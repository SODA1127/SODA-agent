import { MAX_SLASH_BYTES, type SlashEntry } from '../../../api/types'

export const SOURCE_LABEL: Record<SlashEntry['source'], string> = {
  builtin: '내장',
  user: '사용자',
  project: '프로젝트',
  plugin: '플러그인',
}

/** The Korean iOS keyboard can type a fullwidth slash. */
export const FULLWIDTH_SLASH = '\uff0f'

/** `／…` → `/…` (only the first character; the rest is the user's). */
export function normalizeSlash(text: string): string {
  return text.startsWith(FULLWIDTH_SLASH) ? '/' + text.slice(1) : text
}

/**
 * The name being typed while the menu should be open: `/` (or `／`), optional spaces, then a
 * name with no space or line break yet. `null` otherwise (no menu).
 */
export function menuQuery(text: string): string | null {
  const m = /^[/\uff0f][ \t]*([^\s/\uff0f]*)$/.exec(text)
  return m ? m[1] : null
}

/** Subsequence match: the span the query's characters cover in `name`, or -1. */
function fuzzySpan(name: string, q: string): number {
  let start = -1
  let j = 0
  for (let i = 0; i < name.length && j < q.length; i++) {
    if (name[i] === q[j]) {
      if (j === 0) start = i
      j++
      if (j === q.length) return i - start + 1
    }
  }
  return -1
}

/**
 * Entries for a query, best first: name prefix, then a `:`-part prefix (`brain` finds
 * `superpowers:brainstorming`), then a substring, then a fuzzy subsequence (tighter first).
 * Within a rank the catalog order stays (built-ins, user, project, plugins). Empty query: all.
 */
export function filterSlash(entries: readonly SlashEntry[], query: string): SlashEntry[] {
  const q = query.toLowerCase()
  if (!q) return [...entries]
  const scored: { e: SlashEntry; rank: number; span: number; i: number }[] = []
  entries.forEach((e, i) => {
    const name = e.name.toLowerCase()
    let rank = -1
    let span = 0
    if (name.startsWith(q)) rank = 0
    else if (name.split(':').some((part) => part.startsWith(q))) rank = 1
    else if (name.includes(q)) rank = 2
    else {
      span = fuzzySpan(name, q)
      if (span >= 0) rank = 3
    }
    if (rank >= 0) scored.push({ e, rank, span, i })
  })
  scored.sort((a, b) => a.rank - b.rank || a.span - b.span || a.i - b.i)
  return scored.map((s) => s.e)
}

export interface SlashCommand {
  entry: SlashEntry
  /** Arguments follow the name. */
  args: boolean
  /** Why it cannot be sent as a command, when it cannot. */
  problem?: string
}

const enc = new TextEncoder()

/**
 * The composer text as a slash command: `/name` or `/name args` on one line, with `name` in the
 * catalog. `undefined` when it is not one (a normal message).
 */
export function parseCommand(text: string, catalog: readonly SlashEntry[] | undefined): SlashCommand | undefined {
  if (!catalog || /[\n\r]/.test(text.trimEnd())) return undefined
  const m = /^\/([^\s]+)(?: |$)/.exec(text)
  const entry = m ? catalog.find((e) => e.name === m[1]) : undefined
  if (!entry) return undefined
  const t = text.trimEnd()
  const args = t.length > entry.name.length + 1
  if (enc.encode(t).byteLength > MAX_SLASH_BYTES) return { entry, args, problem: '명령은 2 KiB까지 보낼 수 있어요' }
  // cmux types the text as keys: a backslash would turn `\n` into Enter.
  if (t.includes('\\')) return { entry, args, problem: '명령에는 \\ 를 쓸 수 없어요' }
  // eslint-disable-next-line no-control-regex
  if (/[\u0000-\u001f\u007f-\u009f\u2028\u2029]/.test(t)) return { entry, args, problem: '명령에 쓸 수 없는 문자가 있어요' }
  return { entry, args }
}
