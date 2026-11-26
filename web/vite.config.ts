/// <reference types="vitest/config" />
import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'
import tailwindcss from '@tailwindcss/vite'

// Plain `vite dev` and the e2e build have no Worker in front, so the login gate is off.
// Deploy builds (`vite build`, mode=production) keep it on. `VITE_AUTH` in the shell wins.
const AUTH_OFF_MODES = new Set(['development', 'e2e'])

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
    plugins: [react(), tailwindcss()],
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
