/// <reference types="vite/client" />

interface ImportMetaEnv {
  /** `mock` (default) or `http`. */
  readonly VITE_API?: 'mock' | 'http'
  /** Backend of the cmux screens: `http` (deploy default) or `mock` (dev/e2e default). */
  readonly VITE_CMUX_API?: 'mock' | 'http'
  /** `off` skips the login gate (plain `vite dev`, e2e build). Never set for deploy builds. */
  readonly VITE_AUTH?: 'on' | 'off'
}

interface ImportMeta {
  readonly env: ImportMetaEnv
}
