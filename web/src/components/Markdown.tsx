import { memo, useState, type ReactNode } from 'react'
import ReactMarkdown, { type Components } from 'react-markdown'
import remarkGfm from 'remark-gfm'
import { cx } from '../lib/format'
import { CheckIcon, CopyIcon, ImageIcon } from './icons'

/**
 * Chat message text as Markdown (GFM: tables, strikethrough, task lists). Raw HTML is skipped,
 * links open in a new tab and only http(s)/mailto become links, images are never loaded (a chip
 * links to them instead). No syntax highlighting. Tool cards do not use this; they stay raw.
 */

const SAFE_URL = /^(https?:|mailto:)/i

export function safeHref(url: unknown): string | undefined {
  return typeof url === 'string' && SAFE_URL.test(url.trim()) ? url : undefined
}

/** Marker from runner/sodarun/redact.py cut_edges: the middle of a long text was left out. */
const ELISION = /\n… \((\d+) bytes omitted\) …\n/
const FENCE = /^ {0,3}(```|~~~)/

function openFence(text: string): string | null {
  let open: string | null = null
  for (const line of text.split('\n')) {
    const m = FENCE.exec(line)
    if (!m) continue
    if (open === null) open = m[1]
    else if (m[1] === open) open = null
  }
  return open
}

/**
 * Makes the head+tail cut readable: the elision note is its own paragraph, never swallowed by
 * a code fence that was open when the text was cut (the fence is closed before it and reopened).
 */
export function prepareMarkdown(text: string): string {
  const m = ELISION.exec(text)
  if (!m) return text
  const head = text.slice(0, m.index)
  const tail = text.slice(m.index + m[0].length)
  const fence = openFence(head)
  const note = `\n\n*… 중간 ${Number(m[1]).toLocaleString('ko-KR')} bytes 생략 …*\n\n`
  return fence ? `${head}\n${fence}${note}${fence}\n${tail}` : `${head}${note}${tail}`
}

/** About where a long message is cut while it is folded ("더 보기"). */
export const FOLD_BYTES = 8 * 1024
const FOLD_CHARS = 3000
const enc = new TextEncoder()

/** The first part of a long text, cut at a line end, with an open fence closed. */
export function foldText(text: string): string {
  let cut = text.lastIndexOf('\n', FOLD_CHARS)
  if (cut < FOLD_CHARS / 2) cut = FOLD_CHARS
  const head = text.slice(0, cut)
  const fence = openFence(head)
  return fence ? `${head}\n${fence}` : head
}

function textOf(node: ReactNode): string {
  if (typeof node === 'string' || typeof node === 'number') return String(node)
  if (Array.isArray(node)) return node.map(textOf).join('')
  if (node && typeof node === 'object' && 'props' in node) return textOf((node as { props: { children?: ReactNode } }).props.children)
  return ''
}

function CodeBlock({ children }: { children: ReactNode }) {
  const [copied, setCopied] = useState(false)
  const child = Array.isArray(children) ? children[0] : children
  const className = (child && typeof child === 'object' && 'props' in child ? (child.props as { className?: string }).className : '') ?? ''
  const lang = /language-([\w+#.-]{1,24})/.exec(className)?.[1]
  const code = textOf(children).replace(/\n$/, '')
  const copy = async () => {
    try {
      await navigator.clipboard.writeText(code)
      setCopied(true)
      setTimeout(() => setCopied(false), 1500)
    } catch {
      // no clipboard (http, permissions): nothing to do
    }
  }
  return (
    <div className="md-code not-first:mt-2" data-testid="md-code">
      <div className="flex items-center justify-between gap-2 pl-3">
        <span className="font-mono text-[11px] opacity-70">{lang ?? ''}</span>
        <button
          type="button"
          onClick={() => void copy()}
          aria-label={copied ? '복사됨' : '코드 복사'}
          data-testid="md-copy"
          className="inline-flex min-h-11 min-w-11 items-center justify-center gap-1 px-2.5 text-[11.5px] opacity-75 hover:opacity-100"
        >
          {copied ? <CheckIcon size={14} /> : <CopyIcon size={14} />}
          {copied ? '복사됨' : '복사'}
        </button>
      </div>
      <pre className="overflow-x-auto px-3 pb-2.5 font-mono text-[12.5px] leading-relaxed">
        <code>{code}</code>
      </pre>
    </div>
  )
}

const components: Components = {
  a: ({ href, children }) => {
    const safe = safeHref(href)
    return safe ? (
      <a href={safe} target="_blank" rel="noopener noreferrer">
        {children}
      </a>
    ) : (
      <span>{children}</span>
    )
  },
  // Never load a remote image: link to it instead.
  img: ({ src, alt }) => {
    const safe = safeHref(src)
    const label = alt?.trim() || '이미지'
    const inner = (
      <>
        <ImageIcon size={14} className="shrink-0" />
        <span className="min-w-0 truncate">{label}</span>
      </>
    )
    return safe ? (
      <a href={safe} target="_blank" rel="noopener noreferrer" className="md-chip" data-testid="md-image">
        {inner}
      </a>
    ) : (
      <span className="md-chip" data-testid="md-image">
        {inner}
      </span>
    )
  },
  pre: ({ children }) => <CodeBlock>{children}</CodeBlock>,
  table: ({ children }) => (
    <div className="md-table" data-testid="md-table">
      <table>{children}</table>
    </div>
  ),
}

const remarkPlugins = [remarkGfm]

/** Rendered once per text (memo). */
export const Markdown = memo(function Markdown({ text, className }: { text: string; className?: string }) {
  return (
    <div className={cx('md', className)} data-testid="md">
      <ReactMarkdown remarkPlugins={remarkPlugins} skipHtml components={components}>
        {prepareMarkdown(text)}
      </ReactMarkdown>
    </div>
  )
})

/** A chat message body: Markdown, folded with "더 보기" when longer than about 8 KB. */
export function MessageText({ text, className }: { text: string; className?: string }) {
  const long = text.length > FOLD_BYTES / 4 && enc.encode(text).byteLength > FOLD_BYTES
  const [open, setOpen] = useState(false)
  if (!long) return <Markdown text={text} className={className} />
  return (
    <div>
      <Markdown text={open ? text : foldText(text)} className={className} />
      <button
        type="button"
        onClick={() => setOpen((v) => !v)}
        aria-expanded={open}
        data-testid="md-more"
        className="mt-1 inline-flex min-h-11 items-center text-[13px] font-medium underline underline-offset-2 opacity-80"
      >
        {open ? '접기' : '더 보기'}
      </button>
    </div>
  )
}
