/// <reference types="vitest/config" />
import { createHash } from 'node:crypto'
import { readFileSync, writeFileSync } from 'node:fs'
import { join, resolve } from 'node:path'
import { defineConfig, type Plugin } from 'vite'
import react from '@vitejs/plugin-react'
import tailwindcss from '@tailwindcss/vite'

// Plain `vite dev` and the e2e build have no Worker in front, so the login gate is off.
// Deploy builds (`vite build`, mode=production) keep it on. `VITE_AUTH` in the shell wins.
const AUTH_OFF_MODES = new Set(['development', 'e2e'])

/**
 * Fills the precache list and build id into dist/sw.js (copied from public/sw.js):
 * the app shell "/" plus every hashed file under assets/. A new list or a changed
 * sw.js gives a new build id, so browsers see a new service worker and offer the update.
 */
export function swPrecache(): Plugin {
  let outDir = 'dist'
  let assets: string[] = []
  return {
    name: 'soda-sw-precache',
    apply: 'build',
    configResolved(config) {
      outDir = resolve(config.root, config.build.outDir)
    },
    generateBundle(_options, bundle) {
      assets = Object.keys(bundle)
        .filter((f) => f.startsWith('assets/') && !f.endsWith('.map'))
        .map((f) => `/${f}`)
        .sort()
    },
    closeBundle() {
      const file = join(outDir, 'sw.js')
      const source = readFileSync(file, 'utf8')
      const precache = ['/', ...assets]
      const id = createHash('sha256').update(source).update(JSON.stringify(precache)).digest('hex').slice(0, 16)
      const out = source
        .replace("'__SODA_BUILD_ID__'", JSON.stringify(id))
        .replace("/*__SODA_PRECACHE__*/ ['/']", JSON.stringify(precache))
      if (out.includes('__SODA_')) throw new Error('sw.js placeholders were not replaced')
      writeFileSync(file, out)
    },
  }
}

export default defineConfig(({ mode }) => {
  if (mode === 'production' && process.env.VITE_AUTH === 'off') {
    throw new Error('VITE_AUTH=off is not allowed in a production (deploy) build')
  }
  const define: Record<string, string> = {}
  if (AUTH_OFF_MODES.has(mode) && !process.env.VITE_AUTH) define['import.meta.env.VITE_AUTH'] = JSON.stringify('off')
  // Deploy builds read real cmux sessions through the Worker; sprints stay mocked until SprintHub exists.
  if (!process.env.VITE_CMUX_API) {
    define['import.meta.env.VITE_CMUX_API'] = JSON.stringify(mode === 'production' ? 'http' : 'mock')
  }
  return {
    plugins: [react(), tailwindcss(), swPrecache()],
    define,
    preview: { port: 4173, strictPort: true },
    test: {
      globals: true,
      environment: 'jsdom',
      setupFiles: ['./src/test/setup.ts'],
      include: ['src/**/*.test.{ts,tsx}', 'worker/**/*.test.ts'],
      css: false,
    },
  }
})
