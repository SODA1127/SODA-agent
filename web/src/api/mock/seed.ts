import type { Decision, Project, Skill } from '../types'
import {
  cancelScenario,
  handoffScenario,
  permissionScenario,
  retryScenario,
  successScenario,
  type Scenario,
} from './scenarios'

export const SEED_PROJECTS: Omit<Project, 'lastSprint'>[] = [
  { id: 'soda-agent', name: 'soda-agent', repoPath: '~/dev/SODA-agent', defaultSkill: 'general' },
  { id: 'briefing-web', name: 'briefing-web', repoPath: '~/dev/briefing-web', defaultSkill: 'web/frontend' },
  { id: 'users-api', name: 'users-api', repoPath: '~/dev/users-api', defaultSkill: 'web/backend' },
  { id: 'schedule-bot', name: 'schedule-bot', repoPath: '~/dev/schedule-bot', defaultSkill: 'general' },
  { id: 'android-wallet', name: 'android-wallet', repoPath: '~/dev/android-wallet', defaultSkill: 'android' },
]

export const SEED_SKILLS: Skill[] = [
  { id: 'general', name: 'general', profile: 'workspace-write' },
  { id: 'web/frontend', name: 'web/frontend', profile: 'workspace-write' },
  { id: 'web/backend', name: 'web/backend', profile: 'workspace-write' },
  { id: 'android', name: 'android', profile: 'workspace-write' },
  { id: 'android/code-review', name: 'android/code-review', profile: 'read-only' },
  { id: 'android/migration', name: 'android/migration', profile: 'workspace-write' },
  { id: 'ios', name: 'ios', profile: 'workspace-write' },
  { id: 'devops', name: 'devops', profile: 'full' },
  { id: 'tools', name: 'tools', profile: 'workspace-write' },
]

export interface SeedSprint {
  projectId: string
  goal: string
  skill: string
  scenario: () => Scenario
  /** Finished sprints: minutes before "now" that the sprint started. */
  startedAgoMin?: number
  /** Decision used when walking a finished sprint's permission asks. */
  decision?: Decision
  /** Live sprints start playing when the mock is created. */
  live?: boolean
}

export const SEED_SPRINTS: SeedSprint[] = [
  {
    projectId: 'briefing-web',
    goal: 'legacy/date import를 @/lib/date로 교체하고 legacy 파일 삭제',
    skill: 'web/frontend',
    scenario: handoffScenario,
    startedAgoMin: 130,
  },
  {
    projectId: 'briefing-web',
    goal: '로그인 화면 비밀번호 필드에 표시/숨기기 토글 추가',
    skill: 'web/frontend',
    scenario: successScenario,
    startedAgoMin: 60 * 26,
  },
  {
    projectId: 'briefing-web',
    goal: '피드 캐시 계층 분리 (stale-while-revalidate)',
    skill: 'web/frontend',
    scenario: cancelScenario,
    startedAgoMin: 60 * 75,
  },
  {
    projectId: 'users-api',
    goal: 'POST /users 요청 본문 스키마 검증',
    skill: 'web/backend',
    scenario: permissionScenario,
    live: true,
  },
  {
    projectId: 'users-api',
    goal: 'GET /users 페이지네이션 응답 검증 추가',
    skill: 'web/backend',
    scenario: permissionScenario,
    decision: 'deny',
    startedAgoMin: 60 * 49,
  },
  {
    projectId: 'schedule-bot',
    goal: 'parse_schedule 끝 쉼표 처리와 겹치는 구간 병합',
    skill: 'general',
    scenario: () => retryScenario(),
    live: true,
  },
  {
    projectId: 'schedule-bot',
    goal: '반복 일정(RRULE) 파서 추가',
    skill: 'general',
    scenario: () => retryScenario({ finalPass: false }),
    startedAgoMin: 60 * 22,
  },
  {
    projectId: 'soda-agent',
    goal: 'jobs 스케줄 문자열 파서: 끝 쉼표와 겹치는 구간 처리',
    skill: 'general',
    scenario: () => retryScenario(),
    startedAgoMin: 300,
  },
]
