import type { SlashEntry } from '../../../api/types'

const builtin = (name: string, description: string, interactive = false): SlashEntry => ({
  name,
  description,
  source: 'builtin',
  ...(interactive ? { interactive: true } : {}),
})

/**
 * Claude Code built-ins, same names, order and `interactive` flags as BUILTINS in
 * runner/sodarun/catalog.py. The menu shows these on `/` until the session's full catalog arrives
 * (or when it never does). `interactive`: a panel or picker opens in the terminal; the runner
 * sends back a snapshot of the screen.
 */
export const BUILTIN_SLASH: SlashEntry[] = [
  builtin('clear', '대화 기록을 지우고 새로 시작'),
  builtin('compact', '대화를 요약해 컨텍스트를 줄임 (뒤에 요약 지시를 붙일 수 있음)'),
  builtin('status', '버전·모델·계정·연결 상태 보기', true),
  builtin('usage', '세션 비용과 요금제 사용량 보기', true),
  builtin('cost', '/usage와 같음: 세션 비용과 사용량', true),
  builtin('context', '컨텍스트 사용량을 격자로 보기', true),
  builtin('model', '모델 바꾸기 (예: /model sonnet). 인자 없으면 선택 창', true),
  builtin('config', '설정 화면 열기 (key=value로 바로 바꿀 수도 있음)', true),
  builtin('memory', '메모리 파일(CLAUDE.md)과 자동 메모리 관리', true),
  builtin('permissions', '도구 권한 규칙 보기·바꾸기', true),
  builtin('mcp', 'MCP 서버 연결 관리', true),
  builtin('agents', '서브에이전트 만들기·관리 안내'),
  builtin('hooks', '훅 설정 보기', true),
  builtin('ide', 'IDE 연동 관리와 상태', true),
  builtin('doctor', '설치·설정 점검 후 고칠 점 제안'),
  builtin('login', 'Anthropic 계정 로그인 (Mac에서 브라우저가 열림)', true),
  builtin('help', '도움말과 명령 목록', true),
  builtin('resume', '이전 대화 이어서 하기 (인자 없으면 선택 창)', true),
  builtin('review', '코드 리뷰 (/code-review의 별칭)'),
  builtin('init', '프로젝트를 살펴보고 CLAUDE.md 만들기'),
]

/** Never offered (they end the session or change the terminal); the runner leaves them out too. */
export const BLOCKED_SLASH: ReadonlySet<string> = new Set(['logout', 'exit', 'quit', 'bug', 'terminal-setup', 'vim', 'upgrade'])
