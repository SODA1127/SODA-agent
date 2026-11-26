import { lazy, Suspense } from 'react'

// react-markdown + remark-gfm are ~170 kB: load them with the first chat bubble, not with the app.
const Rich = lazy(() => import('./Markdown').then((m) => ({ default: m.MessageText })))

/** A chat message body as Markdown (see Markdown.tsx). Plain text until the renderer has loaded. */
export function MessageText({ text, className }: { text: string; className?: string }) {
  return (
    <Suspense fallback={<p className="md whitespace-pre-wrap">{text}</p>}>
      <Rich text={text} className={className} />
    </Suspense>
  )
}
