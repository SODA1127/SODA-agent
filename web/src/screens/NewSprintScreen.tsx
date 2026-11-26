import { useEffect, useState, type FormEvent, type ReactNode } from 'react'
import { useNavigate, useSearchParams } from 'react-router'
import { useApi } from '../api/ApiContext'
import { isMockApi } from '../api'
import { SCENARIO_IDS, SCENARIO_LABELS, type ScenarioId } from '../api/mock/scenarios'
import { useCreateSprint, useProjects, useSkills } from '../api/queries'
import { PROFILES, REMOTE_PROFILE_CAP, type Backend, type Profile, type Skill } from '../api/types'
import { Button, ScreenHeader, Segmented } from '../components/ui'
import { BACKEND_LABEL } from '../lib/format'

const capIndex = PROFILES.indexOf(REMOTE_PROFILE_CAP)

/** Remote sprints cannot exceed `workspace-write`. */
export function clampProfile(p: Profile): Profile {
  return PROFILES.indexOf(p) > capIndex ? REMOTE_PROFILE_CAP : p
}

const fieldClass =
  'block h-12 w-full rounded-lg border border-border-strong bg-surface px-3 text-[15px] outline-none focus:border-accent focus:ring-2 focus:ring-accent/25'

export function NewSprintScreen() {
  const api = useApi()
  const navigate = useNavigate()
  const [params] = useSearchParams()
  const projects = useProjects()
  const skills = useSkills()
  const create = useCreateSprint()

  const [projectId, setProjectId] = useState(params.get('project') ?? '')
  const [skillId, setSkillId] = useState('')
  const [goal, setGoal] = useState('')
  const [profile, setProfile] = useState<Profile>('workspace-write')
  const [backend, setBackend] = useState<Backend>('lm_studio')
  const [scenario, setScenario] = useState<ScenarioId | 'auto'>('auto')

  const skillById = (id: string): Skill | undefined => skills.data?.find((s) => s.id === id)
  const selectedSkill = skillById(skillId)
  const clamped = !!selectedSkill && clampProfile(selectedSkill.profile) !== selectedSkill.profile

  // Defaults: first project, then the project's default skill and that skill's profile.
  useEffect(() => {
    if (!projectId && projects.data?.length) setProjectId(projects.data[0].id)
  }, [projects.data, projectId])

  useEffect(() => {
    const project = projects.data?.find((p) => p.id === projectId)
    if (!project || !skills.data) return
    const next = project.defaultSkill && skillById(project.defaultSkill) ? project.defaultSkill : skills.data[0]?.id
    if (next) selectSkill(next)
  }, [projectId, skills.data, projects.data])

  function selectSkill(id: string) {
    setSkillId(id)
    const s = skillById(id)
    if (s) setProfile(clampProfile(s.profile))
  }

  async function onSubmit(e: FormEvent) {
    e.preventDefault()
    if (!projectId || !skillId || !goal.trim()) return
    if (isMockApi(api)) api.setNextScenario(scenario === 'auto' ? undefined : scenario)
    const { sprintId } = await create.mutateAsync({ projectId, skill: skillId, goal: goal.trim(), profile, backend })
    navigate(`/sprints/${sprintId}`)
  }

  return (
    <div>
      <ScreenHeader title="새 스프린트" inner="px-2 lg:mx-auto lg:max-w-xl lg:px-8" />
      <form onSubmit={onSubmit} className="mx-auto max-w-xl space-y-5 px-4 py-5 lg:px-8" aria-label="새 스프린트">
        <Field label="프로젝트" htmlFor="project">
          <select id="project" className={fieldClass} value={projectId} onChange={(e) => setProjectId(e.target.value)}>
            {projects.data?.map((p) => (
              <option key={p.id} value={p.id}>
                {p.name}
              </option>
            ))}
          </select>
        </Field>

        <Field label="스킬" htmlFor="skill" hint="스킬을 고르면 기본 프로필이 채워집니다.">
          <select id="skill" className={`${fieldClass} font-mono text-[14px]`} value={skillId} onChange={(e) => selectSkill(e.target.value)}>
            {skills.data?.map((s) => (
              <option key={s.id} value={s.id}>
                {s.name} ({s.profile})
              </option>
            ))}
          </select>
        </Field>

        <Field label="목표" htmlFor="goal">
          <textarea
            id="goal"
            required
            rows={4}
            value={goal}
            onChange={(e) => setGoal(e.target.value)}
            placeholder="예: 로그인 화면 비밀번호 필드에 표시/숨기기 토글 추가"
            className="block w-full resize-y rounded-lg border border-border-strong bg-surface px-3 py-2.5 text-[15px] leading-relaxed outline-none focus:border-accent focus:ring-2 focus:ring-accent/25"
          />
        </Field>

        <Field label="프로필">
          <Segmented
            label="프로필"
            name="profile"
            value={profile}
            onChange={setProfile}
            options={PROFILES.map((p) => ({ value: p, label: p, disabled: PROFILES.indexOf(p) > capIndex }))}
          />
          <p className="mt-1.5 text-[13px] text-muted" data-testid="profile-note">
            {clamped ? (
              <>
                이 스킬의 기본 프로필은 <code className="font-mono">{selectedSkill?.profile}</code>이지만 원격 상한에 맞춰{' '}
                <code className="font-mono">{REMOTE_PROFILE_CAP}</code>로 낮췄습니다.{' '}
              </>
            ) : null}
            <code className="font-mono">full</code>은 Mac에서 로컬로 실행할 때만 쓸 수 있습니다. 원격 상한은{' '}
            <code className="font-mono">{REMOTE_PROFILE_CAP}</code>입니다.
          </p>
        </Field>

        <Field label="백엔드">
          <Segmented
            label="백엔드"
            name="backend"
            value={backend}
            onChange={setBackend}
            options={(Object.keys(BACKEND_LABEL) as Backend[]).map((b) => ({ value: b, label: BACKEND_LABEL[b] }))}
          />
        </Field>

        {isMockApi(api) && (
          <Field label="mock 시나리오" htmlFor="scenario" hint="mock 모드 전용. 자동은 5개 시나리오를 순서대로 돌립니다.">
            <select
              id="scenario"
              className={fieldClass}
              value={scenario}
              onChange={(e) => setScenario(e.target.value as ScenarioId | 'auto')}
            >
              <option value="auto">자동 (순환)</option>
              {SCENARIO_IDS.map((id) => (
                <option key={id} value={id}>
                  {SCENARIO_LABELS[id]}
                </option>
              ))}
            </select>
          </Field>
        )}

        {create.isError && (
          <p role="alert" className="text-sm text-fail">
            시작하지 못했습니다: {create.error instanceof Error ? create.error.message : '알 수 없는 오류'}
          </p>
        )}

        <Button type="submit" variant="primary" className="w-full" disabled={create.isPending || !goal.trim() || !skillId}>
          {create.isPending ? '시작하는 중…' : '스프린트 시작'}
        </Button>
      </form>
    </div>
  )
}

function Field({
  label,
  htmlFor,
  hint,
  children,
}: {
  label: string
  htmlFor?: string
  hint?: string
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
      {hint && <p className="text-[13px] text-muted">{hint}</p>}
    </div>
  )
}
