import { useMutation, useQueries, useQuery, useQueryClient } from '@tanstack/react-query'
import { useApi } from './ApiContext'
import type { CreateSprintInput, Decision, SprintSummary } from './types'

export const qk = {
  projects: ['projects'] as const,
  skills: ['skills'] as const,
  sprints: (projectId: string) => ['sprints', projectId] as const,
  sprint: (id: string) => ['sprint', id] as const,
  diff: (id: string) => ['diff', id] as const,
  cmuxSessions: ['cmux', 'sessions'] as const,
  cmuxWorkspaces: ['cmux', 'workspaces'] as const,
  repoProjects: ['repo-projects'] as const,
  stepUp: ['stepup'] as const,
}

export function useProjects() {
  const api = useApi()
  return useQuery({ queryKey: qk.projects, queryFn: () => api.listProjects() })
}

export function useSkills() {
  const api = useApi()
  return useQuery({ queryKey: qk.skills, queryFn: () => api.listSkills(), staleTime: 60_000 })
}

export function useSprints(projectId: string | undefined) {
  const api = useApi()
  return useQuery({
    queryKey: qk.sprints(projectId ?? ''),
    queryFn: () => api.listSprints(projectId!),
    enabled: !!projectId,
  })
}

/** Sprints of every project, newest first. `refetchInterval` keeps running ones discoverable. */
export function useAllSprints(refetchInterval: number | false = false) {
  const api = useApi()
  const projects = useProjects()
  const results = useQueries({
    queries: (projects.data ?? []).map((p) => ({
      queryKey: qk.sprints(p.id),
      queryFn: () => api.listSprints(p.id),
      refetchInterval,
    })),
  })
  const sprints: SprintSummary[] = results
    .flatMap((r) => r.data ?? [])
    .sort((a, b) => b.startedAt.localeCompare(a.startedAt))
  const isLoading = projects.isLoading || results.some((r) => r.isLoading)
  return { sprints, isLoading, projects: projects.data ?? [] }
}

export function useSprint(sprintId: string | undefined) {
  const api = useApi()
  return useQuery({
    queryKey: qk.sprint(sprintId ?? ''),
    queryFn: () => api.getSprint(sprintId!),
    enabled: !!sprintId,
  })
}

export function useDiff(sprintId: string | undefined, enabled = true) {
  const api = useApi()
  return useQuery({
    queryKey: qk.diff(sprintId ?? ''),
    queryFn: () => api.getDiff(sprintId!),
    enabled: !!sprintId && enabled,
  })
}

export function useCreateSprint() {
  const api = useApi()
  const qc = useQueryClient()
  return useMutation({
    mutationFn: (input: CreateSprintInput) => api.createSprint(input),
    onSuccess: (_r, input) => {
      void qc.invalidateQueries({ queryKey: qk.sprints(input.projectId) })
      void qc.invalidateQueries({ queryKey: qk.projects })
    },
  })
}

export function useCancelSprint() {
  const api = useApi()
  return useMutation({ mutationFn: (sprintId: string) => api.cancelSprint(sprintId) })
}

export function useDecidePermission() {
  const api = useApi()
  return useMutation({
    mutationFn: ({ askId, decision }: { askId: string; decision: Decision }) => api.decidePermission(askId, decision),
  })
}

/** cmux sessions, newest activity first. Polled: the runner pushes changes every 5 s. */
export function useCmuxSessions() {
  const api = useApi()
  return useQuery({
    queryKey: qk.cmuxSessions,
    queryFn: async () => {
      const list = await api.listCmuxSessions()
      return { ...list, items: [...list.items].sort((a, b) => b.updated.localeCompare(a.updated)) }
    },
    refetchInterval: 5_000,
    staleTime: 2_000,
  })
}

/** Real git projects on the Mac (runner roots). Polled; the runner rescans every 30 s. */
export function useRepoProjects() {
  const api = useApi()
  return useQuery({ queryKey: qk.repoProjects, queryFn: () => api.listRepoProjects(), refetchInterval: 15_000, staleTime: 5_000 })
}

/** TOTP step-up state (cookie expiry). */
export function useStepUpState() {
  const api = useApi()
  return useQuery({ queryKey: qk.stepUp, queryFn: () => api.getStepUp(), refetchInterval: 60_000, staleTime: 10_000 })
}

/** The cmux sidebar mirror. Polled every 5 s; the live socket also pushes updates into this cache. */
export function useCmuxWorkspaces() {
  const api = useApi()
  return useQuery({
    queryKey: qk.cmuxWorkspaces,
    queryFn: async () => {
      const list = await api.listCmuxWorkspaces()
      return { ...list, items: [...list.items].sort((a, b) => a.index - b.index) }
    },
    refetchInterval: 5_000,
    staleTime: 2_000,
  })
}
