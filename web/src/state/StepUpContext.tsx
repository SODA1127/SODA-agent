import { useQueryClient } from '@tanstack/react-query'
import { createContext, useCallback, useContext, useMemo, useRef, useState, type ReactNode } from 'react'
import { useApi } from '../api/ApiContext'
import { isStepUpRequired } from '../api/ConsoleApi'
import { qk } from '../api/queries'
import { StepUpModal } from '../components/stepup/StepUpModal'

/** The user closed the code modal: the action was not sent. Callers usually ignore it. */
export class StepUpCancelled extends Error {
  constructor() {
    super('step-up cancelled')
  }
}

export const isStepUpCancelled = (e: unknown) => e instanceof StepUpCancelled

interface StepUpCtx {
  /**
   * Runs a write action. When the server answers `stepup_required`, opens the code modal and,
   * after a good code, runs the action once more. Rejects with StepUpCancelled if the user closes it.
   */
  guard: <T>(action: () => Promise<T>) => Promise<T>
  /** Opens the code modal now (settings "지금 인증"). Resolves true after a good code. */
  prompt: () => Promise<boolean>
  lock: () => Promise<void>
}

const Ctx = createContext<StepUpCtx | null>(null)

export function useStepUp(): StepUpCtx {
  const v = useContext(Ctx)
  if (!v) throw new Error('useStepUp must be used inside <StepUpProvider>')
  return v
}

export function StepUpProvider({ children }: { children: ReactNode }) {
  const api = useApi()
  const qc = useQueryClient()
  const [open, setOpen] = useState(false)
  const waiters = useRef<((ok: boolean) => void)[]>([])

  const prompt = useCallback(
    () =>
      new Promise<boolean>((resolve) => {
        waiters.current.push(resolve)
        setOpen(true)
      }),
    [],
  )

  const finish = useCallback(
    (ok: boolean) => {
      setOpen(false)
      const list = waiters.current
      waiters.current = []
      for (const w of list) w(ok)
      void qc.invalidateQueries({ queryKey: qk.stepUp })
    },
    [qc],
  )

  const guard = useCallback(
    async <T,>(action: () => Promise<T>): Promise<T> => {
      try {
        return await action()
      } catch (e) {
        if (!isStepUpRequired(e)) throw e
      }
      if (!(await prompt())) throw new StepUpCancelled()
      return action()
    },
    [prompt],
  )

  const lock = useCallback(async () => {
    await api.lockStepUp()
    await qc.invalidateQueries({ queryKey: qk.stepUp })
  }, [api, qc])

  const value = useMemo(() => ({ guard, prompt, lock }), [guard, prompt, lock])
  return (
    <Ctx.Provider value={value}>
      {children}
      {open && <StepUpModal onDone={() => finish(true)} onCancel={() => finish(false)} />}
    </Ctx.Provider>
  )
}
