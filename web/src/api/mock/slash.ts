// Mock `/` menu of a cmux session: what runner/sodarun/catalog.py sends on subscribe.
import type { SlashEntry } from '../types'

const builtin = (name: string, description: string, interactive = false): SlashEntry => ({
  name,
  description,
  source: 'builtin',
  ...(interactive ? { interactive: true } : {}),
})

/** Same built-ins and order as BUILTINS in runner/sodarun/catalog.py. */
export const MOCK_BUILTINS: SlashEntry[] = [
  builtin('clear', '대화 기록을 지우고 새로 시작'),
  builtin('compact', '대화를 요약해 컨텍스트를 줄임 (뒤에 요약 지시를 붙일 수 있음)'),
  builtin('model', '모델 바꾸기 (예: /model sonnet). 인자 없으면 선택 창', true),
  builtin('cost', '이 세션의 토큰 사용량과 비용'),
  builtin('context', '컨텍스트 사용량 보기'),
  builtin('memory', '메모리 파일(CLAUDE.md) 편집', true),
  builtin('help', '도움말과 명령 목록', true),
  builtin('resume', '이전 대화 이어서 하기 (선택 창)', true),
  builtin('review', '풀 리퀘스트 코드 리뷰'),
  builtin('init', '프로젝트를 살펴보고 CLAUDE.md 만들기'),
  builtin('agents', '서브에이전트 관리 (설정 창)', true),
  builtin('mcp', 'MCP 서버 연결 관리 (설정 창)', true),
  builtin('permissions', '도구 권한 규칙 보기·바꾸기 (설정 창)', true),
]

export const MOCK_CATALOG: SlashEntry[] = [
  ...MOCK_BUILTINS,
  { name: 'caveman', description: 'Ultra-compressed communication mode. Cuts token usage by speaking tersely.', source: 'user' },
  { name: 'household-ledger', description: '뱅크샐러드 내보내기로 월 가계부를 채움', source: 'user' },
  { name: 'humanize-korean', description: 'AI가 쓴 한글 글을 사람이 쓴 글처럼 윤문', source: 'user' },
  { name: 'sdd', description: 'Spec-Driven Development: spec → plan → exec → sync', source: 'user', hint: '[spec|plan|exec]' },
  { name: 'frontend:component', description: 'Make a React component with tests', source: 'user', hint: '<name>' },
  { name: 'deploy-preview', description: '미리보기 배포를 올리고 URL을 알려 줌', source: 'project' },
  { name: 'e2e-shots', description: 'Playwright 스크린샷을 다시 찍고 비교', source: 'project' },
  { name: 'superpowers:brainstorming', description: 'Explores user intent, requirements and design before implementation.', source: 'plugin' },
  { name: 'superpowers:writing-plans', description: 'Use when you have a spec or requirements for a multi-step task', source: 'plugin' },
  { name: 'superpowers:systematic-debugging', description: 'Use when encountering any bug, test failure, or unexpected behavior', source: 'plugin' },
  { name: 'ralph-loop:ralph-loop', description: 'Start Ralph Loop in current session', source: 'plugin', hint: 'PROMPT [--max-iterations N]' },
  { name: 'cloudflare:build-agent', description: 'Build an AI agent on Cloudflare using the Agents SDK', source: 'plugin' },
]

/** What the mock session says after a slash command. */
export function mockSlashReply(name: string): string {
  if (name === 'compact') return '대화를 요약했습니다. 이전 내용은 요약본으로 이어집니다.'
  if (name === 'clear') return '대화 기록을 지웠습니다.'
  if (name === 'cost' || name === 'context') return '이 세션: 입력 41.2k 토큰 · 출력 6.8k 토큰'
  return `/${name} 명령을 실행했습니다.`
}
