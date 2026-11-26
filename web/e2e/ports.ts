// e2e servers: mock build on BASE, production (login on) build on BASE + 1.
// Set E2E_PORT to run several worktrees' e2e suites at the same time.
const base = Number(process.env.E2E_PORT || 4173)
export const MOCK_PORT = base
export const AUTH_PORT = base + 1
export const MOCK = `http://localhost:${MOCK_PORT}`
export const AUTH = `http://localhost:${AUTH_PORT}`
