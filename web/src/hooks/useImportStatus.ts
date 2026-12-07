import { useEffect, useMemo } from 'react'

import { useApi } from '@/hooks/useApi'
import { api } from '@/lib/api'
import { isActive, resumeTarget } from '@/lib/importFlow'

const POLL_MS = 3000

/** A KG's import jobs and the step to resume; polls while a job is running. */
export function useImportStatus(kg: string | null | undefined) {
  const enabled = !!kg
  const jobs = useApi(() => api.listJobs(kg!), [kg], enabled)
  const info = useApi(() => api.getKg(kg!), [kg], enabled)
  const list = useMemo(() => (enabled ? jobs.data ?? [] : []), [enabled, jobs.data])
  const active = list.some(isActive)
  const target = useMemo(
    () => (enabled && info.data ? resumeTarget(kg!, list, info.data.has_draft) : null),
    [enabled, info.data, kg, list]
  )

  const reloadJobs = jobs.reload
  const reloadInfo = info.reload
  useEffect(() => {
    if (!active) return
    const timer = setInterval(() => {
      void reloadJobs()
      void reloadInfo()
    }, POLL_MS)
    return () => clearInterval(timer)
  }, [active, reloadJobs, reloadInfo])

  return {
    jobs: list,
    active,
    target,
    loading: jobs.loading || info.loading,
    reload: async () => {
      await Promise.all([reloadJobs(), reloadInfo()])
    }
  }
}
