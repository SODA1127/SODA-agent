import { useQueryClient } from '@tanstack/react-query'
import { useEffect, useState, type FormEvent } from 'react'
import { useNavigate, useSearchParams } from 'react-router'
import { useApi } from '../api/ApiContext'
import { errorText } from '../api/ConsoleApi'
import { qk, useRepoProjects } from '../api/queries'
import { MAX_MESSAGE_BYTES } from '../api/types'
import { Field, fieldClass, textAreaClass } from '../components/form'
import { RemoteNotice, writesBlocked } from '../components/RemoteNotice'
import { Button, EmptyState, ScreenHeader, Spinner } from '../components/ui'
import { isStepUpCancelled, useStepUp } from '../state/StepUpContext'

/** `/cmux/new?project=<path>`: start Claude Code in a new cmux workspace on the Mac. */
export function NewCmuxSessionScreen() {
  const api = useApi()
  const qc = useQueryClient()
  const navigate = useNavigate()
  const { guard } = useStepUp()
  const [params] = useSearchParams()
  const projects = useRepoProjects()
  const [projectPath, setProjectPath] = useState(params.get('project') ?? '')
  const [prompt, setPrompt] = useState('')
  const [name, setName] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const items = projects.data?.items ?? []
  const selected = items.find((p) => p.path === projectPath)
  const blocked = writesBlocked(projects.data?.runnerOnline, projects.data?.remote)
  const tooLong = new TextEncoder().encode(prompt).byteLength > MAX_MESSAGE_BYTES

  useEffect(() => {
    if (!projectPath && items[0]) setProjectPath(items[0].path)
  }, [items, projectPath])

  const onSubmit = async (e: FormEvent) => {
    e.preventDefault()
    if (!selected || !prompt.trim() || busy || blocked || tooLong) return
    setBusy(true)
    setError(null)
    try {
      const created = await guard(() =>
        api.createCmuxSession({ projectPath: selected.path, prompt, ...(name.trim() ? { name: name.trim() } : {}) }),
      )
      await qc.invalidateQueries({ queryKey: qk.cmuxSessions })
      void qc.invalidateQueries({ queryKey: qk.repoProjects })
      navigate(`/cmux/${created.sessionId}`)
    } catch (err) {
      if (!isStepUpCancelled(err)) setError(errorText(err, '세션을 시작하지 못했습니다.'))
      setBusy(false)
    }
  }

  return (
    <div data-testid="new-session-screen">
      <ScreenHeader title="새 세션" subtitle="Mac의 cmux에 Claude Code를 엽니다" back="/cmux" inner="px-2 lg:mx-auto lg:max-w-xl lg:px-8" />
      <form onSubmit={onSubmit} className="mx-auto max-w-xl space-y-5 px-4 py-5 lg:px-8" aria-label="새 세션">
        <RemoteNotice runnerOnline={projects.data?.runnerOnline} remote={projects.data?.remote} />
        {projects.isLoading ? (
          <Spinner />
        ) : items.length === 0 ? (
          <EmptyState title="프로젝트가 없습니다">Mac 실행기의 roots 아래에 git 레포가 있어야 합니다.</EmptyState>
        ) : (
          <Field label="프로젝트" htmlFor="session-project" hint={selected && <span className="font-mono text-[12.5px] wrap-anywhere">{selected.path}</span>}>
            <select id="session-project" className={fieldClass} value={projectPath} onChange={(e) => setProjectPath(e.target.value)}>
              {items.map((p) => (
                <option key={p.path} value={p.path}>
                  {p.name}
                  {p.branch ? ` · ${p.branch}` : ''}
                </option>
              ))}
            </select>
          </Field>
        )}

        <Field label="프롬프트" htmlFor="session-prompt" error={tooLong ? '16 KiB 이하로 줄이세요.' : undefined}>
          <textarea
            id="session-prompt"
            required
            rows={5}
            value={prompt}
            onChange={(e) => setPrompt(e.target.value)}
            placeholder="예: README의 설치 절차를 최신 명령으로 고쳐줘"
            className={textAreaClass}
          />
        </Field>

        <Field label="이름 (선택)" htmlFor="session-name" hint="cmux 워크스페이스 제목이 됩니다. 비우면 프로젝트 이름을 씁니다.">
          <input
            id="session-name"
            value={name}
            maxLength={64}
            onChange={(e) => setName(e.target.value)}
            placeholder={selected?.name ?? '세션 이름'}
            className={fieldClass}
          />
        </Field>

        <p className="text-[13px] text-muted">
          이 세션의 권한 요청은 이 콘솔로 옵니다. 120초 안에 답하지 않으면 거부됩니다.
        </p>

        {error && (
          <p role="alert" className="text-sm text-fail">
            {error}
          </p>
        )}

        <Button type="submit" variant="primary" className="w-full" disabled={busy || blocked || !selected || !prompt.trim() || tooLong}>
          {busy ? '여는 중…' : '세션 시작'}
        </Button>
      </form>
    </div>
  )
}
