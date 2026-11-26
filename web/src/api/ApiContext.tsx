import { createContext, useContext } from 'react'
import type { ConsoleApi } from './ConsoleApi'

export const ApiContext = createContext<ConsoleApi | null>(null)

export function useApi(): ConsoleApi {
  const api = useContext(ApiContext)
  if (!api) throw new Error('useApi must be used inside <ApiContext.Provider>')
  return api
}
