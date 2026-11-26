// Mock `/` menu of a cmux session: what runner/sodarun/catalog.py sends on subscribe.
import { BUILTIN_SLASH } from '../../components/cmux/slash/builtins'
import type { SlashEntry } from '../types'

export const MOCK_CATALOG: SlashEntry[] = [
  ...BUILTIN_SLASH,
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

/** A Claude Code `/status` panel, as the runner would read it off the screen (made up). */
export function mockStatusScreen(cwd: string, sessionId: string): string {
  return [
    ' Settings:  Status   Config   Usage   (←/→ or tab to cycle)',
    '',
    ' Version:          2.1.400',
    ' Session name:     /rename to add a name',
    ` Session ID:       ${sessionId}`,
    ` cwd:              ${cwd}`,
    ' Login method:     Claude account',
    '',
    ' Model:            Default (Opus)',
    ' Memory:           project: CLAUDE.md · user: ~/.claude/CLAUDE.md',
    ' MCP servers:      cloudflare ✔ · matlab ✔ · pencil ✘ (needs auth)',
    ' Setting sources:  User settings, Project local settings, a rather long list that runs past the card width',
    '',
    ' Esc to cancel',
  ].join('\n')
}

/** The prompt again after Esc. */
export function mockPromptScreen(): string {
  return ['╭──────────────────────────────────────────────╮', '│ >                                            │', '╰──────────────────────────────────────────────╯', '  ? for shortcuts'].join('\n')
}

/** What the mock session says after a slash command. */
export function mockSlashReply(name: string): string {
  if (name === 'compact') return '대화를 요약했습니다. 이전 내용은 요약본으로 이어집니다.'
  if (name === 'clear') return '대화 기록을 지웠습니다.'
  if (name === 'cost' || name === 'context') return '이 세션: 입력 41.2k 토큰 · 출력 6.8k 토큰'
  return `/${name} 명령을 실행했습니다.`
}
