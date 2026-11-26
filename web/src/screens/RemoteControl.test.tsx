import { screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it } from 'vitest'
import { MockApi } from '../api/mock/MockApi'
import { MOCK_BAD_CODE, MOCK_CMUX_IDS, MOCK_ROOT } from '../api/mock/cmux'
import { PermissionSheet } from '../components/permission/PermissionSheet'
import { usePermissions } from '../components/permission/PermissionContext'
import { forgetSeen, pendingStore } from '../state/pendingMessages'
import { applyLive } from '../state/useCmuxLive'
import { renderWithApp } from '../test/render'
import { CmuxScreen } from './CmuxScreen'
import { NewCmuxSessionScreen } from './NewCmuxSessionScreen'
import { NewProjectScreen } from './NewProjectScreen'
import { ProjectsScreen } from './ProjectsScreen'
import { SettingsScreen } from './SettingsScreen'

let api: MockApi
afterEach(() => {
  api?.dispose()
  pendingStore.clear()
  forgetSeen()
  window.__desktop = false
})

const chat = (opts: ConstructorParameters<typeof MockApi>[0] = {}) => {
  api = new MockApi({ latency: 0, autoStart: false, speed: 100, ...opts })
  return renderWithApp(<CmuxScreen />, { api, route: `/cmux/${MOCK_CMUX_IDS.web}`, path: '/cmux/:sessionId' })
}

describe('composer', () => {
  it('asks for the TOTP code, then sends and clears', async () => {
    const user = userEvent.setup()
    chat()
    const box = await screen.findByRole('textbox', { name: '메시지' })
    await user.type(box, '테두리 색을 하나 더 진하게{Enter}부탁해')
    expect(box).toHaveValue('테두리 색을 하나 더 진하게\n부탁해') // Enter is a newline
    await user.keyboard('{Control>}{Enter}{/Control}')
    const code = await screen.findByLabelText('인증 코드')
    expect(code).toHaveAttribute('inputmode', 'numeric')
    expect(code).toHaveAttribute('autocomplete', 'one-time-code')
    await user.type(code, MOCK_BAD_CODE)
    expect(await screen.findByRole('alert')).toHaveTextContent('맞지 않습니다')
    await user.type(code, '135790') // six digits submit by themselves
    await waitFor(() => expect(screen.queryByTestId('stepup-modal')).toBeNull())
    await waitFor(() => expect(box).toHaveValue(''))
    // The optimistic bubble turns into the transcript message (same cmux id): no duplicate.
    await waitFor(() => expect(screen.getAllByTestId('bubble-user').at(-1)).toHaveTextContent('부탁해'))
    expect(screen.getAllByTestId('cmux-via').at(-1)).toHaveTextContent('콘솔에서 보냄')
    await waitFor(() => expect(screen.queryByTestId('bubble-pending')).toBeNull())
    expect(screen.getAllByText(/부탁해/)).toHaveLength(1)
  })

  it('shows the bubble at once: 보내는 중 → 전달됨 → reconciled', async () => {
    const user = userEvent.setup()
    api = new MockApi({ latency: 30, autoStart: false, speed: 1, stepUpActive: true })
    renderWithApp(<CmuxScreen />, { api, route: `/cmux/${MOCK_CMUX_IDS.web}`, path: '/cmux/:sessionId' })
    const box = await screen.findByRole('textbox', { name: '메시지' })
    await screen.findAllByTestId('bubble-assistant')
    await user.type(box, '지금 상태 알려줘')
    await user.click(screen.getByTestId('composer-send'))
    const bubble = screen.getByTestId('bubble-pending')
    expect(bubble).toHaveAttribute('data-status', 'sending')
    expect(within(bubble).getByTestId('pending-status')).toHaveTextContent('보내는 중')
    expect(box).toHaveValue('')
    await waitFor(() => expect(screen.getByTestId('bubble-pending')).toHaveAttribute('data-status', 'delivered'))
    expect(screen.getByTestId('pending-status')).toHaveTextContent('전달됨')
    await waitFor(() => expect(screen.queryByTestId('bubble-pending')).toBeNull(), { timeout: 3000 })
    expect(screen.getAllByTestId('bubble-user').at(-1)).toHaveTextContent('지금 상태 알려줘')
    expect(screen.getAllByText('지금 상태 알려줘')).toHaveLength(1)
  })

  it('transcript line before the send result: one bubble, no stuck 전달 대기', async () => {
    const user = userEvent.setup()
    api = new MockApi({ latency: 0, autoStart: false, speed: 2, stepUpActive: true, cmuxEventFirst: true })
    renderWithApp(<CmuxScreen />, { api, route: `/cmux/${MOCK_CMUX_IDS.web}`, path: '/cmux/:sessionId' })
    const box = await screen.findByRole('textbox', { name: '메시지' })
    await screen.findAllByTestId('bubble-assistant')
    await user.type(box, '순서가 뒤집혀도')
    await user.click(screen.getByTestId('composer-send'))
    // The transcript bubble is already there while the send is still in flight.
    await waitFor(() => expect(screen.getAllByTestId('cmux-via').at(-1)?.closest('[data-testid="bubble-user"]')).toHaveTextContent('순서가 뒤집혀도'))
    expect(screen.getByTestId('bubble-pending')).toHaveAttribute('data-status', 'sending')
    // The result (with the same id) arrives later: the optimistic bubble goes away.
    await waitFor(() => expect(screen.queryByTestId('bubble-pending')).toBeNull())
    expect(screen.getAllByText('순서가 뒤집혀도')).toHaveLength(1)
  })

  it('✕ on a failed bubble removes it at once; 되돌리기 brings it back; the toast leaves after 4 s', async () => {
    const user = userEvent.setup()
    chat({ cmuxSendFailures: 1, stepUpActive: true })
    const box = await screen.findByRole('textbox', { name: '메시지' })
    await user.type(box, '지울 메시지')
    await user.click(screen.getByTestId('composer-send'))
    await waitFor(() => expect(screen.getByTestId('bubble-pending')).toHaveAttribute('data-status', 'failed'))
    expect(screen.getByTestId('pending-retry')).toBeInTheDocument() // retry stays
    const x = screen.getByRole('button', { name: '실패한 메시지 지우기' })
    await user.click(x)
    expect(screen.queryByTestId('bubble-pending')).toBeNull()
    expect(pendingStore.get(MOCK_CMUX_IDS.web)).toEqual([])
    await user.click(screen.getByTestId('undo-dismiss'))
    expect(screen.getByTestId('bubble-pending')).toHaveAttribute('data-status', 'failed')
    expect(screen.queryByTestId('undo-toast')).toBeNull()
    // Dismiss again and let the toast time out: it stays gone.
    await user.click(screen.getByRole('button', { name: '실패한 메시지 지우기' }))
    expect(screen.getByTestId('undo-toast')).toBeInTheDocument()
    await waitFor(() => expect(screen.queryByTestId('undo-toast')).toBeNull(), { timeout: 6000 })
    expect(screen.queryByTestId('bubble-pending')).toBeNull()
  })

  it('a 전달 대기 bubble older than 10 min can be hidden locally; a fresh one cannot', async () => {
    const user = userEvent.setup()
    const old = pendingStore.add(MOCK_CMUX_IDS.web, '오래 기다리는 메시지')
    pendingStore.update(MOCK_CMUX_IDS.web, old.localId, { status: 'queued', messageId: 'never', createdAt: Date.now() - 11 * 60_000 })
    const fresh = pendingStore.add(MOCK_CMUX_IDS.web, '방금 보낸 메시지')
    pendingStore.update(MOCK_CMUX_IDS.web, fresh.localId, { status: 'queued', messageId: 'never-2' })
    chat()
    await waitFor(() => expect(screen.getAllByTestId('bubble-pending')).toHaveLength(2))
    const [first, second] = screen.getAllByTestId('bubble-pending')
    expect(within(second).queryByTestId('pending-hide')).toBeNull()
    expect(within(first).getByTestId('pending-hide')).toHaveTextContent('목록에서 지우기')
    expect(within(first).getByTestId('pending-hide')).toHaveTextContent('이 기기에서만')
    expect(within(first).queryByRole('button', { name: '실패한 메시지 지우기' })).toBeNull()
    await user.click(within(first).getByTestId('pending-hide'))
    expect(screen.getAllByTestId('bubble-pending')).toHaveLength(1)
    expect(screen.getByTestId('bubble-pending')).toHaveTextContent('방금 보낸 메시지')
  })

  it('a failed send shows 전송 실패 and retry sends it again (with step-up)', async () => {
    const user = userEvent.setup()
    chat({ cmuxSendFailures: 1 })
    const box = await screen.findByRole('textbox', { name: '메시지' })
    await user.type(box, '다시 보낼 메시지')
    await user.click(screen.getByTestId('composer-send'))
    await user.type(await screen.findByLabelText('인증 코드'), '135790')
    await waitFor(() => expect(screen.getByTestId('bubble-pending')).toHaveAttribute('data-status', 'failed'))
    expect(screen.getByTestId('pending-status')).toHaveTextContent('전송 실패')
    expect(box).toHaveValue('')
    await api.lockStepUp() // retry asks for the code again
    await user.click(screen.getByTestId('pending-retry'))
    await user.type(await screen.findByLabelText('인증 코드'), '246802')
    await waitFor(() => expect(screen.queryByTestId('bubble-pending')).toBeNull())
    expect(screen.getAllByTestId('bubble-user').at(-1)).toHaveTextContent('다시 보낼 메시지')
  })

  it('cancelling the code modal keeps the text and shows no error', async () => {
    const user = userEvent.setup()
    chat()
    const box = await screen.findByRole('textbox', { name: '메시지' })
    await user.type(box, '안녕')
    await user.click(screen.getByTestId('composer-send'))
    await user.click(await screen.findByRole('button', { name: '취소' }))
    expect(box).toHaveValue('안녕')
    expect(screen.queryByRole('alert')).toBeNull()
  })

  it('with step-up already done it sends right away', async () => {
    const user = userEvent.setup()
    chat({ stepUpActive: true })
    const box = await screen.findByRole('textbox', { name: '메시지' })
    await user.type(box, '바로')
    await user.click(screen.getByTestId('composer-send'))
    await waitFor(() => expect(box).toHaveValue(''))
    expect(screen.queryByTestId('stepup-modal')).toBeNull()
  })

  it('is off when remote control is disabled on the Mac', async () => {
    chat({ remoteDisabled: true })
    await waitFor(() => expect(screen.getByTestId('view-only')).toHaveTextContent('원격 제어가 꺼져'))
  })
})

describe('composer attachments', () => {
  const png = (name = 'shot.png', size = 2000) => new File([new Uint8Array(size).fill(7)], name, { type: 'image/png' })
  const mp4 = () => new File([new Uint8Array(3000)], 'clip.mp4', { type: 'video/mp4' })

  it('picks files as thumbnails, refuses other types, removes one', async () => {
    const user = userEvent.setup({ applyAccept: false })
    chat({ stepUpActive: true })
    await screen.findByRole('textbox', { name: '메시지' })
    const input = screen.getByTestId('attach-input') as HTMLInputElement
    expect(input).toHaveAttribute('accept', 'image/*,video/*')
    expect(input.multiple).toBe(true)
    await user.upload(input, [png(), mp4()])
    expect(screen.getAllByTestId('attach-tile')).toHaveLength(2)
    expect(screen.getByTestId('attach-tiles').querySelector('video')).not.toBeNull()
    await user.upload(input, [new File(['#!/bin/sh'], 'run.sh', { type: 'text/x-sh' })])
    expect(screen.getByTestId('composer-note')).toHaveTextContent('만 됩니다')
    await user.click(screen.getAllByTestId('attach-remove')[0])
    expect(screen.getAllByTestId('attach-tile')).toHaveLength(1)
    // Attachments alone can be sent (no text).
    expect(screen.getByTestId('composer-send')).toBeEnabled()
  })

  it('uploads with progress, then the message carries the files and shows their thumbnails', async () => {
    const user = userEvent.setup()
    chat({ stepUpActive: true, speed: 20 })
    const box = await screen.findByRole('textbox', { name: '메시지' })
    await user.upload(screen.getByTestId('attach-input'), [png('big.png', 1_300_000)])
    await user.type(box, '이 화면 봐줘')
    await user.click(screen.getByTestId('composer-send'))
    await waitFor(() => expect(screen.getByTestId('attach-tile')).toHaveAttribute('data-state', 'uploading'))
    expect(screen.getByTestId('attach-cancel')).toBeInTheDocument()
    expect(screen.getByRole('progressbar', { name: /big.png 올리는 중/ })).toBeInTheDocument()
    await waitFor(() => expect(screen.queryByTestId('attach-tile')).toBeNull(), { timeout: 5000 })
    expect(box).toHaveValue('')
    // The transcript bubble: text, then the local thumbnail (no raw "첨부:" block on screen).
    await waitFor(() => expect(screen.queryByTestId('bubble-pending')).toBeNull(), { timeout: 5000 })
    const bubble = screen.getAllByTestId('bubble-user').at(-1)!
    expect(bubble).toHaveTextContent('이 화면 봐줘')
    expect(bubble).not.toHaveTextContent('첨부:')
    expect(within(bubble).getByTestId('media-thumb')).toBeInTheDocument()
    await user.click(within(bubble).getByTestId('media-thumb'))
    expect(screen.getByTestId('media-viewer')).toBeInTheDocument()
    await user.click(screen.getByTestId('media-close'))
    expect(screen.queryByTestId('media-viewer')).toBeNull()
  })

  it('a failed upload marks the tile, keeps the text, and sending again works', async () => {
    const user = userEvent.setup()
    chat({ stepUpActive: true, speed: 50, cmuxAttachFailures: 1 })
    const box = await screen.findByRole('textbox', { name: '메시지' })
    await user.upload(screen.getByTestId('attach-input'), [png('big.png', 1_300_000)])
    await user.type(box, '다시')
    await user.click(screen.getByTestId('composer-send'))
    await waitFor(() => expect(screen.getByTestId('attach-tile')).toHaveAttribute('data-state', 'failed'))
    expect(screen.getByTestId('composer-note')).toHaveTextContent('업로드 실패')
    expect(box).toHaveValue('다시')
    await user.click(screen.getByTestId('composer-send'))
    await waitFor(() => expect(screen.queryByTestId('attach-tile')).toBeNull(), { timeout: 5000 })
    expect(box).toHaveValue('')
  })

  it('cancel stops the upload and sends nothing', async () => {
    const user = userEvent.setup()
    chat({ stepUpActive: true, speed: 1 })
    const box = await screen.findByRole('textbox', { name: '메시지' })
    await user.upload(screen.getByTestId('attach-input'), [png('big.png', 2_000_000)])
    await user.type(box, '취소할 것')
    await user.click(screen.getByTestId('composer-send'))
    await user.click(await screen.findByTestId('attach-cancel'))
    await waitFor(() => expect(screen.getByTestId('attach-tile')).toHaveAttribute('data-state', 'ready'))
    expect(box).toHaveValue('취소할 것')
    expect(screen.queryByTestId('bubble-pending')).toBeNull()
  })
})

function Sheet() {
  const { setSheetOpen } = usePermissions()
  return (
    <>
      <button onClick={() => setSheetOpen(true)}>open</button>
      <PermissionSheet />
    </>
  )
}

describe('cmux permission ask', () => {
  it('shows session title, cwd and the full input, and allow closes it', async () => {
    const user = userEvent.setup()
    api = new MockApi({ latency: 0, autoStart: false, cmuxAsk: true, stepUpActive: true })
    renderWithApp(<Sheet />, { api })
    await user.click(await screen.findByRole('button', { name: 'open' }))
    const panel = await screen.findByTestId('permission-panel')
    expect(within(panel).getByTestId('ask-source')).toHaveTextContent('soda-agent 하네스 (block/buzz 참고)')
    expect(within(panel).getByTestId('ask-source')).toHaveTextContent('/Users/me/projects/SODA-agent')
    expect(within(panel).getByTestId('ask-input').textContent).toContain('npx playwright install chromium')
    expect(within(panel).getByTestId('ask-input').textContent).toContain('# Playwright와 Chromium 설치')
    await user.click(within(panel).getByRole('button', { name: '승인' }))
    await waitFor(() => expect(screen.queryByTestId('permission-panel')).toBeNull())
  })
})

describe('new session', () => {
  it('starts a session in the picked project and opens its chat', async () => {
    const user = userEvent.setup()
    api = new MockApi({ latency: 0, autoStart: false, stepUpActive: true, speed: 100 })
    renderWithApp(<NewCmuxSessionScreen />, { api, route: `/cmux/new?project=${encodeURIComponent(`${MOCK_ROOT}/users-api`)}`, path: '/cmux/new' })
    const select = await screen.findByLabelText('프로젝트')
    await waitFor(() => expect(select).toHaveValue(`${MOCK_ROOT}/users-api`))
    await user.type(screen.getByLabelText('프롬프트'), '정렬 테스트를 고쳐줘')
    await user.type(screen.getByLabelText('이름 (선택)'), '정렬 수정')
    await user.click(screen.getByRole('button', { name: '세션 시작' }))
    expect(await screen.findByTestId('elsewhere')).toBeInTheDocument() // navigated to /cmux/:id
    const list = await api.listCmuxSessions()
    expect(list.items.find((s) => s.title === '정렬 수정')).toMatchObject({ cwd: `${MOCK_ROOT}/users-api`, pidExists: true })
  })
})

describe('new project', () => {
  it('checks the name and creates the repo with a first session', async () => {
    const user = userEvent.setup()
    api = new MockApi({ latency: 0, autoStart: false, stepUpActive: true, speed: 100 })
    renderWithApp(<NewProjectScreen />, { api, route: '/projects/new', path: '/projects/new' })
    const name = await screen.findByLabelText('이름')
    expect(await screen.findByText(`${MOCK_ROOT}/<이름>`)).toBeInTheDocument() // the runner's first root
    await user.type(name, 'Bad_Name')
    expect(screen.getByText(/소문자·숫자로 시작/)).toBeInTheDocument()
    await user.clear(name)
    await user.type(name, 'briefing-web')
    expect(await screen.findByText('같은 이름의 프로젝트가 있습니다.')).toBeInTheDocument()
    await user.clear(name)
    await user.type(name, 'todo-app')
    const submit = screen.getByRole('button', { name: '만들고 세션 시작' })
    expect(submit).toBeDisabled() // the first prompt is required while the toggle is on
    await user.click(screen.getByTestId('start-now'))
    expect(screen.getByTestId('start-now')).toHaveAttribute('aria-checked', 'false')
    expect(screen.queryByLabelText('첫 프롬프트')).toBeNull()
    await user.click(screen.getByTestId('start-now'))
    await user.type(screen.getByLabelText('첫 프롬프트'), '할 일 앱 뼈대')
    await user.click(screen.getByRole('button', { name: '만들고 세션 시작' }))
    expect(await screen.findByTestId('elsewhere')).toBeInTheDocument()
    const repos = await api.listRepoProjects()
    expect(repos.items[0]).toMatchObject({ name: 'todo-app', path: `${MOCK_ROOT}/todo-app` })
    expect(repos.items[0].sessions).toHaveLength(1)
  })
})

describe('projects tab', () => {
  it('lists the real projects with live sessions and a start button', async () => {
    api = new MockApi({ latency: 0, autoStart: false })
    renderWithApp(<ProjectsScreen />, { api, route: '/', path: '/' })
    const cards = await screen.findAllByTestId('project-card')
    expect(cards).toHaveLength(5)
    expect(cards[0]).toHaveTextContent('SODA-agent')
    expect(within(cards[0]).getByTestId('project-sessions')).toHaveTextContent('soda-agent 하네스')
    expect(within(cards[0]).getByTestId('start-session')).toHaveAttribute('href', `/cmux/new?project=${encodeURIComponent(`${MOCK_ROOT}/SODA-agent`)}`)
    expect(screen.getByTestId('new-project-link')).toHaveAttribute('href', '/projects/new')
  })

  it('project detail shows its sessions and the mocked sprints of the same name', async () => {
    api = new MockApi({ latency: 0, autoStart: false })
    renderWithApp(<ProjectsScreen />, { api, route: '/projects/briefing-web', path: '/projects/:projectId' })
    expect(await screen.findByTestId('project-detail')).toHaveTextContent(`${MOCK_ROOT}/briefing-web`)
    expect(await screen.findAllByTestId('cmux-row')).toHaveLength(1)
    expect((await screen.findAllByTestId('sprint-row')).length).toBeGreaterThan(0)
    expect(screen.getByTestId('detail-start-session')).toHaveTextContent('세션 시작')
  })
})

describe('settings', () => {
  it('shows remote control, step-up time left and locks', async () => {
    const user = userEvent.setup()
    api = new MockApi({ latency: 0, autoStart: false, stepUpActive: true })
    renderWithApp(<SettingsScreen />, { api })
    const section = await screen.findByTestId('remote-settings')
    await waitFor(() => expect(within(section).getByTestId('remote-state')).toHaveTextContent('켜짐'))
    await waitFor(() => expect(within(section).getByTestId('stepup-left')).toHaveTextContent(/5[89]:\d\d/))
    await user.click(within(section).getByRole('button', { name: '지금 잠금' }))
    await waitFor(() => expect(within(section).getByTestId('stepup-left')).toHaveTextContent('잠김'))
    expect(within(section).getByRole('button', { name: '지금 잠금' })).toBeDisabled()
  })

  it('reports remote.disabled from the runner', async () => {
    api = new MockApi({ latency: 0, autoStart: false, remoteDisabled: true })
    renderWithApp(<SettingsScreen />, { api })
    await waitFor(() => expect(screen.getByTestId('remote-state')).toHaveTextContent('꺼짐'))
  })
})

describe('live reducer', () => {
  const ask = (askId: string, ts: string) => ({ askId, sessionId: 's', cwd: '/', tool: 'Bash', input: 'ls', reason: '', ts })
  it('replaces on asks, adds once, removes on close', () => {
    let s = applyLive({ asks: [], status: 'open' }, { type: 'asks', items: [ask('b', '2'), ask('a', '1')] })
    expect(s.asks.map((a) => a.askId)).toEqual(['a', 'b'])
    s = applyLive(s, { type: 'ask', ask: ask('a', '1') })
    expect(s.asks).toHaveLength(2)
    s = applyLive(s, { type: 'ask_closed', askId: 'a', by: 'console' })
    s = applyLive(s, { type: 'runner', online: false, remote: { disabled: true } })
    expect(s).toMatchObject({ asks: [{ askId: 'b' }], runnerOnline: false, remote: { disabled: true } })
  })
})

describe('folder trust', () => {
  const trustChat = (opts: ConstructorParameters<typeof MockApi>[0] = {}) => {
    api = new MockApi({ latency: 0, autoStart: false, speed: 100, cmuxTrust: true, ...opts })
    return renderWithApp(<CmuxScreen />, { api, route: `/cmux/${MOCK_CMUX_IDS.trust}`, path: '/cmux/:sessionId' })
  }

  it('shows the folder and, after the step-up, trusts it and the first prompt runs', async () => {
    const user = userEvent.setup()
    trustChat()
    const card = await screen.findByTestId('trust-card')
    expect(within(card).getByTestId('trust-path')).toHaveTextContent(`${MOCK_ROOT}/schedule-bot`)
    expect(card).toHaveTextContent('읽고, 고치고, 실행할 수 있습니다')
    expect(screen.getByTestId('view-only')).toHaveTextContent('신뢰해야')
    await user.click(within(card).getByTestId('trust-accept'))
    await user.type(await screen.findByLabelText('인증 코드'), '135791')
    await waitFor(() => expect(screen.queryByTestId('trust-card')).toBeNull())
    expect(await screen.findByTestId('bubble-user')).toHaveTextContent('사용자 시간대로')
  })

  it('close removes the workspace and goes back to the list', async () => {
    const user = userEvent.setup()
    trustChat({ stepUpActive: true })
    await user.click(await screen.findByTestId('trust-close'))
    expect(await screen.findByTestId('elsewhere')).toBeInTheDocument()
    expect((await api.listCmuxSessions()).items.some((s) => s.id === MOCK_CMUX_IDS.trust)).toBe(false)
  })

  it('only console-created sessions can be trusted or closed', async () => {
    api = new MockApi({ latency: 0, autoStart: false, stepUpActive: true, cmuxTrust: true })
    await expect(api.trustCmuxFolder(MOCK_CMUX_IDS.web)).rejects.toMatchObject({ code: 'not_runner_session' })
    await expect(api.closeCmuxSession(MOCK_CMUX_IDS.web)).rejects.toMatchObject({ code: 'not_runner_session' })
    await api.lockStepUp()
    await expect(api.trustCmuxFolder(MOCK_CMUX_IDS.trust)).rejects.toMatchObject({ code: 'stepup_required' })
  })

  it('a new project starts behind the trust prompt', async () => {
    api = new MockApi({ latency: 0, autoStart: false, stepUpActive: true })
    const p = await api.createProject({ name: 'fresh-app', initPrompt: '뼈대' })
    const s = (await api.listCmuxSessions()).items.find((x) => x.id === p.session?.sessionId)
    expect(s?.status).toBe('needs_trust')
  })
})
