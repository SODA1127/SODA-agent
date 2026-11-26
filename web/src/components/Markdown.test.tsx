/// <reference types="node" />
import { render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it, vi } from 'vitest'
import { readFileSync } from 'node:fs'
import { foldText, Markdown, MessageText, prepareMarkdown, safeHref } from './Markdown'

describe('Markdown', () => {
  it('renders GFM tables in a scroll wrapper, lists, headings, strike and task lists', () => {
    const { container } = render(
      <Markdown text={'## 결과\n\n| 파일 | 상태 |\n|---|---|\n| a.ts | ✅ |\n| b.ts | ~~실패~~ |\n\n- 하나\n- 둘\n\n- [x] 끝\n- [ ] 남음'} />,
    )
    expect(screen.getByRole('heading', { level: 2 })).toHaveTextContent('결과')
    const wrap = screen.getByTestId('md-table')
    expect(within(wrap).getAllByRole('row')).toHaveLength(3)
    expect(container.querySelector('del')).toHaveTextContent('실패')
    expect(container.querySelectorAll('input[type="checkbox"]')).toHaveLength(2)
    expect(container.querySelectorAll('ul li').length).toBeGreaterThanOrEqual(4)
  })

  it('code blocks: language label, raw text, copy button', async () => {
    const user = userEvent.setup() // installs its own clipboard; replace it after
    const writeText = vi.fn(async () => {})
    Object.defineProperty(navigator, 'clipboard', { value: { writeText }, configurable: true })
    render(<Markdown text={'```ts\nconst a = 1 < 2 && "<b>"\n```'} />)
    const block = screen.getByTestId('md-code')
    expect(block).toHaveTextContent('ts')
    expect(block.querySelector('pre code')!.textContent).toBe('const a = 1 < 2 && "<b>"')
    await user.click(within(block).getByTestId('md-copy'))
    expect(writeText).toHaveBeenCalledWith('const a = 1 < 2 && "<b>"')
    expect(await within(block).findByText('복사됨')).toBeInTheDocument()
  })

  it('links: http(s)/mailto open in a new tab; javascript: and others are plain text', () => {
    render(<Markdown text={'[ok](https://example.com/a) [mail](mailto:a@b.c) [bad](javascript:alert(1)) [data](data:text/html,x) <https://auto.link>'} />)
    const ok = screen.getByRole('link', { name: 'ok' })
    expect(ok).toHaveAttribute('href', 'https://example.com/a')
    expect(ok).toHaveAttribute('target', '_blank')
    expect(ok).toHaveAttribute('rel', 'noopener noreferrer')
    expect(screen.getByRole('link', { name: 'mail' })).toHaveAttribute('href', 'mailto:a@b.c')
    expect(screen.queryByRole('link', { name: 'bad' })).toBeNull()
    expect(screen.getByText('bad').tagName).toBe('SPAN')
    expect(screen.queryByRole('link', { name: 'data' })).toBeNull()
    expect(screen.getByRole('link', { name: 'https://auto.link' })).toBeInTheDocument()
    expect(safeHref('JAVASCRIPT:x')).toBeUndefined()
  })

  it('raw HTML is dropped, never rendered as elements', () => {
    const { container } = render(<Markdown text={'앞 <script>alert(1)</script> <img src=x onerror="alert(2)"> 뒤\n\n<div onclick="x">블록</div>'} />)
    expect(container.querySelector('script')).toBeNull()
    expect(container.querySelector('img')).toBeNull()
    expect(container.querySelector('[onerror]')).toBeNull()
    expect(container.querySelector('[onclick]')).toBeNull()
    expect(container.textContent).toContain('앞')
    expect(container.textContent).toContain('뒤')
  })

  it('a remote image becomes a link chip and is not loaded', () => {
    const { container } = render(<Markdown text={'![스크린샷](https://tracker.example/p.png) ![x](javascript:evil)'} />)
    expect(container.querySelector('img')).toBeNull()
    const chips = screen.getAllByTestId('md-image')
    expect(chips[0].tagName).toBe('A')
    expect(chips[0]).toHaveAttribute('href', 'https://tracker.example/p.png')
    expect(chips[0]).toHaveTextContent('스크린샷')
    expect(chips[1].tagName).toBe('SPAN')
  })

  it('Korean text keeps word-break: keep-all and long tokens can wrap', () => {
    render(<Markdown text="한국어 문장은 단어 단위로 줄바꿈합니다 https://example.com/very/long/path/that/keeps/going" />)
    expect(screen.getByTestId('md')).toHaveClass('md')
    // jsdom does not apply index.css: check the rule itself.
    const css = readFileSync(`${process.cwd()}/src/index.css`, 'utf8')
    const rule = /\n\.md \{[^}]*\}/.exec(css)?.[0] ?? ''
    expect(rule).toContain('word-break: keep-all')
    expect(rule).toContain('overflow-wrap: anywhere')
  })

  it('the head+tail elision note is never swallowed by an open code fence', () => {
    const cut = '```py\nprint(1)\n… (40000 bytes omitted) …\nprint(2)\n```\n끝'
    const md = prepareMarkdown(cut)
    expect(md).toContain('```py\nprint(1)\n```')
    render(<Markdown text={cut} />)
    expect(screen.getByText(/중간 40,000 bytes 생략/).closest('pre')).toBeNull()
    expect(screen.getAllByTestId('md-code')).toHaveLength(2)
    expect(screen.getByText('끝')).toBeInTheDocument()
    expect(prepareMarkdown('a\n… (5 bytes omitted) …\nb')).toContain('*… 중간 5 bytes 생략 …*')
  })

  it('long messages start folded with 더 보기', async () => {
    const user = userEvent.setup()
    const long = `\`\`\`\n${'x'.repeat(100)}\n`.repeat(2) + '가나다라 '.repeat(2500) + '\n\n마지막 줄'
    expect(foldText(long).split('```').length % 2).toBe(1) // fences balanced in the folded part
    render(<MessageText text={long} />)
    expect(screen.queryByText('마지막 줄')).toBeNull()
    await user.click(screen.getByTestId('md-more'))
    expect(screen.getByText('마지막 줄')).toBeInTheDocument()
    expect(screen.getByTestId('md-more')).toHaveTextContent('접기')
  })
})
