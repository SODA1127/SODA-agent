import { describe, expect, it } from 'vitest'
import type { CmuxSession } from '../../api/types'
import { sessionTitle, sortSessions, titleSuffixes } from './CmuxSessionList'

const s = (id: string, title: string | undefined, pidExists: boolean, updated: string, cwd = '/Users/me/proj'): CmuxSession => ({
  id,
  agent: 'claude',
  cwd,
  title,
  pidExists,
  updated,
})

describe('cmux titles', () => {
  it('falls back to the cwd basename', () => {
    expect(sessionTitle(s('a', undefined, true, '1', '/Users/me/alpha/'))).toBe('alpha')
    expect(sessionTitle(s('a', '  ', true, '1', '/Users/me/alpha'))).toBe('alpha')
    expect(sessionTitle(s('a', '하네스', true, '1'))).toBe('하네스')
  })

  it('marks repeated titles: several live get a short id, ended get 이전 세션', () => {
    const items = [
      s('aaaaaa11', '하네스', true, '3'),
      s('bbbbbb22', '하네스', true, '2'),
      s('cccccc33', '하네스', false, '1'),
      s('dddddd44', '혼자', false, '0'),
    ]
    const m = titleSuffixes(items)
    expect(m.get('aaaaaa11')).toBe('aaaaaa')
    expect(m.get('bbbbbb22')).toBe('bbbbbb')
    expect(m.get('cccccc33')).toBe('이전 세션 · cccccc')
    expect(m.has('dddddd44')).toBe(false)
    expect(titleSuffixes([s('x1', 't', true, '1'), s('y1', 't', false, '2')]).has('x1')).toBe(false)
  })

  it('sorts live sessions first, then newest', () => {
    const items = [s('old-live', 't', true, '2026-01-01'), s('new-dead', 't', false, '2026-12-01'), s('new-live', 't', true, '2026-06-01')]
    expect(sortSessions(items).map((x) => x.id)).toEqual(['new-live', 'old-live', 'new-dead'])
  })
})

describe('composer block reasons', () => {
  it('explains why sending is off', async () => {
    const { composerBlock } = await import('./CmuxChat')
    const live = s('a', 't', true, '1')
    expect(composerBlock({ session: live, runnerOnline: true })).toBeUndefined()
    expect(composerBlock({ session: live, runnerOnline: false })).toContain('오프라인')
    expect(composerBlock({ session: live, remote: { disabled: true } })).toContain('원격 제어가 꺼져')
    expect(composerBlock({ session: { ...live, status: 'needs_trust' } })).toContain('폴더 신뢰')
    expect(composerBlock({ session: { ...live, status: 'starting' } })).toContain('시작하는 중')
    expect(composerBlock({ session: s('b', 't', false, '1') })).toContain('끝나')
    expect(composerBlock({})).toContain('기다리는 중')
  })
})
