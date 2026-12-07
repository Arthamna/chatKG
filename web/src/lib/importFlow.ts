import type { IngestJob, JobStatus } from '@/lib/api'

/** Where an import stands, derived from the KG's jobs (stored in the backend), not browser state. */

export const ACTIVE_STATUSES: JobStatus[] = ['queued', 'running', 'retrying', 'waiting_quota']

export const isActive = (job: Pick<IngestJob, 'status'> | null | undefined) => !!job && ACTIVE_STATUSES.includes(job.status)

export const JOB_STATUS: Record<JobStatus, { label: string; variant: 'info' | 'warning' | 'success' | 'destructive' | 'secondary' }> = {
  queued: { label: 'antre', variant: 'secondary' },
  running: { label: 'berjalan', variant: 'info' },
  retrying: { label: 'mencoba lagi', variant: 'warning' },
  waiting_quota: { label: 'menunggu kuota', variant: 'warning' },
  done: { label: 'selesai', variant: 'success' },
  failed: { label: 'gagal', variant: 'destructive' },
  cancelled: { label: 'dibatalkan', variant: 'secondary' }
}

/** A job as listed by the backend; the dashboard listing omits the log. */
export type JobSummary = Omit<IngestJob, 'log'>

export type ImportStep = 'model' | 'run' | 'review'

export interface ResumeTarget {
  step: ImportStep
  label: string
  url: string
  job: JobSummary
}

const kindOf = (job: JobSummary) => job.kind ?? 'ingest'
const byNewest = (a: JobSummary, b: JobSummary) => b.created_at.localeCompare(a.created_at)
const enc = encodeURIComponent

export const graphUrl = (kg: string) => `/kg/${enc(kg)}/graph?version=draft`
export const runUrl = (kg: string, job: string) => `/upload/run?kg=${enc(kg)}&job=${enc(job)}`
export const reviewUrl = (kg: string) => `/upload/review?kg=${enc(kg)}`
export const modelUrl = (kg: string, source: string, job?: string) =>
  `/upload/model?kg=${enc(kg)}&source=${enc(source)}${job ? `&job=${enc(job)}` : ''}`

export const latestOfKind = <J extends JobSummary>(jobs: J[], kind: 'schema' | 'ingest') =>
  [...jobs].sort(byNewest).find((j) => kindOf(j) === kind) ?? null

/**
 * The import step to return to, or null when nothing is pending.
 * `hasDraft` is the KG's uncommitted-draft flag: a finished extraction is only
 * "pending review" until it is committed.
 */
export function resumeTarget(kg: string, jobs: JobSummary[], hasDraft: boolean): ResumeTarget | null {
  const latest = [...jobs].sort(byNewest)[0]
  if (!kg || !latest) return null
  if (kindOf(latest) === 'ingest') {
    if (latest.status === 'done') {
      return hasDraft ? { step: 'review', label: 'Review hasil', url: reviewUrl(kg), job: latest } : null
    }
    return { step: 'run', label: 'Ekstraksi', url: runUrl(kg, latest.id), job: latest }
  }
  if (isActive(latest)) {
    return { step: 'model', label: 'Pemetaan skema', url: modelUrl(kg, latest.source_id, latest.id), job: latest }
  }
  if (latest.status === 'done') {
    return { step: 'model', label: 'Tinjau hasil AI', url: modelUrl(kg, latest.source_id), job: latest }
  }
  return null
}

/** Button text for going back to the step: progress while running, otherwise continue. */
export function actionText(target: ResumeTarget): string {
  if (target.step === 'review') return 'Review hasil'
  if (isActive(target.job) || target.job.status === 'failed') return 'Lihat progres'
  return 'Lanjutkan'
}

/** Short progress text such as "Ekstraksi 2/4" or "menunggu kuota". */
export function progressText(target: ResumeTarget): string {
  const { job } = target
  if (job.status === 'waiting_quota') return `${target.label} · menunggu kuota`
  if (job.status === 'retrying') return `${target.label} · mencoba lagi`
  if (job.status === 'failed') return `${target.label} gagal`
  if (job.status === 'cancelled') return `${target.label} dibatalkan`
  if (isActive(job) && job.total) return `${target.label} ${job.done}/${job.total}`
  return target.label
}
