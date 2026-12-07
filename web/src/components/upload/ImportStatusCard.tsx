import { Link } from 'react-router-dom'
import { ArrowRight, Check, CircleAlert, Clock, LoaderCircle, Network, X } from 'lucide-react'

import Badge from '@/components/ui/Badge'
import Button from '@/components/ui/Button'
import { Card, CardDescription, CardTitle } from '@/components/ui/Card'
import Progress from '@/components/ui/Progress'
import { actionText, graphUrl, isActive, JOB_STATUS, type ResumeTarget } from '@/lib/importFlow'
import { when } from '@/lib/time'

interface ImportStatusCardProps {
  kg: string
  target: ResumeTarget
  onDismiss: () => void
}

/** Shown on the Upload page when the selected KG has an import that is running or not reviewed yet. */
export default function ImportStatusCard({ kg, target, onDismiss }: ImportStatusCardProps) {
  const { job } = target
  const active = isActive(job)
  const st = JOB_STATUS[job.status]
  const pct = job.total ? Math.round((job.done / job.total) * 100) : 0
  const Icon = job.status === 'failed' ? CircleAlert : job.status === 'waiting_quota' ? Clock : active ? LoaderCircle : Check

  return (
    <Card className="border-info space-y-4 p-6" aria-live="polite">
      <div className="flex items-start gap-3">
        <span className="bg-muted rounded-full p-2">
          <Icon className={`size-5 ${active && job.status !== 'waiting_quota' ? 'animate-spin' : ''} ${job.status === 'failed' ? 'text-destructive' : ''}`} />
        </span>
        <div className="min-w-0 flex-1 space-y-1">
          <CardTitle>{active ? 'Impor sedang berjalan' : target.step === 'review' ? 'Hasil ekstraksi belum di-commit' : 'Impor belum selesai'}</CardTitle>
          <CardDescription>
            {target.label} · job {job.id} · dibuat {when(job.created_at)}
          </CardDescription>
        </div>
        <Badge variant={st.variant}>{st.label}</Badge>
      </div>

      {target.step === 'run' && (
        <div className="space-y-1.5">
          <Progress value={pct} />
          <p className="text-muted-foreground text-xs">
            {job.done} / {job.total || '?'} episode{job.current && active ? ` · ${job.current}` : ''}
          </p>
        </div>
      )}
      {job.status === 'failed' && job.error && <p className="bg-destructive-subtle text-destructive rounded-md p-3 text-sm break-words">{job.error}</p>}

      <div className="flex flex-wrap justify-end gap-2">
        <Button variant="ghost" size="sm" onClick={onDismiss}>
          <X /> Upload chat baru
        </Button>
        <Button variant="outline" size="sm" asChild>
          <Link to={graphUrl(kg)}>
            <Network /> Lihat graph
          </Link>
        </Button>
        <Button size="sm" asChild>
          <Link to={target.url}>
            {actionText(target)} <ArrowRight />
          </Link>
        </Button>
      </div>
    </Card>
  )
}
