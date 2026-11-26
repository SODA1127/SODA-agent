import { useId, useMemo, useState } from 'react'
import type { DiffFile } from '../api/types'
import { useIsDesktop } from '../hooks/useMediaQuery'
import { cx } from '../lib/format'
import { ChevronDownIcon } from './icons'

type Line =
  | { kind: 'hunk'; text: string }
  | { kind: 'add' | 'del' | 'ctx'; text: string; oldNo?: number; newNo?: number }

export function parsePatch(patch: string): Line[] {
  const out: Line[] = []
  let oldNo = 0
  let newNo = 0
  for (const raw of patch.split('\n')) {
    const m = /^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@/.exec(raw)
    if (m) {
      oldNo = Number(m[1])
      newNo = Number(m[2])
      out.push({ kind: 'hunk', text: raw })
    } else if (raw.startsWith('+')) {
      out.push({ kind: 'add', text: raw.slice(1), newNo: newNo++ })
    } else if (raw.startsWith('-')) {
      out.push({ kind: 'del', text: raw.slice(1), oldNo: oldNo++ })
    } else {
      out.push({ kind: 'ctx', text: raw.startsWith(' ') ? raw.slice(1) : raw, oldNo: oldNo++, newNo: newNo++ })
    }
  }
  return out
}

const STATUS_MARK = { added: 'A', modified: 'M', deleted: 'D' } as const
const STATUS_COLOR = { added: 'text-ok', modified: 'text-accent', deleted: 'text-fail' } as const

function Stat({ file }: { file: DiffFile }) {
  return (
    <span className="shrink-0 font-mono text-xs tabular-nums">
      <span className="text-add-fg">+{file.additions}</span> <span className="text-del-fg">−{file.deletions}</span>
    </span>
  )
}

export function Patch({ patch, lineNumbers }: { patch: string; lineNumbers: boolean }) {
  const lines = useMemo(() => parsePatch(patch), [patch])
  return (
    <div className="font-mono text-[12.5px] leading-[1.6]" data-testid="patch">
      {lines.map((l, i) =>
        l.kind === 'hunk' ? (
          <div key={i} className="bg-surface-2 px-3 py-1 text-hunk wrap-anywhere">
            {l.text}
          </div>
        ) : (
          <div
            key={i}
            className={cx('flex', l.kind === 'add' && 'bg-add-bg text-add-fg', l.kind === 'del' && 'bg-del-bg text-del-fg')}
          >
            {lineNumbers && (
              <>
                <span className="w-10 shrink-0 pr-2 text-right text-faint select-none">{l.oldNo ?? ''}</span>
                <span className="w-10 shrink-0 pr-2 text-right text-faint select-none">{l.newNo ?? ''}</span>
              </>
            )}
            <span className="w-5 shrink-0 text-center select-none" aria-hidden="true">
              {l.kind === 'add' ? '+' : l.kind === 'del' ? '−' : ' '}
            </span>
            <span className="min-w-0 flex-1 pr-3 whitespace-pre-wrap wrap-anywhere">{l.text || ' '}</span>
          </div>
        ),
      )}
    </div>
  )
}

function dirOf(path: string) {
  const i = path.lastIndexOf('/')
  return i === -1 ? '' : path.slice(0, i + 1)
}
function baseOf(path: string) {
  return path.slice(path.lastIndexOf('/') + 1)
}

export function DiffViewer({ files, forceLayout }: { files: DiffFile[]; forceLayout?: 'desktop' | 'mobile' }) {
  const isDesktop = useIsDesktop()
  const desktop = forceLayout ? forceLayout === 'desktop' : isDesktop
  if (files.length === 0) {
    return <p className="rounded-lg border border-dashed border-border px-4 py-6 text-center text-sm text-muted">변경 사항이 없습니다</p>
  }
  return desktop ? <DesktopDiff files={files} /> : <MobileDiff files={files} />
}

function DesktopDiff({ files }: { files: DiffFile[] }) {
  const [selected, setSelected] = useState(files[0].path)
  const file = files.find((f) => f.path === selected) ?? files[0]
  const groups = useMemo(() => {
    const m = new Map<string, DiffFile[]>()
    for (const f of [...files].sort((a, b) => a.path.localeCompare(b.path))) {
      const d = dirOf(f.path)
      m.set(d, [...(m.get(d) ?? []), f])
    }
    return [...m.entries()]
  }, [files])
  return (
    <div className="grid grid-cols-[240px_minmax(0,1fr)] overflow-hidden rounded-xl border border-border bg-surface" data-testid="diff-desktop">
      <nav aria-label="변경된 파일" className="border-r border-border bg-surface-2/60 py-2">
        {groups.map(([dir, list]) => (
          <div key={dir} className="mb-1">
            {dir && <p className="truncate px-3 pt-1.5 pb-0.5 font-mono text-[11.5px] text-faint">{dir}</p>}
            {list.map((f) => (
              <button
                key={f.path}
                type="button"
                onClick={() => setSelected(f.path)}
                aria-current={f.path === file.path ? 'true' : undefined}
                className={cx(
                  'flex min-h-9 w-full items-center gap-2 px-3 text-left font-mono text-[12.5px]',
                  dir && 'pl-5',
                  f.path === file.path ? 'bg-accent-soft text-fg' : 'text-muted hover:bg-surface-2 hover:text-fg',
                )}
              >
                <span className={cx('w-3 shrink-0 font-semibold', STATUS_COLOR[f.status])}>{STATUS_MARK[f.status]}</span>
                <span className="min-w-0 flex-1 truncate">{baseOf(f.path)}</span>
                <Stat file={f} />
              </button>
            ))}
          </div>
        ))}
      </nav>
      <div className="min-w-0">
        <div className="flex items-center gap-3 border-b border-border px-4 py-2.5">
          <span className={cx('font-mono text-xs font-semibold', STATUS_COLOR[file.status])}>{STATUS_MARK[file.status]}</span>
          <span className="min-w-0 flex-1 truncate font-mono text-[13px]">{file.path}</span>
          <Stat file={file} />
        </div>
        <div className="py-1">
          <Patch patch={file.patch} lineNumbers />
        </div>
      </div>
    </div>
  )
}

function MobileDiff({ files }: { files: DiffFile[] }) {
  return (
    <div className="space-y-2" data-testid="diff-mobile">
      {files.map((f, i) => (
        <MobileFile key={f.path} file={f} defaultOpen={i === 0} />
      ))}
    </div>
  )
}

function MobileFile({ file, defaultOpen }: { file: DiffFile; defaultOpen: boolean }) {
  const [open, setOpen] = useState(defaultOpen)
  const id = useId()
  return (
    <div className="overflow-hidden rounded-xl border border-border bg-surface" data-testid="diff-file">
      <button
        type="button"
        aria-expanded={open}
        aria-controls={id}
        onClick={() => setOpen((v) => !v)}
        className="flex min-h-12 w-full items-center gap-2.5 px-3 py-2 text-left"
      >
        <span className={cx('w-3 shrink-0 font-mono text-xs font-semibold', STATUS_COLOR[file.status])}>
          {STATUS_MARK[file.status]}
        </span>
        <span className="min-w-0 flex-1 font-mono text-[12.5px] wrap-anywhere">{file.path}</span>
        <Stat file={file} />
        <ChevronDownIcon size={16} className={cx('shrink-0 text-faint transition-transform', open && 'rotate-180')} />
      </button>
      {open && (
        <div id={id} className="border-t border-border py-1">
          <Patch patch={file.patch} lineNumbers={false} />
        </div>
      )}
    </div>
  )
}
