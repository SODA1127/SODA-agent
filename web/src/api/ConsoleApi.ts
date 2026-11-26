import type {
  CmuxLiveMessage,
  CmuxMediaBlob,
  FetchMediaOptions,
  CmuxSessionList,
  CmuxWorkspaceList,
  CreateCmuxSessionInput,
  CreatedCmuxSession,
  CreatedProject,
  CreateProjectInput,
  RepoProjectList,
  StepUpState,
  CmuxStreamMessage,
  ConnectionStatus,
  CreateSprintInput,
  Decision,
  DiffFile,
  Project,
  Skill,
  SprintDetail,
  SprintEvent,
  SprintSummary,
  SentCmuxMessage,
  SentCmuxSlash,
  CmuxScreen,
  SessionKey,
  AttachmentBegin,
  AttachmentStored,
} from './types'

export type EventCallback = (event: SprintEvent) => void
export type CmuxCallback = (message: CmuxStreamMessage) => void
export type CmuxLiveCallback = (message: CmuxLiveMessage) => void
/** Connection state of one stream. `closed` means the caller should reconnect. */
export type StatusCallback = (status: ConnectionStatus) => void

/**
 * Everything the console needs from the backend.
 * HTTP mapping (HttpApi):
 *   GET  /api/projects                 listProjects
 *   GET  /api/skills                   listSkills
 *   GET  /api/projects/:id/sprints     listSprints
 *   GET  /api/sprints/:id              getSprint
 *   GET  /api/sprints/:id/diff         getDiff
 *   POST /api/sprints                  createSprint
 *   POST /api/sprints/:id/cancel       cancelSprint
 *   POST /api/permissions/:askId       decidePermission
 *   WS   /api/sprints/:id/events?since subscribe
 *   GET  /api/cmux/sessions            listCmuxSessions
 *   GET  /api/cmux/workspaces          listCmuxWorkspaces
 *   WS   /api/cmux/sessions/:id/stream?since  subscribeCmux
 *        (the same socket carries fetch_media → media_* frames: fetchCmuxMedia)
 * Remote control (Mac runner; writes need the TOTP step-up, else 401 `stepup_required`):
 *   GET  /api/projects                 listRepoProjects   (the real git repos; sprint projects stay mocked)
 *   POST /api/projects                 createProject
 *   POST /api/cmux/sessions            createCmuxSession
 *   POST /api/cmux/sessions/:id/messages  sendCmuxMessage
 *   POST /api/cmux/sessions/:id/slash     sendCmuxSlash
 *   POST /api/cmux/sessions/:id/screen    readCmuxScreen
 *   POST /api/cmux/sessions/:id/key       sendCmuxKey  ({key}: escape left right up down tab enter)
 *   POST /api/cmux/sessions/:id/trust     trustCmuxFolder
 *   POST /api/cmux/sessions/:id/close     closeCmuxSession
 *   POST /api/cmux/permissions/:askId  decideCmuxPermission
 *   WS   /api/cmux/live                subscribeCmuxLive  (runner state + open permission asks)
 *   GET/POST /api/stepup               getStepUp / verifyStepUp / lockStepUp
 */
export interface ConsoleApi {
  /** Backend of the sprint screens. */
  readonly kind: 'mock' | 'http'
  /** Backend of the cmux screens (can differ: production uses http for cmux, mock for sprints). */
  readonly cmuxKind: 'mock' | 'http'
  listProjects(): Promise<Project[]>
  listSkills(): Promise<Skill[]>
  listSprints(projectId: string): Promise<SprintSummary[]>
  getSprint(sprintId: string): Promise<SprintDetail>
  getDiff(sprintId: string): Promise<DiffFile[]>
  createSprint(input: CreateSprintInput): Promise<{ sprintId: string }>
  cancelSprint(sprintId: string): Promise<void>
  decidePermission(askId: string, decision: Decision): Promise<void>
  /**
   * Stream events with `seq > since`. Mimics `WS /api/sprints/:id/events?since=`.
   * Returns an unsubscribe function.
   */
  subscribe(sprintId: string, since: number, cb: EventCallback, onStatus?: StatusCallback): () => void
  /** cmux sessions known to the Mac runner, plus whether the runner is online. */
  listCmuxSessions(): Promise<CmuxSessionList>
  /** The cmux sidebar: one item per workspace, in sidebar order (empty from an older runner). */
  listCmuxWorkspaces(): Promise<CmuxWorkspaceList>
  /**
   * Chat events of one cmux session with `seq > since` (since=0: recent history), then live ones.
   * Returns an unsubscribe function. `closed` status means the caller should reconnect.
   */
  subscribeCmux(sessionId: string, since: number, cb: CmuxCallback, onStatus?: StatusCallback): () => void
  /**
   * Bytes of a media event (`ref`) of a session whose stream is open. Read-only: no step-up.
   * Rejects with MediaFetchError (`reason`: not_found, too_large, unknown_ref, timeout, …).
   */
  fetchCmuxMedia(sessionId: string, ref: string, opts?: FetchMediaOptions): Promise<CmuxMediaBlob>
  /**
   * The original bytes of a file (or image/video) the session referenced: `POST
   * /api/cmux/sessions/:id/downloads {ref}` (step-up; 401 `stepup_required` otherwise) gives a
   * one-use ticket, then fetch_file on the stream socket. Up to 100 MB; 500 MB per hour.
   */
  downloadCmuxFile(sessionId: string, ref: string, opts?: FetchMediaOptions): Promise<CmuxMediaBlob>
  listRepoProjects(): Promise<RepoProjectList>
  createProject(input: CreateProjectInput): Promise<CreatedProject>
  createCmuxSession(input: CreateCmuxSessionInput): Promise<CreatedCmuxSession>
  /** `state` is cmux's delivery state (`delivered`, `queued` while Claude is busy…) when it reports one. */
  /**
   * Asks the open stream of `sessionId` for the lines before `beforeSeq` (≤ 200). The answer comes
   * on that stream as `{type:'history', …}` frames. False when the stream is not open.
   */
  requestCmuxHistory(sessionId: string, beforeSeq: number, limit: number, clientReqId?: string): boolean
  /** Asks for the session's `/` menu on its open stream (it arrives as a `catalog` frame). False when no stream is open. */
  requestCmuxCatalog(sessionId: string): boolean
  sendCmuxMessage(sessionId: string, text: string): Promise<SentCmuxMessage>
  /** Types `/name args` into the session's terminal prompt, also while it runs (Claude Code queues it).
   *  `prompt_busy`: cmux refused (draft or dialog open); `needs_trust`: the folder-trust dialog is open. */
  sendCmuxSlash(sessionId: string, text: string): Promise<SentCmuxSlash>
  /** The session's visible terminal screen (read only, but a step-up action like every cmux write). */
  readCmuxScreen(sessionId: string): Promise<CmuxScreen>
  /** One key to the session's panel or picker (SESSION_KEYS; 10 per 5 s). Returns the screen after it. */
  sendCmuxKey(sessionId: string, key: SessionKey): Promise<CmuxScreen>
  /** Attachment upload: begin → chunks (base64, ≤ 512 KiB raw each, in order) → end, or abort. Writes. */
  beginAttachment(sessionId: string, meta: AttachmentBegin): Promise<void>
  sendAttachmentChunk(uploadId: string, index: number, data: string): Promise<void>
  endAttachment(uploadId: string): Promise<AttachmentStored>
  abortAttachment(uploadId: string): Promise<void>
  /** Answer Claude Code's folder trust prompt of a console-created session ("Yes, I trust this folder"). */
  trustCmuxFolder(sessionId: string): Promise<void>
  /** Close the cmux workspace of a console-created session. */
  closeCmuxSession(sessionId: string): Promise<void>
  decideCmuxPermission(askId: string, decision: Decision): Promise<void>
  /** App-wide stream: runner state and open permission asks (all of them again after every connect). */
  subscribeCmuxLive(cb: CmuxLiveCallback, onStatus?: StatusCallback): () => void
  getStepUp(): Promise<StepUpState>
  verifyStepUp(code: string): Promise<StepUpState>
  lockStepUp(): Promise<void>
}

export class ApiError extends Error {
  readonly status: number
  /** Short error code from the JSON body (`{"error": "..."}`), when there is one. */
  readonly code: string | undefined
  constructor(status: number, message: string, code?: string) {
    super(message)
    this.status = status
    this.code = code
  }
}

/** A write was refused because the TOTP step-up is missing or expired. */
export function isStepUpRequired(e: unknown): boolean {
  return e instanceof ApiError && e.status === 401 && e.code === 'stepup_required'
}

const ERROR_TEXT: Record<string, string> = {
  stepup_required: '2차 인증이 필요합니다.',
  invalid_code: '인증 코드가 맞지 않습니다.',
  code_reused: '이미 쓴 코드입니다. 다음 코드를 기다려 입력하세요.',
  bad_code: '6자리 숫자를 입력하세요.',
  rate_limited: '시도가 너무 많습니다. 1분 뒤에 다시 하세요.',
  not_configured: '서버에 TOTP가 설정되지 않았습니다.',
  runner_offline: 'Mac 실행기가 오프라인입니다.',
  remote_disabled: 'Mac에서 원격 제어가 꺼져 있습니다 (remote.disabled).',
  timeout: 'Mac 실행기가 제때 답하지 않았습니다.',
  session_ended: '세션이 끝나 보낼 수 없습니다.',
  unknown_session: 'Mac 실행기가 모르는 세션입니다.',
  exists: '같은 이름의 폴더가 이미 있습니다.',
  bad_name: '이름은 소문자·숫자로 시작하고 a-z 0-9 . _ - 만 쓸 수 있습니다 (64자 이하).',
  outside_roots: '허용된 폴더 밖의 경로입니다.',
  not_found: '폴더를 찾지 못했습니다.',
  too_large: '내용이 너무 깁니다 (16 KiB 이하).',
  ask_closed: '이미 처리된 요청입니다.',
  cmux_failed: 'cmux가 명령을 처리하지 못했습니다.',
  git_failed: 'git 초기화에 실패했습니다.',
  forbidden: '다른 출처의 요청이라 거부되었습니다.',
  not_runner_session: '콘솔에서 만든 세션에만 할 수 있습니다.',
  not_trust_pending: '이 세션은 폴더 신뢰를 기다리고 있지 않습니다.',
  trust_prompt_gone: '신뢰 확인 창이 이미 닫혔습니다.',
  trust_path_mismatch: '확인 창의 폴더가 이 세션의 폴더와 다릅니다. 아무 키도 누르지 않았습니다.',
  trust_option_unclear: '신뢰 옵션을 확인하지 못해 아무 키도 누르지 않았습니다. Mac에서 직접 확인하세요.',
  trust_prompt_changed: '확인 창이 바뀌어 멈췄습니다. Mac에서 직접 확인하세요.',
  trust_still_showing: 'Enter를 보냈지만 확인 창이 그대로입니다. Mac에서 확인하세요.',
  no_surface: '이 세션의 cmux 터미널을 찾지 못했습니다.',
  not_idle: '세션이 입력을 기다리는 상태가 아니에요. 잠시 뒤 다시 보내 주세요.',
  prompt_busy: '입력창에 쓰던 글이나 열린 창이 있어요. Mac에서 정리한 뒤 다시 보내 주세요.',
  needs_trust: '먼저 이 폴더 신뢰를 승인해 주세요.',
  unknown_command: '이 세션에서 쓸 수 없는 명령이에요.',
  bad_key: '보낼 수 없는 키예요.',
  bad_type: '이미지(png·jpeg·webp·gif·heic)나 영상(mp4·mov)만 보낼 수 있습니다.',
  sha_mismatch: '파일이 오는 중에 바뀌었습니다. 다시 보내 주세요.',
  size_mismatch: '파일이 다 오지 않았습니다. 다시 보내 주세요.',
  unknown_upload: '업로드가 만료되었습니다. 다시 보내 주세요.',
  out_of_order: '업로드 순서가 꼬였습니다. 다시 보내 주세요.',
  convert_failed: 'Mac에서 파일을 변환하지 못했습니다.',
  busy: '동시에 올리는 파일이 너무 많습니다.',
  bad_path: '이 세션의 폴더에 저장할 수 없습니다.',
}

/** A short Korean message for an API error. */
export function errorText(e: unknown, fallback = '요청을 보내지 못했습니다.'): string {
  if (e instanceof ApiError && e.code && ERROR_TEXT[e.code]) return ERROR_TEXT[e.code]
  if (e instanceof ApiError && e.status === 0) return '네트워크에 연결할 수 없습니다.'
  return fallback
}
