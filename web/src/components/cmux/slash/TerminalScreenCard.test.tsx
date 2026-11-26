import { act, fireEvent, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { MockApi } from '../../../api/mock/MockApi'
import { MOCK_CMUX_IDS } from '../../../api/mock/cmux'
import { mockPromptScreen, mockStatusScreen } from '../../../api/mock/slash'
import { renderWithApp } from '../../../test/render'
import { detectPanel } from './panel'
import { screenStore } from './screenStore'
import { AUTO_IDLE_MS, AUTO_REFRESH_MS, PanelNotice, TerminalScreenCard } from './TerminalScreenCard'

const SID = MOCK_CMUX_IDS.web
let api: MockApi

afterEach(() => {
  api?.dispose()
  screenStore.clear()
  vi.useRealTimers()
  vi.restoreAllMocks()
})

/** The mock panel is open (as after /status) and its screen is on the card. */
async function open() {
  api = new MockApi({ latency: 0, autoStart: false, speed: 100, stepUpActive: true })
  const r = await api.sendCmuxSlash(SID, '/status')
  screenStore.set(SID, { command: 'status', screen: r.screen!, at: r.screenAt! })
  renderWithApp(
    <>
      <TerminalScreenCard sessionId={SID} />
      <PanelNotice sessionId={SID} />
    </>,
    { api },
  )
  return api
}

describe('panel detection', () => {
  it('finds Claude Code panels and pickers, not the prompt or a busy Claude', () => {
    expect(detectPanel(mockStatusScreen('/x', SID, 0))).toBe(true)
    expect(detectPanel(mockStatusScreen('/x', SID, 1))).toBe(true)
    expect(detectPanel(' Select model\n ❯ 1. Default\n   2. Sonnet\n Enter to confirm · Esc to exit')).toBe(true)
    expect(detectPanel(' Some dialog\n\n  Esc')).toBe(true) // fallback: Esc near the bottom
    expect(detectPanel(mockPromptScreen())).toBe(false)
    expect(detectPanel('✻ Thinking… (12s · esc to interrupt)\n│ > │\n  ⏵⏵ accept edits on (shift+tab to cycle)')).toBe(false)
  })
})

describe('terminal screen card', () => {
  it('keypad keys go to the session and the card shows the new screen', async () => {
    const user = userEvent.setup()
    await open()
    const key = vi.spyOn(api, 'sendCmuxKey')
    expect(screen.getByTestId('keypad')).toBeInTheDocument()
    for (const k of ['left', 'right', 'up', 'down', 'tab', 'escape', 'enter']) {
      const b = screen.getByTestId(`key-${k}`)
      expect(b.className).toContain('min-h-11') // 44 px targets
    }
    await user.click(screen.getByTestId('key-left'))
    await waitFor(() => expect(screen.getByTestId('screen-text')).toHaveTextContent('[Usage]'))
    await user.click(screen.getByTestId('key-tab'))
    await waitFor(() => expect(screen.getByTestId('screen-text')).toHaveTextContent('[Status]'))
    expect(key.mock.calls.map((c) => c[1])).toEqual(['left', 'tab'])
  })

  it('Enter needs a second tap within 3 s', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime })
    await open()
    const key = vi.spyOn(api, 'sendCmuxKey')
    const enter = screen.getByTestId('key-enter')
    expect(enter).toHaveTextContent('Enter (선택)')
    await user.click(enter)
    expect(enter).toHaveTextContent('한 번 더 눌러 확정')
    expect(key).not.toHaveBeenCalled()
    await act(async () => void vi.advanceTimersByTime(3100))
    expect(enter).toHaveTextContent('Enter (선택)') // gone back
    await user.click(enter)
    await user.click(enter)
    await waitFor(() => expect(key).toHaveBeenCalledWith(SID, 'enter'))
    expect(key).toHaveBeenCalledTimes(1)
  })

  it('desktop: arrows, Esc and Enter while the card has focus', async () => {
    const user = userEvent.setup()
    await open()
    const key = vi.spyOn(api, 'sendCmuxKey')
    screen.getByTestId('screen-text').focus()
    await user.keyboard('{ArrowRight}')
    await waitFor(() => expect(key).toHaveBeenCalledWith(SID, 'right'))
    await waitFor(() => expect(screen.getByTestId('screen-text')).toHaveTextContent('[Config]'))
    screen.getByTestId('screen-text').focus()
    await user.keyboard('{Enter}')
    expect(screen.getByTestId('key-enter')).toHaveTextContent('한 번 더 눌러 확정')
    await user.keyboard('{Escape}')
    await waitFor(() => expect(key).toHaveBeenLastCalledWith(SID, 'escape'))
    // Keys outside the card do nothing.
    fireEvent.keyDown(document.body, { key: 'ArrowLeft' })
    expect(key).toHaveBeenCalledTimes(2)
  })

  it('auto-refreshes every 2 s while a panel is open; stops when it closes', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    await open()
    const read = vi.spyOn(api, 'readCmuxScreen')
    await act(async () => void (await vi.advanceTimersByTimeAsync(AUTO_REFRESH_MS + 50)))
    expect(read).toHaveBeenCalledTimes(1)
    await act(async () => void (await vi.advanceTimersByTimeAsync(AUTO_REFRESH_MS)))
    expect(read).toHaveBeenCalledTimes(2)
    await act(async () => void (await api.sendCmuxKey(SID, 'escape'))) // closed at the Mac
    await act(async () => void (await vi.advanceTimersByTimeAsync(AUTO_REFRESH_MS)))
    expect(screen.getByTestId('screen-card')).toHaveAttribute('data-panel', 'closed')
    const after = read.mock.calls.length
    await act(async () => void (await vi.advanceTimersByTimeAsync(AUTO_REFRESH_MS * 5)))
    expect(read).toHaveBeenCalledTimes(after)
  })

  it('auto refresh stops after 5 minutes without a key', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    await open()
    const read = vi.spyOn(api, 'readCmuxScreen')
    await act(async () => void (await vi.advanceTimersByTimeAsync(AUTO_IDLE_MS + AUTO_REFRESH_MS * 2)))
    const n = read.mock.calls.length
    expect(screen.getByTestId('panel-banner')).toHaveTextContent('자동 새로고침 멈춤')
    await act(async () => void (await vi.advanceTimersByTimeAsync(AUTO_REFRESH_MS * 5)))
    expect(read).toHaveBeenCalledTimes(n)
  })

  it('hiding with a panel open asks first; "그냥 숨기기" leaves the notice with a way back', async () => {
    const user = userEvent.setup()
    await open()
    const key = vi.spyOn(api, 'sendCmuxKey')
    await user.click(screen.getByRole('button', { name: '카드 숨기기' }))
    expect(screen.getByTestId('hide-ask')).toHaveTextContent('터미널 패널도 닫을까요?')
    await user.click(screen.getByTestId('hide-only'))
    expect(screen.queryByTestId('screen-card')).toBeNull()
    expect(key).not.toHaveBeenCalled()
    expect(screen.getByTestId('panel-notice')).toHaveTextContent('패널 열림 · 채팅 갱신 멈춤')
    await user.click(screen.getByTestId('panel-notice-show'))
    expect(screen.getByTestId('screen-card')).toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: '카드 숨기기' }))
    await user.click(screen.getByTestId('hide-close-panel'))
    await waitFor(() => expect(screen.queryByTestId('screen-card')).toBeNull())
    expect(key).toHaveBeenCalledWith(SID, 'escape')
    expect(screen.queryByTestId('panel-notice')).toBeNull()
  })

  it('the keypad can be turned on by hand when the screen does not look like a panel', async () => {
    const user = userEvent.setup()
    api = new MockApi({ latency: 0, autoStart: false, speed: 100, stepUpActive: true })
    screenStore.set(SID, { command: 'context', screen: 'Context usage ▓▓▓░░ 41%', at: new Date().toISOString() })
    renderWithApp(<TerminalScreenCard sessionId={SID} />, { api })
    expect(screen.queryByTestId('keypad')).toBeNull()
    await user.click(screen.getByTestId('keypad-toggle'))
    expect(screen.getByTestId('keypad')).toBeInTheDocument()
  })
})
