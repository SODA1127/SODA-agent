import { expect, type Page, type TestInfo } from '@playwright/test'

export async function shot(page: Page, info: TestInfo, name: string) {
  await page.screenshot({ path: `screenshots/${info.project.name}-${name}.png`, fullPage: false })
}

/** No horizontal page scroll at any width. */
export async function assertNoPageOverflow(page: Page) {
  const { scrollWidth, innerWidth } = await page.evaluate(() => ({
    scrollWidth: document.documentElement.scrollWidth,
    innerWidth: window.innerWidth,
  }))
  expect(scrollWidth, 'no horizontal page scroll').toBeLessThanOrEqual(innerWidth)
}

/** Mobile checks: no horizontal scroll at 390px, and every visible control is at least 44px tall. */
export async function assertNoHorizontalOverflow(page: Page, info: TestInfo) {
  if (info.project.name !== 'mobile') return
  const { scrollWidth, innerWidth, small } = await page.evaluate(() => {
    const controls = document.querySelectorAll<HTMLElement>(
      'button, a[href], select, input, textarea, summary, [role="radio"]',
    )
    const small: string[] = []
    for (const el of controls) {
      const r = el.getBoundingClientRect()
      if (r.width === 0 || r.height === 0) continue // hidden
      if (el.closest('p')) continue // inline text links
      if (el.getAttribute('aria-hidden') === 'true') continue // e.g. the hidden file input behind 📎
      // Markdown in chat bubbles: inline links/chips in list items and cells, read-only task boxes.
      if (el.closest('.md') && (el.tagName === 'A' || (el as HTMLInputElement).disabled)) continue
      if (r.height < 44) small.push(`${el.tagName.toLowerCase()} "${(el.textContent ?? '').trim().slice(0, 30)}" ${Math.round(r.height)}px`)
    }
    return { scrollWidth: document.documentElement.scrollWidth, innerWidth: window.innerWidth, small }
  })
  expect(scrollWidth, 'no horizontal scroll at 390px').toBeLessThanOrEqual(innerWidth)
  expect(small, 'touch targets >= 44px').toEqual([])
}

export const isMobile = (info: TestInfo) => info.project.name === 'mobile'
