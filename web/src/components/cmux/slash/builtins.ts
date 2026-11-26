import type { SlashEntry } from '../../../api/types'

const builtin = (name: string, description: string, interactive = false): SlashEntry => ({
  name,
  description,
  source: 'builtin',
  ...(interactive ? { interactive: true } : {}),
})

/**
 * Claude Code built-ins, same names and order as BUILTINS in runner/sodarun/catalog.py. The menu
 * shows these on `/` until the session's full catalog arrives (or when it never does).
 */
export const BUILTIN_SLASH: SlashEntry[] = [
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

