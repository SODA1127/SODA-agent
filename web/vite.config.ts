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
  return {
    plugins: [react(), tailwindcss()],
    define:
      AUTH_OFF_MODES.has(mode) && !process.env.VITE_AUTH
        ? { 'import.meta.env.VITE_AUTH': JSON.stringify('off') }
        : {},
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
