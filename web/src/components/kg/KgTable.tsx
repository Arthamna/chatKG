import { Link } from 'react-router-dom'
import { ArrowRight, MessageSquare, Network, Trash2 } from 'lucide-react'

import Badge from '@/components/ui/Badge'
import Button from '@/components/ui/Button'
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from '@/components/ui/Table'
import { fmt } from '@/lib/utils'
import { since } from '@/lib/time'
import type { KnowledgeGraph } from '@/lib/api'
import { actionText, isActive, JOB_STATUS, progressText, resumeTarget, type JobSummary, type ResumeTarget } from '@/lib/importFlow'

const SHORT_ACTION: Record<string, string> = { 'Review hasil': 'Review', 'Lihat progres': 'Progres', Lanjutkan: 'Lanjutkan' }

type Props = { items: KnowledgeGraph[]; jobs?: Record<string, JobSummary>; onOpen: (id: string) => void; onDelete: (kg: KnowledgeGraph) => void }

const targetFor = (kg: KnowledgeGraph, jobs?: Record<string, JobSummary>) =>
  jobs?.[kg.id] ? resumeTarget(kg.id, [jobs[kg.id]], kg.has_draft) : null

/** Import status of a KG: running / failed extraction, shown next to the version badges. */
function ImportBadge({ target }: { target: ResumeTarget | null }) {
  if (!target || (!isActive(target.job) && target.job.status !== 'failed')) return null
  return <Badge variant={JOB_STATUS[target.job.status].variant}>{progressText(target)}</Badge>
}

function VersionBadges({ kg, target }: { kg: KnowledgeGraph; target: ResumeTarget | null }) {
  return (
    <div className="flex flex-wrap items-center gap-2 text-[13px] leading-[1.5] font-medium">
      {kg.latest ? (
        <span className="border-divider bg-muted rounded-full border px-2 tabular-nums">v{kg.latest} · terkini</span>
      ) : (
        <span className="text-muted-foreground">Belum ada versi</span>
      )}
      {kg.has_draft && (
        <span className="bg-secondary text-body-text rounded-full px-2 py-px text-xs leading-4 font-semibold uppercase">Draft</span>
      )}
      <ImportBadge target={target} />
    </div>
  )
}

function Actions({ kg, target, onOpen, onDelete }: { kg: KnowledgeGraph; target: ResumeTarget | null; onOpen: (id: string) => void; onDelete: (kg: KnowledgeGraph) => void }) {
  return (
    <div className="flex justify-end gap-1">
      {target && (
        <Button variant="ghost" className="rounded-md px-3 font-bold" asChild>
          <Link to={target.url} onClick={() => onOpen(kg.id)}>
            <ArrowRight /> {SHORT_ACTION[actionText(target)]}
          </Link>
        </Button>
      )}
      <Button variant="ghost" className="rounded-md px-3 font-bold" asChild>
        <Link to={`/kg/${kg.id}/graph`} onClick={() => onOpen(kg.id)}>
          <Network /> Editor
        </Link>
      </Button>
      
      <Button variant="ghost" className="rounded-md px-3 font-bold" asChild>
        <Link to={`/ask?kg=${kg.id}`} onClick={() => onOpen(kg.id)}>
          <MessageSquare /> Ask
        </Link>
      </Button>

      <Button
        variant="ghost"
        size="icon"
        className="text-destructive rounded-md"
        tooltip={`Hapus ${kg.name}`}
        onClick={() => onDelete(kg)}
      >
        <Trash2 />
      </Button>
    </div>
  )
}

export default function KgTable({ items, jobs, onOpen, onDelete }: Props) {
  return (
    <>
      <div className="hidden md:block">
        <Table aria-label="Daftar knowledge graph">
          <TableHeader className="bg-muted [&_th]:text-body-text [&_th]:text-xs [&_th]:leading-4 [&_th]:font-bold [&_th]:uppercase">
            <TableRow className="border-divider hover:bg-transparent">
              <TableHead scope="col" className="w-[32%] pl-6">Nama</TableHead>
              <TableHead scope="col" className='text-center'>Versi</TableHead>
              <TableHead scope="col" className="text-center">Entitas</TableHead>
              <TableHead scope="col" className="text-center">Fakta</TableHead>
              <TableHead scope="col" className="text-center">Episode</TableHead>
              <TableHead scope="col">Dibuat</TableHead>
              <TableHead scope="col" className="pr-6 text-right">Aksi</TableHead>
            </TableRow>
          </TableHeader>
          <TableBody>
            {items.map((kg) => (
              <TableRow key={kg.id} className="border-divider hover:bg-muted">
                <TableCell className="py-3 pl-6">
                  <p className="leading-6 font-semibold wrap-anywhere">{kg.name}</p>
                  <p className="text-muted-foreground text-[13px] leading-[1.5] wrap-anywhere">{kg.description || kg.id}</p>
                </TableCell>
                <TableCell>
                  <div className='flex justify-center'>
                    <VersionBadges kg={kg} target={targetFor(kg, jobs)} />
                  </div>
                </TableCell>
                <TableCell className="text-center tabular-nums">{fmt(kg.stats.nodes)}</TableCell>
                <TableCell className="text-center tabular-nums">{fmt(kg.stats.edges)}</TableCell>
                <TableCell className="text-center tabular-nums">{fmt(kg.stats.episodes)}</TableCell>
                <TableCell className="text-muted-foreground text-[13px] leading-[1.5] whitespace-nowrap">{since(kg.created_at)}</TableCell>
                <TableCell className="pr-3">
                  <Actions kg={kg} target={targetFor(kg, jobs)} onOpen={onOpen} onDelete={onDelete} />
                </TableCell>
              </TableRow>
            ))}
          </TableBody>
        </Table>
      </div>

      <ul className="divide-divider divide-y md:hidden">
        {items.map((kg) => (
          <li key={kg.id} className="space-y-2 px-4 py-3 sm:px-6">
            <div className="flex flex-wrap items-start justify-between gap-2">
              <div className="min-w-0">
                <p className="leading-6 font-semibold wrap-anywhere">{kg.name}</p>
                <p className="text-muted-foreground text-[13px] leading-[1.5] wrap-anywhere">{kg.description || kg.id}</p>
              </div>
              <VersionBadges kg={kg} target={targetFor(kg, jobs)} />
            </div>
            <p className="text-muted-foreground text-[13px] leading-[1.5] tabular-nums">
              {fmt(kg.stats.nodes)} entitas · {fmt(kg.stats.edges)} fakta · {fmt(kg.stats.episodes)} episode · dibuat {since(kg.created_at)}
            </p>
            <Actions kg={kg} target={targetFor(kg, jobs)} onOpen={onOpen} onDelete={onDelete} />
          </li>
        ))}
      </ul>
    </>
  )
}
