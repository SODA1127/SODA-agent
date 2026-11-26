import { useEffect, useRef, useState, type FormEvent } from 'react'
import { useApi } from '../../api/ApiContext'
import { errorText } from '../../api/ConsoleApi'
import { KeyIcon, XIcon } from '../icons'
import { Button } from '../ui'

/**
 * TOTP code prompt before a write action. Mobile: bottom sheet; desktop: centered dialog.
 * The input asks the OS for one-time-code autofill and a number pad.
 */
export function StepUpModal({ onDone, onCancel }: { onDone: () => void; onCancel: () => void }) {
  const api = useApi()
  const [code, setCode] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const input = useRef<HTMLInputElement>(null)
  const submitted = useRef('')

  useEffect(() => {
    input.current?.focus()
    const onKey = (e: KeyboardEvent) => e.key === 'Escape' && onCancel()
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [onCancel])

  const submit = async (value = code) => {
    if (busy || !/^\d{6}$/.test(value) || submitted.current === value) return
    submitted.current = value
    setBusy(true)
    setError(null)
    try {
      await api.verifyStepUp(value)
      onDone()
    } catch (e) {
      setError(errorText(e, '인증하지 못했습니다.'))
      setCode('')
      submitted.current = ''
      setBusy(false)
      input.current?.focus()
    }
  }

  const onSubmit = (e: FormEvent) => {
    e.preventDefault()
    void submit()
  }

  return (
    <div data-kb-fit className="fixed inset-0 z-[60] flex flex-col justify-end sm:items-center sm:justify-center" role="dialog" aria-modal="true" aria-labelledby="stepup-title">
      <div aria-hidden="true" className="absolute inset-0 bg-black/50" onClick={onCancel} />
      <form
        onSubmit={onSubmit}
        data-testid="stepup-modal"
        className="animate-sheet-in pb-safe relative w-full rounded-t-2xl border-t border-border bg-surface shadow-2xl sm:max-w-sm sm:rounded-2xl sm:border"
      >
        <div className="flex items-start gap-3 px-5 pt-5">
          <span className="mt-0.5 inline-flex h-9 w-9 shrink-0 items-center justify-center rounded-lg bg-accent-soft text-accent">
            <KeyIcon size={18} />
          </span>
          <div className="min-w-0 flex-1">
            <h2 id="stepup-title" className="text-[16px] font-semibold">
              2차 인증
            </h2>
            <p className="mt-0.5 text-[13.5px] text-muted">인증 앱의 6자리 코드를 입력하세요. 1시간 동안 쓰기 작업이 열립니다.</p>
          </div>
          <button
            type="button"
            onClick={onCancel}
            aria-label="닫기"
            className="-mt-2 -mr-2 inline-flex h-11 w-11 shrink-0 items-center justify-center rounded-lg text-muted hover:bg-surface-2"
          >
            <XIcon size={18} />
          </button>
        </div>
        <div className="space-y-3 px-5 pt-4 pb-5">
          <label htmlFor="stepup-code" className="sr-only">
            인증 코드
          </label>
          <input
            id="stepup-code"
            ref={input}
            value={code}
            onChange={(e) => {
              const v = e.target.value.replace(/\D/g, '').slice(0, 6)
              setCode(v)
              if (v.length === 6) void submit(v)
            }}
            inputMode="numeric"
            autoComplete="one-time-code"
            pattern="\d{6}"
            maxLength={6}
            enterKeyHint="done"
            placeholder="000000"
            aria-invalid={!!error}
            aria-describedby={error ? 'stepup-error' : undefined}
            disabled={busy}
            className="block h-14 w-full rounded-xl border border-border-strong bg-bg text-center font-mono text-[26px] tracking-[0.45em] tabular-nums outline-none placeholder:text-faint focus:border-accent focus:ring-2 focus:ring-accent/30"
          />
          {error && (
            <p id="stepup-error" role="alert" className="text-sm text-fail">
              {error}
            </p>
          )}
          <div className="grid grid-cols-2 gap-2.5">
            <Button onClick={onCancel}>취소</Button>
            <Button type="submit" variant="primary" disabled={busy || code.length !== 6}>
              {busy ? '확인 중…' : '확인'}
            </Button>
          </div>
        </div>
      </form>
    </div>
  )
}
