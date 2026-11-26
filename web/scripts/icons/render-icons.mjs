// Writes the SVG sources and renders the PNG icons with Playwright's Chromium.
//   node scripts/icons/render-icons.mjs
// Outputs under public/: favicon.svg, favicon-32.png, apple-touch-icon.png,
// icons/icon-192.png, icons/icon-512.png, icons/icon-maskable-512.png.
// The full-size SVG sources go next to this script (soda-mark.svg, soda-mark-maskable.svg).
import { writeFile } from 'node:fs/promises'
import { dirname, join } from 'node:path'
import { fileURLToPath } from 'node:url'
import { chromium } from '@playwright/test'
import { favicon, iconAny, iconApple, iconMaskable } from './mark.mjs'

const here = dirname(fileURLToPath(import.meta.url))
const pub = join(here, '..', '..', 'public')

const svgs = {
  [join(pub, 'favicon.svg')]: favicon(64),
  [join(here, 'soda-mark.svg')]: iconAny(512),
  [join(here, 'soda-mark-maskable.svg')]: iconMaskable(512),
}
const pngs = [
  ['icons/icon-192.png', iconAny(192), 192],
  ['icons/icon-512.png', iconAny(512), 512],
  ['icons/icon-maskable-512.png', iconMaskable(512), 512],
  ['apple-touch-icon.png', iconApple(180), 180],
  ['favicon-32.png', favicon(32), 32],
]

for (const [file, body] of Object.entries(svgs)) await writeFile(file, body)

const browser = await chromium.launch()
try {
  for (const [file, body, size] of pngs) {
    const page = await browser.newPage({ viewport: { width: size, height: size }, deviceScaleFactor: 1 })
    await page.setContent(`<!doctype html><html><body style="margin:0;background:transparent">${body}</body></html>`)
    await page.locator('svg').screenshot({ path: join(pub, file), omitBackground: true })
    await page.close()
    console.log('wrote', file)
  }
} finally {
  await browser.close()
}
