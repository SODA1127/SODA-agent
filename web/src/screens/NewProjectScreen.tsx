import { useQueryClient } from '@tanstack/react-query'
import { useState, type FormEvent } from 'react'
import { useNavigate } from 'react-router'
import { useApi } from '../api/ApiContext'
import { errorText } from '../api/ConsoleApi'
import { qk, useRepoProjects } from '../api/queries'
import { MAX_MESSAGE_BYTES, PROJECT_NAME_RE } from '../api/types'
import { Field, fieldClass, textAreaClass, Toggle } from '../components/form'
import { RemoteNotice, writesBlocked } from '../components/RemoteNotice'
import { Button, ScreenHeader } from '../components/ui'
import { isStepUpCancelled, useStepUp } from '../state/StepUpContext'

/** `/projects/new`: git init a new repo under the first runner root, optionally start a session in it. */
export function NewProjectScreen() {
  const api = useApi()
  const qc = useQueryClient()
  const navigate = useNavigate()
  const { guard } = useStepUp()
  const projects = useRepoProjects()
  const [name, setName] = useState('')
  const [description, setDescription] = useState('')
  const [startNow, setStartNow] = useState(true)
  const [prompt, setPrompt] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const root = projects.data?.remote?.roots?.[0] ?? '~/Documents/git'
  const nameOk = PROJECT_NAME_RE.test(name)
  const taken = !!projects.data?.items.some((p) => p.name === name)
  const nameError = name && !nameOk ? '소문자·숫자로 시작하고 a-z 0-9 . _ - 만 씁니다 (64자 이하).' : taken ? '같은 이름의 프로젝트가 있습니다.' : null
  const tooLong = new TextEncoder().encode(prompt).byteLength > MAX_MESSAGE_BYTES
  const blocked = writesBlocked(projects.data?.runnerOnline, projects.data?.remote)
  const ready = nameOk && !taken && !blocked && !busy && (!startNow || (prompt.trim() && !tooLong))

  const onSubmit = async (e: FormEvent) => {
    e.preventDefault()
    if (!ready) return
    setBusy(true)
    setError(null)
    try {
      const created = await guard(() =>
        api.createProject({
          name,
          ...(description.trim() ? { description: description.trim() } : {}),
          ...(startNow && prompt.trim() ? { initPrompt: prompt } : {}),
        }),
      )
      await qc.invalidateQueries({ queryKey: qk.repoProjects })
      void qc.invalidateQueries({ queryKey: qk.cmuxSessions })
      navigate(created.session ? `/cmux/${created.session.sessionId}` : `/projects/${encodeURIComponent(created.name)}`)
    } catch (err) {
      if (!isStepUpCancelled(err)) setError(errorText(err, '프로젝트를 만들지 못했습니다.'))
      setBusy(false)
    }
  }

  return (
    <div data-testid="new-project-screen">
      <ScreenHeader title="새 프로젝트" subtitle="Mac에 git 레포를 만듭니다" back="/" inner="px-2 lg:mx-auto lg:max-w-xl lg:px-8" />
      <form onSubmit={onSubmit} className="mx-auto max-w-xl space-y-5 px-4 py-5 lg:px-8" aria-label="새 프로젝트">
        <RemoteNotice runnerOnline={projects.data?.runnerOnline} remote={projects.data?.remote} />
        <Field
          label="이름"
          htmlFor="project-name"
          error={nameError}
          hint={
            <>
              <span className="font-mono text-[12.5px] wrap-anywhere">
                {root}/{name || '<이름>'}
              </span>
              에 만들고 <code className="font-mono">main</code> 브랜치로 첫 커밋을 합니다.
            </>
          }
        >
          <input
            id="project-name"
            required
            value={name}
            onChange={(e) => setName(e.target.value.trim())}
            autoCapitalize="none"
            autoCorrect="off"
            spellCheck={false}
            maxLength={64}
            placeholder="my-new-app"
            aria-invalid={!!nameError}
            className={`${fieldClass} font-mono`}
          />
        </Field>

        <Field label="설명 (선택)" htmlFor="project-description" hint="README.md에 들어갑니다.">
          <textarea
            id="project-description"
            rows={3}
            maxLength={2000}
            value={description}
            onChange={(e) => setDescription(e.target.value)}
            placeholder="이 프로젝트가 하는 일"
            className={textAreaClass}
          />
        </Field>

        <Toggle
          label="바로 세션 시작"
          hint="만든 뒤 cmux에 Claude Code를 열고 첫 프롬프트를 보냅니다."
          checked={startNow}
          onChange={setStartNow}
          testId="start-now"
        />

        {startNow && (
          <Field label="첫 프롬프트" htmlFor="project-prompt" error={tooLong ? '16 KiB 이하로 줄이세요.' : undefined}>
            <textarea
              id="project-prompt"
              rows={4}
              value={prompt}
              onChange={(e) => setPrompt(e.target.value)}
              placeholder="예: Vite + React로 할 일 목록 앱 뼈대를 만들어줘"
              className={textAreaClass}
            />
          </Field>
        )}

        {error && (
          <p role="alert" className="text-sm text-fail">
            {error}
          </p>
        )}

        <Button type="submit" variant="primary" className="w-full" disabled={!ready}>
          {busy ? '만드는 중…' : startNow ? '만들고 세션 시작' : '프로젝트 만들기'}
        </Button>
      </form>
    </div>
  )
}
