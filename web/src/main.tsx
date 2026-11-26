import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import { createApi } from './api'
import { App, createQueryClient } from './App'
import './index.css'
import { captureInstallPrompt, registerServiceWorker } from './pwa/pwa'

captureInstallPrompt()
// Production (deploy) builds only: dev and the e2e mock build run without a service worker.
if (import.meta.env.MODE === 'production' && 'serviceWorker' in navigator) {
  window.addEventListener('load', () => void registerServiceWorker().catch(() => undefined))
}

const api = createApi()
const queryClient = createQueryClient()

createRoot(document.getElementById('root')!).render(
  <StrictMode>
    <App api={api} queryClient={queryClient} />
  </StrictMode>,
)
