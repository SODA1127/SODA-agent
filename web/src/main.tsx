import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import { createApi } from './api'
import { App, createQueryClient } from './App'
import './index.css'

const api = createApi()
const queryClient = createQueryClient()

createRoot(document.getElementById('root')!).render(
  <StrictMode>
    <App api={api} queryClient={queryClient} />
  </StrictMode>,
)
