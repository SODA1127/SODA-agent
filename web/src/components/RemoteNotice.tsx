import type { RemoteState } from '../api/types'
import { LockIcon, OfflineIcon } from './icons'

/** Why writes cannot work right now (runner offline or `remote.disabled`), or nothing. */
export function RemoteNotice({ runnerOnline, remote }: { runnerOnline?: boolean; remote?: RemoteState }) {
  if (runnerOnline === false) {
    return (
      <p role="status" data-testid="remote-notice" className="flex items-start gap-2.5 rounded-lg border border-warn/35 bg-warn/10 px-3 py-2.5 text-[13.5px] text-warn">
        <OfflineIcon size={18} className="mt-px shrink-0" />
        <span>Mac 실행기가 오프라인입니다. 연결되면 다시 시도하세요.</span>
      </p>
    )
  }
  if (remote?.disabled) {
    return (
      <p role="status" data-testid="remote-notice" className="flex items-start gap-2.5 rounded-lg border border-warn/35 bg-warn/10 px-3 py-2.5 text-[13.5px] text-warn">
        <LockIcon size={18} className="mt-px shrink-0" />
        <span>
          Mac에서 원격 제어가 꺼져 있습니다. <code className="font-mono text-[12.5px]">~/.config/soda-console/remote.disabled</code>를 지우면 다시
          켜집니다.
        </span>
      </p>
    )
  }
  return null
}

export function writesBlocked(runnerOnline?: boolean, remote?: RemoteState): boolean {
  return runnerOnline === false || !!remote?.disabled
}
