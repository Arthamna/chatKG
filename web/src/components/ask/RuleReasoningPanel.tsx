import { useEffect, useState } from 'react'
import { AlertTriangle, Play, ShieldAlert } from 'lucide-react'

import { Field, SelectField } from '@/components/common/Field'
import Badge from '@/components/ui/Badge'
import Button from '@/components/ui/Button'
import Input from '@/components/ui/Input'
import {
  api,
  errorText,
  type KbsClaimStatus,
  type KbsCQ,
  type KbsEntity,
  type KbsReasonResult
} from '@/lib/api'
import { when } from '@/lib/time'

const CQS: { value: KbsCQ; label: string; targetKind?: 'Project' | 'Task' }[] = [
  { value: 'CQ1', label: 'CQ1 · Daftar tugas dalam proyek', targetKind: 'Project' },
  { value: 'CQ2', label: 'CQ2 · Penugasan & bukti untuk tugas', targetKind: 'Task' },
  { value: 'CQ3', label: 'CQ3 · Anggota yang mendapat tugas di proyek (R1)', targetKind: 'Project' },
  { value: 'CQ4', label: 'CQ4 · Tugas overdue pada waktu t (R5, R2)', targetKind: 'Task' },
  { value: 'CQ5', label: 'CQ5 · Tugas blocked oleh prasyarat (R5, R3)', targetKind: 'Task' },
  { value: 'CQ6', label: 'CQ6 · Kontak tindak lanjut tugas overdue (R5, R2, R6)', targetKind: 'Task' },
  { value: 'CQ7', label: 'CQ7 · Deteksi konflik penanggung jawab utama (R4)', targetKind: 'Task' },
  { value: 'CQ8', label: 'CQ8 · Status historis tugas pada t dan cutoff c (R5)', targetKind: 'Task' }
]

const STATUS_BADGE: Record<KbsClaimStatus, 'success' | 'destructive' | 'warning' | 'secondary'> = {
  Supported: 'success',
  Contradicted: 'secondary',
  Undetermined: 'warning',
  Conflict: 'destructive'
}

export default function RuleReasoningPanel({ kg, version }: { kg: string; version: string }) {
  const [entities, setEntities] = useState<KbsEntity[]>([])
  const [assertionCount, setAssertionCount] = useState(0)
  const [cq, setCq] = useState<KbsCQ>('CQ4')
  const [targetId, setTargetId] = useState('')
  const [validAt, setValidAt] = useState(() => {
    const d = new Date()
    d.setMinutes(d.getMinutes() - d.getTimezoneOffset())
    return d.toISOString().slice(0, 16)
  })
  const [cutoff, setCutoff] = useState(() => {
    const d = new Date()
    d.setMinutes(d.getMinutes() - d.getTimezoneOffset())
    return d.toISOString().slice(0, 16)
  })
  const [result, setResult] = useState<KbsReasonResult | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')

  useEffect(() => {
    if (!kg) return
    let disposed = false
    setError('')
    api
      .kbsState(kg, version)
      .then((s) => {
        if (disposed) return
        const ents = Object.values(s.draft.entities)
        setEntities(ents)
        setAssertionCount(s.draft.assertions.length)
      })
      .catch((e) => {
        if (!disposed) setError(errorText(e))
      })
    return () => {
      disposed = true
    }
  }, [kg, version])

  const cqMeta = CQS.find((c) => c.value === cq)
  const targetOptions = entities.filter((e) => !cqMeta?.targetKind || e.kind === cqMeta.targetKind)

  useEffect(() => {
    if (targetId && !targetOptions.some((o) => o.id === targetId)) {
      setTargetId('')
    }
  }, [cq, targetId, targetOptions])

  const runReason = async () => {
    if (!kg) return
    setBusy(true)
    setError('')
    try {
      const res = await api.kbsReason(kg, {
        cq,
        version,
        valid_at: new Date(validAt).toISOString(),
        evidence_cutoff: new Date(cutoff).toISOString(),
        target_id: targetId || undefined
      })
      setResult(res)
    } catch (e) {
      setError(errorText(e))
    } finally {
      setBusy(false)
    }
  }

  const labelById = Object.fromEntries(entities.map((e) => [e.id, e.label]))
  const humanize = (text: string) => {
    let out = text
    for (const [id, label] of Object.entries(labelById)) {
      if (id.length > 4) out = out.split(id).join(label)
    }
    return out
  }

  const formatItem = (item: Record<string, unknown>) => {
    const parts: string[] = []
    if (typeof item.person === 'string') parts.push(item.person)
    if (typeof item.task === 'string') parts.push(item.task)
    if (typeof item.prereq === 'string') parts.push(`menunggu: ${item.prereq}`)
    if (typeof item.status === 'string') parts.push(`Status: ${item.status}`)
    if (!parts.length) {
      for (const [k, v] of Object.entries(item)) {
        if (!k.endsWith('_id') && k !== 'evidence' && v != null) parts.push(`${k}: ${String(v)}`)
      }
    }
    const evList = Array.isArray(item.evidence) ? (item.evidence as { quote?: string }[]) : []
    const quote = evList[0]?.quote
    const aid = typeof item.assertion_id === 'string' ? item.assertion_id : null
    return { title: parts.join(' · ') || JSON.stringify(item), quote, aid }
  }

  const formatConflict = (c: Record<string, unknown>) => {
    if (c.type === 'depends_on_cycle') {
      const src = labelById[String(c.source ?? '')] ?? String(c.source ?? '')
      const dst = labelById[String(c.target ?? '')] ?? String(c.target ?? '')
      return `Siklus ketergantungan: ${src} → ${dst} (${String(c.assertion_id ?? '')})`
    }
    if (typeof c.person === 'string') {
      const name = labelById[c.person] ?? c.person
      return `Klaim PJ utama: ${name} (${String(c.assertion_id ?? '')})`
    }
    if (typeof c.value === 'string') {
      return `Klaim nilai: ${c.value} (${String(c.assertion_id ?? '')})`
    }
    return humanize(JSON.stringify(c))
  }

  return (
    <div className="space-y-4 p-4 md:p-5">
      <div className="grid gap-3 sm:grid-cols-2">
        <SelectField
          label="Competency Question"
          value={cq}
          onChange={(v) => setCq(v as KbsCQ)}
          options={CQS.map((c) => ({ value: c.value, label: c.label }))}
        />
        <SelectField
          label={`Target (${cqMeta?.targetKind ?? 'Opsional'})`}
          value={targetId}
          onChange={setTargetId}
          options={[
            { value: '', label: '(Semua / tidak spesifik)' },
            ...targetOptions.map((e) => ({ value: e.id, label: `${e.label} (${e.kind})` }))
          ]}
        />
        <Field label="Valid-at time (t)">
          <Input type="datetime-local" value={validAt} onChange={(e) => setValidAt(e.target.value)} />
        </Field>
        <Field label="Evidence cutoff (c)">
          <Input type="datetime-local" value={cutoff} onChange={(e) => setCutoff(e.target.value)} />
        </Field>
      </div>

      <div className="flex flex-wrap items-center justify-between gap-2">
        <p className="text-muted-foreground text-xs">
          Membaca {entities.length} entitas & {assertionCount} relasi terstruktur dari KG ({version}).
        </p>
        <Button size="sm" disabled={!kg || busy} onClick={runReason}>
          <Play /> {busy ? 'Menjalankan…' : 'Jalankan Reasoning'}
        </Button>
      </div>

      {error && <p role="alert" className="bg-destructive-subtle text-destructive rounded-md p-3 text-sm">{error}</p>}

      {result && (
        <div className="bg-muted border-divider space-y-3 rounded-md border p-4 text-sm">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <p className="font-medium">{result.summary}</p>
            <Badge variant={STATUS_BADGE[result.status]}>{result.status}</Badge>
          </div>
          <p className="text-muted-foreground text-xs">
            Versi: <strong>{result.version}</strong> · Kebijakan: <strong>{result.policy_version}</strong> · Waktu cek (t):{' '}
            <strong>{when(result.valid_at)}</strong> · Batas bukti (c): <strong>{when(result.evidence_cutoff)}</strong>
          </p>

          {result.items.length > 0 && (
            <div className="bg-background border-divider rounded-md border p-3">
              <p className="mb-1.5 text-xs font-semibold uppercase">Hasil</p>
              <ul className="space-y-1.5 text-xs">
                {result.items.map((item, i) => {
                  const row = formatItem(item)
                  return (
                    <li key={i} className="flex flex-col gap-0.5">
                      <span className="font-medium">
                        • {row.title}{' '}
                        {row.aid && <span className="text-muted-foreground font-normal">({row.aid})</span>}
                      </span>
                      {row.quote && <span className="text-muted-foreground pl-3 italic">“{row.quote}”</span>}
                    </li>
                  )
                })}
              </ul>
            </div>
          )}

          {result.conflicts.length > 0 && (
            <div className="bg-destructive-subtle rounded-md border p-3">
              <p className="mb-1 flex items-center gap-1 text-xs font-semibold uppercase">
                <ShieldAlert className="size-3.5" /> Konflik Terdeteksi
              </p>
              <ul className="space-y-1 text-xs">
                {result.conflicts.map((c, i) => (
                  <li key={i}>• {formatConflict(c)}</li>
                ))}
              </ul>
            </div>
          )}

          {(result.warnings?.length ?? 0) > 0 && (
            <div className="rounded-md border border-amber-500/40 bg-amber-500/10 p-3 text-xs">
              <p className="mb-1 flex items-center gap-1 font-semibold uppercase text-amber-700 dark:text-amber-400">
                <AlertTriangle className="size-3.5" /> Peringatan Konsistensi Tipe
              </p>
              <ul className="list-disc space-y-0.5 pl-4">
                {result.warnings!.map((w, i) => (
                  <li key={i}>{humanize(w)}</li>
                ))}
              </ul>
            </div>
          )}

          {result.missing_premises.length > 0 && (
            <div className="bg-background border-divider rounded-md border p-3 text-xs">
              <p className="mb-1 font-semibold uppercase">Premis Belum Terpenuhi</p>
              <ul className="list-disc pl-4">
                {result.missing_premises.map((m, i) => (
                  <li key={i}>{humanize(m)}</li>
                ))}
              </ul>
            </div>
          )}

          <div className="space-y-2">
            <p className="text-xs font-semibold uppercase">Proof Trace ({result.proof_trace.length} langkah)</p>
            {result.proof_trace.map((step, i) => (
              <div key={i} className="bg-background border-divider rounded-md border p-3 text-xs">
                <div className="flex flex-wrap items-center gap-2">
                  {step.rule_id && <Badge variant="secondary">{step.rule_id}</Badge>}
                  <span className="font-mono font-semibold">{humanize(step.conclusion)}</span>
                  {step.premise_ids.length > 0 && (
                    <span className="text-muted-foreground">premis: {step.premise_ids.join(', ')}</span>
                  )}
                </div>
                {step.note && <p className="text-muted-foreground mt-1">{humanize(step.note)}</p>}
                {step.evidence.map((ev, j) => (
                  <p key={j} className="text-muted-foreground mt-1 italic">
                    “{ev.quote}”
                  </p>
                ))}
              </div>
            ))}
          </div>
        </div>
      )}
    </div>
  )
}
