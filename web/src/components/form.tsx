import type { ReactNode } from 'react'
import { cx } from '../lib/format'

export const fieldClass =
  'block h-12 w-full rounded-lg border border-border-strong bg-surface px-3 text-[15px] outline-none focus:border-accent focus:ring-2 focus:ring-accent/25'

export const textAreaClass =
  'block w-full resize-y rounded-lg border border-border-strong bg-surface px-3 py-2.5 text-[15px] leading-relaxed outline-none focus:border-accent focus:ring-2 focus:ring-accent/25'

export function Field({
  label,
  htmlFor,
  hint,
  error,
  children,
}: {
  label: string
  htmlFor?: string
  hint?: ReactNode
  error?: string | null
  children: ReactNode
}) {
  return (
    <div className="space-y-1.5">
      {htmlFor ? (
        <label htmlFor={htmlFor} className="block text-sm font-medium">
          {label}
        </label>
      ) : (
        <p className="text-sm font-medium">{label}</p>
      )}
      {children}
      {error ? (
        <p className="text-[13px] text-fail" id={htmlFor ? `${htmlFor}-error` : undefined}>
          {error}
        </p>
      ) : (
        hint && <p className="text-[13px] text-muted">{hint}</p>
      )}
    </div>
  )
}

/** A 44px+ on/off switch with its label on the left. */
export function Toggle({
  label,
  hint,
  checked,
  onChange,
  testId,
}: {
  label: string
  hint?: string
  checked: boolean
  onChange: (v: boolean) => void
  testId?: string
}) {
  return (
    <button
      type="button"
      role="switch"
      aria-checked={checked}
      onClick={() => onChange(!checked)}
      data-testid={testId}
      className="flex min-h-12 w-full items-center gap-3 rounded-lg border border-border bg-surface px-3 py-2 text-left"
    >
      <span className="min-w-0 flex-1">
        <span className="block text-[15px] font-medium">{label}</span>
        {hint && <span className="block text-[13px] text-muted">{hint}</span>}
      </span>
      <span
        aria-hidden="true"
        className={cx('relative inline-flex h-7 w-12 shrink-0 rounded-full transition-colors', checked ? 'bg-accent' : 'bg-border-strong')}
      >
        <span
          className={cx(
            'absolute top-0.5 h-6 w-6 rounded-full bg-white shadow transition-transform',
            checked ? 'translate-x-[22px]' : 'translate-x-0.5',
          )}
        />
      </span>
    </button>
  )
}
