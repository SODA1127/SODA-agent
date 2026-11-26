import { cx } from '../lib/format'
import type { SensorView } from '../state/sprintReducer'
import { CheckIcon, XIcon } from './icons'

export function SensorRow({ sensor }: { sensor: SensorView }) {
  return (
    <li className="flex items-start gap-2.5 py-1.5" data-testid="sensor" data-passed={sensor.passed}>
      {sensor.passed ? (
        <CheckIcon size={16} className="mt-0.5 shrink-0 text-ok" />
      ) : (
        <XIcon size={16} className="mt-0.5 shrink-0 text-fail" />
      )}
      <div className="min-w-0 flex-1">
        <p className="font-mono text-[12.5px] wrap-anywhere">{sensor.name}</p>
        {sensor.evidence && (
          <p className={cx('font-mono text-[12px] wrap-anywhere', sensor.passed ? 'text-faint' : 'text-fail')}>
            {sensor.evidence}
          </p>
        )}
      </div>
      <span className="sr-only">{sensor.passed ? '통과' : '실패'}</span>
    </li>
  )
}

export function SensorList({ sensors, title = '센서' }: { sensors: SensorView[]; title?: string }) {
  if (sensors.length === 0) return null
  const passed = sensors.filter((s) => s.passed).length
  return (
    <div className="rounded-lg border border-border bg-surface px-3 py-2" data-testid="sensor-list">
      <div className="flex items-center justify-between py-1 text-xs text-faint">
        <span className="font-semibold tracking-wide uppercase">{title}</span>
        <span className="font-mono">
          {passed}/{sensors.length} 통과
        </span>
      </div>
      <ul className="divide-y divide-border">
        {sensors.map((s) => (
          <SensorRow key={s.seq} sensor={s} />
        ))}
      </ul>
    </div>
  )
}
