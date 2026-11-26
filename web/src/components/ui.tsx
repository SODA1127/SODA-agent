import type { ButtonHTMLAttributes, ReactNode } from 'react'
import { Link } from 'react-router'
import type { SprintState } from '../api/types'
import { cx, STATE_LABEL } from '../lib/format'
import { ChevronLeftIcon } from './icons'

type ButtonVariant = 'primary' | 'secondary' | 'ghost' | 'danger'

const VARIANT: Record<ButtonVariant, string> = {
  primary: 'bg-accent text-accent-fg hover:opacity-90 border border-transparent',
  secondary: 'bg-surface text-fg border border-border-strong hover:bg-surface-2',
  ghost: 'bg-transparent text-fg border border-transparent hover:bg-surface-2',
  danger: 'bg-fail text-white border border-transparent hover:opacity-90',
}

export function Button({
  variant = 'secondary',
  className,
  ...rest
}: ButtonHTMLAttributes<HTMLButtonElement> & { variant?: ButtonVariant }) {
  return (
    <button
      type="button"
      className={cx(
        'inline-flex min-h-11 items-center justify-center gap-2 rounded-lg px-4 text-[15px] font-medium transition-colors disabled:opacity-45',
        VARIANT[variant],
        className,
      )}
      {...rest}
    />
  )
}

const STATE_STYLE: Record<SprintState, string> = {
  running: 'text-run bg-run-soft',
  done: 'text-ok bg-ok-soft',
  failed: 'text-fail bg-fail-soft',
  cancelled: 'text-cancel bg-cancel-soft',
}

const DOT_STYLE: Record<SprintState, string> = {
  running: 'bg-run',
  done: 'bg-ok',
  failed: 'bg-fail',
  cancelled: 'bg-cancel',
}

export function StatusDot({ state, className }: { state: SprintState; className?: string }) {
  return (
    <span
      aria-hidden="true"
      className={cx(
        'inline-block h-2 w-2 shrink-0 rounded-full',
        DOT_STYLE[state],
        state === 'running' && 'animate-soda-pulse',
        className,
      )}
    />
  )
}

export function StatusBadge({ state, className }: { state: SprintState; className?: string }) {
  return (
    <span
      className={cx(
        'inline-flex h-6 shrink-0 items-center gap-1.5 rounded-md px-2 text-xs font-medium',
        STATE_STYLE[state],
        className,
      )}
      data-state={state}
    >
      <StatusDot state={state} className="h-1.5 w-1.5" />
      {STATE_LABEL[state]}
    </span>
  )
}

export function Wordmark({ className }: { className?: string }) {
  return (
    <span className={cx('inline-flex items-baseline gap-1 font-mono text-[15px] font-bold tracking-[0.22em]', className)}>
      SODA
      <span aria-hidden="true" className="inline-block h-1.5 w-1.5 translate-y-[-1px] rounded-[1px] bg-accent" />
    </span>
  )
}

export function Mono({ children, className }: { children: ReactNode; className?: string }) {
  return <span className={cx('font-mono text-[13px]', className)}>{children}</span>
}

/** Sticky top bar for mobile screens; on desktop it renders as a plain page header. */
export function ScreenHeader({
  title,
  subtitle,
  back,
  right,
  className,
  inner,
  titleLines = 1,
}: {
  /** 2: wrap the title onto a second line (then ellipsis) instead of cutting it at one. */
  titleLines?: 1 | 2
  title: ReactNode
  subtitle?: ReactNode
  back?: string
  right?: ReactNode
  className?: string
  /** Replaces the inner row's padding, e.g. to match a centered page width on desktop. */
  inner?: string
}) {
  return (
    <header
      className={cx(
        'pt-safe sticky top-[var(--banner-h,0px)] z-20 border-b border-border bg-bg/92 backdrop-blur supports-[backdrop-filter]:bg-bg/80',
        className,
      )}
    >
      <div className={cx('flex min-h-14 items-center gap-1', inner ?? 'px-2 lg:px-6')}>
        {back ? (
          <Link
            to={back}
            aria-label="뒤로"
            className="-ml-0.5 inline-flex h-11 w-11 shrink-0 items-center justify-center rounded-lg text-muted hover:bg-surface-2 hover:text-fg"
          >
            <ChevronLeftIcon size={22} />
          </Link>
        ) : (
          <span className="w-2 lg:w-0" />
        )}
        <div className="min-w-0 flex-1 py-2">
          <h1
            className={cx(
              'text-[17px] font-semibold leading-tight',
              titleLines === 2 ? 'line-clamp-2 wrap-anywhere' : 'truncate',
            )}
          >
            {title}
          </h1>
          {subtitle && <div className="mt-0.5 truncate text-[13px] text-muted">{subtitle}</div>}
        </div>
        {right && <div className="flex shrink-0 items-center gap-1 pr-1">{right}</div>}
      </div>
    </header>
  )
}

export function Segmented<T extends string>({
  label,
  value,
  options,
  onChange,
  name,
}: {
  label: string
  name: string
  value: T
  options: { value: T; label: string; disabled?: boolean }[]
  onChange: (v: T) => void
}) {
  return (
    <div role="radiogroup" aria-label={label} className="flex w-full rounded-lg border border-border bg-surface-2 p-1">
      {options.map((o) => {
        const selected = o.value === value
        return (
          <button
            key={o.value}
            type="button"
            role="radio"
            name={name}
            aria-checked={selected}
            disabled={o.disabled}
            onClick={() => onChange(o.value)}
            className={cx(
              'min-h-11 min-w-0 flex-auto rounded-md px-2 font-mono text-[12.5px] transition-colors disabled:opacity-40 sm:text-[13px]',
              selected ? 'bg-surface text-fg shadow-sm ring-1 ring-border-strong' : 'text-muted hover:text-fg',
            )}
          >
            <span className="block truncate">{o.label}</span>
          </button>
        )
      })}
    </div>
  )
}

export function Section({ title, children, right }: { title: string; children: ReactNode; right?: ReactNode }) {
  return (
    <section className="space-y-2">
      <div className="flex items-center justify-between px-1">
        <h2 className="text-xs font-semibold tracking-wide text-faint uppercase">{title}</h2>
        {right}
      </div>
      {children}
    </section>
  )
}

export function EmptyState({ title, children }: { title: string; children?: ReactNode }) {
  return (
    <div className="rounded-xl border border-dashed border-border px-5 py-10 text-center">
      <p className="font-medium">{title}</p>
      {children && <div className="mt-1 text-sm text-muted">{children}</div>}
    </div>
  )
}

export function Spinner({ label = '불러오는 중' }: { label?: string }) {
  return (
    <div role="status" className="flex items-center gap-2 px-4 py-8 text-sm text-muted">
      <span className="h-3 w-3 animate-spin rounded-full border-2 border-border-strong border-t-accent" />
      {label}
    </div>
  )
}
