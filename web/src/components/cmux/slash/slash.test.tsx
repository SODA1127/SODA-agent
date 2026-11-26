import { act, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { MockApi } from '../../../api/mock/MockApi'
import { MOCK_CMUX_IDS } from '../../../api/mock/cmux'
import { MOCK_CATALOG } from '../../../api/mock/slash'
import type { SlashEntry } from '../../../api/types'
import { CmuxScreen } from '../../../screens/CmuxScreen'
import { forgetSeen, pendingStore } from '../../../state/pendingMessages'
import { renderWithApp } from '../../../test/render'
import { BLOCKED_SLASH, BUILTIN_SLASH } from './builtins'
import { screenStore } from './screenStore'
import { filterSlash, menuQuery, normalizeSlash, parseCommand } from './filter'

const E = (name: string, source: SlashEntry['source'] = 'user'): SlashEntry => ({ name, description: name, source })
const CAT = [E('clear', 'builtin'), E('compact', 'builtin'), E('context', 'builtin'), E('caveman'), E('superpowers:brainstorming', 'plugin'), E('cloudflare:build-agent', 'plugin')]
const names = (q: string) => filterSlash(CAT, q).map((e) => e.name)

describe('slash filter', () => {
  it('opens only while a name is typed at the start', () => {
    expect(menuQuery('/')).toBe('')
    expect(menuQuery('/com')).toBe('com')
    expect(menuQuery('/compact ')).toBeNull()
    expect(menuQuery('hi /com')).toBeNull()
    expect(menuQuery(' /com')).toBeNull()
    expect(menuQuery('/a\nb')).toBeNull()
    // `/` then spaces still opens it; so does the fullwidth slash of the Korean iOS keyboard.
    expect(menuQuery('/ ')).toBe('')
    expect(menuQuery('/  co')).toBe('co')
    expect(menuQuery('\uff0f')).toBe('')
    expect(menuQuery('\uff0fcom')).toBe('com')
  })

  it('normalizes a leading fullwidth slash only', () => {
    expect(normalizeSlash('\uff0fcompact a\uff0fb')).toBe('/compact a\uff0fb')
    expect(normalizeSlash('a\uff0fb')).toBe('a\uff0fb')
    expect(normalizeSlash('/x')).toBe('/x')
  })

  it('ranks prefix, then part prefix, then substring, then fuzzy', () => {
    expect(names('')).toEqual(CAT.map((e) => e.name))
    expect(names('c')).toEqual(['clear', 'compact', 'context', 'caveman', 'cloudflare:build-agent'])
    expect(names('co')).toEqual(['compact', 'context', 'cloudflare:build-agent']) // fuzzy last
    expect(names('brain')).toEqual(['superpowers:brainstorming'])
    expect(names('agent')).toEqual(['cloudflare:build-agent'])
    expect(names('cpt')).toEqual(['compact'])
    expect(names('ctx')).toEqual(['context'])
    expect(names('COMP')).toEqual(['compact'])
    expect(names('zzz')).toEqual([])
  })

  it('parses a known command and says why it cannot go', () => {
    expect(parseCommand('/compact', CAT)).toEqual({ entry: CAT[1], args: false })
    expect(parseCommand('/compact  keep plan ', CAT)).toEqual({ entry: CAT[1], args: true })
    expect(parseCommand('/compactx', CAT)).toBeUndefined()
    expect(parseCommand('/compact\nmore', CAT)).toBeUndefined()
    expect(parseCommand('/compact', undefined)).toBeUndefined()
    expect(parseCommand('/compact a\\nb', CAT)?.problem).toMatch(/\\/)
    expect(parseCommand('/compact \u0007', CAT)?.problem).toBeTruthy()
    expect(parseCommand('/compact ' + 'x'.repeat(2100), CAT)?.problem).toMatch('2 KiB')
  })
})

let api: MockApi
afterEach(() => {
  api?.dispose()
  pendingStore.clear()
  forgetSeen()
  window.__desktop = false
  screenStore.clear()
  vi.restoreAllMocks()
})

async function chat(opts: ConstructorParameters<typeof MockApi>[0] = {}) {
  api = new MockApi({ latency: 0, autoStart: false, speed: 100, stepUpActive: true, ...opts })
  renderWithApp(<CmuxScreen />, { api, route: `/cmux/${MOCK_CMUX_IDS.web}`, path: '/cmux/:sessionId' })
  const box = await screen.findByRole('textbox', { name: '메시지' })
  await screen.findAllByTestId('bubble-assistant') // stream open: the catalog came with it
  return box
}

const options = () => screen.queryAllByTestId('slash-option')

describe('slash menu in the composer', () => {
  it('opens on /, filters, and moves with the arrow keys; Enter inserts the name', async () => {
    const user = userEvent.setup()
    const box = await chat()
    await user.type(box, '/')
    expect(options()).toHaveLength(MOCK_CATALOG.length)
    expect(options()[0]).toHaveAttribute('aria-selected', 'true')
    expect(box).toHaveAttribute('aria-activedescendant', options()[0].id)
    await user.type(box, 'co')
    expect(options().map((o) => o.textContent)).toEqual([
      expect.stringContaining('/compact'),
      expect.stringContaining('/cost'),
      expect.stringContaining('/context'),
      expect.stringContaining('/config'),
      expect.stringContaining('/frontend:component'), // part prefix
      expect.stringContaining('/doctor'), // fuzzy
      expect.stringContaining('/cloudflare:build-agent'), // fuzzy
    ])
    expect(options()[0]).toHaveTextContent('내장')
    await user.keyboard('{ArrowDown}{ArrowDown}')
    expect(options()[2]).toHaveAttribute('aria-selected', 'true')
    await user.keyboard('{ArrowDown}{ArrowDown}{ArrowDown}{ArrowDown}{ArrowDown}') // wraps
    expect(options()[0]).toHaveAttribute('aria-selected', 'true')
    await user.keyboard('{ArrowUp}{ArrowUp}{ArrowUp}{Enter}')
    expect(box).toHaveValue('/frontend:component ')
    expect(screen.queryByTestId('slash-menu')).toBeNull()
    expect(screen.getByTestId('slash-hint')).toHaveTextContent('명령으로 실행')
  })

  it('Tab inserts, Esc closes, a tap chooses; source chips show', async () => {
    const user = userEvent.setup()
    const box = await chat()
    await user.type(box, '/brain')
    expect(options()).toHaveLength(1)
    expect(options()[0]).toHaveTextContent('플러그인')
    await user.keyboard('{Tab}')
    expect(box).toHaveValue('/superpowers:brainstorming ')
    await user.clear(box)
    await user.type(box, '/deploy')
    expect(options()[0]).toHaveTextContent('프로젝트')
    await user.keyboard('{Escape}')
    expect(screen.queryByTestId('slash-menu')).toBeNull()
    await user.type(box, '-')
    expect(screen.getByTestId('slash-menu')).toBeInTheDocument() // reopens on the next change
    await user.clear(box)
    await user.type(box, '/hu')
    expect(options()[0]).toHaveTextContent('사용자')
    await user.click(options()[0])
    expect(box).toHaveValue('/humanize-korean ')
    expect(box).toHaveFocus()
  })

  it('a known command goes through send_slash, not a message', async () => {
    const user = userEvent.setup()
    const box = await chat()
    const slash = vi.spyOn(api, 'sendCmuxSlash')
    const message = vi.spyOn(api, 'sendCmuxMessage')
    await user.type(box, '/compact keep the plan')
    await user.click(screen.getByTestId('composer-send'))
    await waitFor(() => expect(slash).toHaveBeenCalledWith(MOCK_CMUX_IDS.web, '/compact keep the plan'))
    expect(message).not.toHaveBeenCalled()
    expect(box).toHaveValue('')
    await waitFor(() => expect(screen.getByTestId('slash-status')).toHaveAttribute('data-status', 'sent'))
    expect(screen.queryByTestId('bubble-pending')).toBeNull()
  })

  it('busy shows the message and a retry', async () => {
    const user = userEvent.setup()
    const box = await chat({ cmuxSlashBusy: 1 })
    await user.type(box, '/cost')
    await user.keyboard('{Escape}{Control>}{Enter}{/Control}')
    const status = await screen.findByTestId('slash-status')
    await waitFor(() => expect(status).toHaveAttribute('data-status', 'busy'))
    expect(status).toHaveTextContent('입력창에 쓰던 글이나 열린 창이 있어요. Mac에서 정리한 뒤 다시 보내 주세요.')
    await user.click(screen.getByTestId('slash-retry'))
    await waitFor(() => expect(screen.getByTestId('slash-status')).toHaveAttribute('data-status', 'sent'))
  })

  it('an unknown /word is sent as a message only after a confirm', async () => {
    const user = userEvent.setup()
    const box = await chat()
    const message = vi.spyOn(api, 'sendCmuxMessage')
    const confirm = vi.spyOn(window, 'confirm').mockReturnValueOnce(false).mockReturnValueOnce(true)
    await user.type(box, '/tmp 폴더 지워도 돼?')
    expect(screen.queryByTestId('slash-hint')).toBeNull()
    await user.click(screen.getByTestId('composer-send'))
    expect(confirm).toHaveBeenCalledTimes(1)
    expect(message).not.toHaveBeenCalled()
    expect(box).toHaveValue('/tmp 폴더 지워도 돼?')
    await user.click(screen.getByTestId('composer-send'))
    await waitFor(() => expect(message).toHaveBeenCalledWith(MOCK_CMUX_IDS.web, '/tmp 폴더 지워도 돼?'))
  })

  it('built-ins: /status and friends are there, session-ending ones are not', () => {
    const names = BUILTIN_SLASH.map((e) => e.name)
    for (const n of ['status', 'cost', 'context', 'model', 'mcp', 'agents', 'permissions', 'memory', 'config', 'doctor', 'usage', 'hooks', 'ide', 'login']) {
      expect(names).toContain(n)
    }
    for (const n of BLOCKED_SLASH) expect(names).not.toContain(n)
    expect(BUILTIN_SLASH.find((e) => e.name === 'status')?.interactive).toBe(true)
    expect(MOCK_CATALOG.some((e) => BLOCKED_SLASH.has(e.name))).toBe(false)
  })

  it('a fullwidth slash opens the menu and becomes /', async () => {
    const user = userEvent.setup()
    const box = await chat()
    await user.type(box, '\uff0fcomp')
    expect(box).toHaveValue('/comp')
    expect(options()[0]).toHaveTextContent('/compact')
  })

  it('without a catalog: built-ins at once, "불러오는 중", one request, then the full list', async () => {
    const user = userEvent.setup()
    api = new MockApi({ latency: 0, autoStart: false, speed: 100, stepUpActive: true, cmuxNoCatalog: true })
    const ask = vi.spyOn(api, 'requestCmuxCatalog')
    renderWithApp(<CmuxScreen />, { api, route: `/cmux/${MOCK_CMUX_IDS.web}`, path: '/cmux/:sessionId' })
    const box = await screen.findByRole('textbox', { name: '메시지' })
    await screen.findAllByTestId('bubble-assistant')
    await user.type(box, '/')
    expect(options()).toHaveLength(BUILTIN_SLASH.length)
    expect(screen.getByTestId('slash-loading')).toHaveTextContent('명령 목록 불러오는 중…')
    expect(ask).toHaveBeenCalledTimes(1)
    await waitFor(() => expect(options()).toHaveLength(MOCK_CATALOG.length))
    expect(screen.queryByTestId('slash-loading')).toBeNull()
    await user.type(box, 'c{Backspace}')
    expect(ask).toHaveBeenCalledTimes(1)
  })

  it('a built-in runs as a command even before the catalog arrives', async () => {
    const user = userEvent.setup()
    api = new MockApi({ latency: 0, autoStart: false, speed: 100, stepUpActive: true, cmuxNoCatalog: true })
    vi.spyOn(api, 'requestCmuxCatalog').mockReturnValue(false)
    renderWithApp(<CmuxScreen />, { api, route: `/cmux/${MOCK_CMUX_IDS.web}`, path: '/cmux/:sessionId' })
    const box = await screen.findByRole('textbox', { name: '메시지' })
    await user.type(box, '/clear')
    await user.keyboard('{Escape}')
    expect(screen.getByTestId('slash-hint')).toHaveTextContent('명령으로 실행')
  })

  it('/status shows the terminal screen card with the keypad; Esc closes the panel', async () => {
    const user = userEvent.setup()
    const box = await chat()
    const key = vi.spyOn(api, 'sendCmuxKey')
    await user.type(box, '/status')
    await user.keyboard('{Escape}{Control>}{Enter}{/Control}')
    const card = await screen.findByTestId('screen-card')
    expect(card).toHaveTextContent('/status')
    expect(card).toHaveAttribute('data-panel', 'open')
    expect(screen.getByTestId('panel-banner')).toHaveTextContent('패널 열림 · 채팅 갱신 멈춤')
    expect(screen.getByTestId('panel-notice')).toHaveTextContent('패널 열림 · 채팅 갱신 멈춤') // above the composer
    expect(screen.getByTestId('screen-text')).toHaveTextContent('[Status]')
    expect(screen.queryByTestId('bubble-pending')).toBeNull() // not a chat message
    await user.click(screen.getByTestId('key-right'))
    await waitFor(() => expect(screen.getByTestId('screen-text')).toHaveTextContent('[Config]'))
    await user.click(screen.getByTestId('screen-expand'))
    expect(screen.getByTestId('screen-viewer')).toHaveTextContent('Theme')
    await user.keyboard('{Escape}') // closes the viewer only
    expect(screen.queryByTestId('screen-viewer')).toBeNull()
    expect(key).toHaveBeenCalledTimes(1)
    await user.click(screen.getByTestId('key-escape'))
    await waitFor(() => expect(screen.getByTestId('screen-text')).toHaveTextContent('? for shortcuts'))
    expect(key).toHaveBeenLastCalledWith(MOCK_CMUX_IDS.web, 'escape')
    expect(screen.getByTestId('screen-card')).toHaveAttribute('data-panel', 'closed')
    expect(screen.queryByTestId('panel-banner')).toBeNull()
    expect(screen.queryByTestId('panel-notice')).toBeNull()
    expect(screen.queryByTestId('keypad')).toBeNull()
    await user.click(screen.getByRole('button', { name: '카드 숨기기' })) // no panel: hides at once
    expect(screen.queryByTestId('screen-card')).toBeNull()
  })

  it('a non-interactive command leaves no card', async () => {
    const user = userEvent.setup()
    const box = await chat()
    await user.type(box, '/compact')
    await user.keyboard('{Escape}{Control>}{Enter}{/Control}')
    await waitFor(() => expect(screen.getByTestId('slash-status')).toHaveAttribute('data-status', 'sent'))
    expect(screen.queryByTestId('screen-card')).toBeNull()
  })

  it('a command cannot carry attachments', async () => {
    const user = userEvent.setup()
    const box = await chat()
    await user.upload(screen.getByTestId('attach-input'), [new File([new Uint8Array(64)], 'a.png', { type: 'image/png' })])
    await user.type(box, '/compact')
    await user.keyboard('{Escape}')
    expect(screen.getByTestId('slash-hint')).toHaveTextContent('명령에는 첨부를 붙일 수 없어요')
    expect(screen.getByTestId('composer-send')).toBeDisabled()
    await user.click(screen.getByTestId('attach-remove'))
    expect(screen.getByTestId('slash-hint')).toHaveTextContent('명령으로 실행')
    expect(screen.getByTestId('composer-send')).toBeEnabled()
  })

  it('a command with a backslash cannot be sent', async () => {
    const user = userEvent.setup()
    const box = await chat()
    await act(async () => {
      await user.type(box, '/compact a\\b')
    })
    expect(screen.getByTestId('slash-hint')).toHaveTextContent('\\ 를 쓸 수 없어요')
    expect(screen.getByTestId('composer-send')).toBeDisabled()
  })
})
