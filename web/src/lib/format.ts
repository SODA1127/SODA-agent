import type { Phase, SprintState } from '../api/types'

export const STATE_LABEL: Record<SprintState, string> = {
  running: '실행 중',
  done: '완료',
  failed: '실패',
  cancelled: '취소됨',
}

export const PHASE_LABEL: Record<Phase, string> = {
  planning: '계획',
  guiding: '가이드',
  generating: '생성',
  evaluating: '평가',
}

export const BACKEND_LABEL = { lm_studio: 'LM Studio', claude: 'Claude' } as const

export function relativeTime(iso: string, now = Date.now()): string {
  const diff = Math.max(0, now - Date.parse(iso)) / 1000
  if (diff < 45) return '방금'
  if (diff < 3600) return `${Math.round(diff / 60)}분 전`
  if (diff < 86400) return `${Math.round(diff / 3600)}시간 전`
  const days = Math.round(diff / 86400)
  return days === 1 ? '어제' : `${days}일 전`
}

export function duration(fromIso: string, toIso?: string, now = Date.now()): string {
  const sec = Math.max(0, Math.round(((toIso ? Date.parse(toIso) : now) - Date.parse(fromIso)) / 1000))
  const h = Math.floor(sec / 3600)
  const m = Math.floor((sec % 3600) / 60)
  const s = sec % 60
  if (h) return `${h}시간 ${m}분`
  if (m) return `${m}분 ${s}초`
  return `${s}초`
}

export function countdown(seconds: number): string {
  const s = Math.max(0, Math.ceil(seconds))
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')}`
}

export function clockTime(iso: string): string {
  const d = new Date(iso)
  return `${String(d.getHours()).padStart(2, '0')}:${String(d.getMinutes()).padStart(2, '0')}:${String(d.getSeconds()).padStart(2, '0')}`
}

export function cx(...parts: (string | false | null | undefined)[]): string {
  return parts.filter(Boolean).join(' ')
}
