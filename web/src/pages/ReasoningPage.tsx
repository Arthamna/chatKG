import { useEffect, useState } from 'react'
import { useSearchParams } from 'react-router-dom'

import RuleReasoningPanel from '@/components/ask/RuleReasoningPanel'
import { SelectField } from '@/components/common/Field'
import PageHeader from '@/components/layout/PageHeader'
import { Card } from '@/components/ui/Card'
import { useApi } from '@/hooks/useApi'
import { useCurrentKg } from '@/hooks/useCurrentKg'
import { api } from '@/lib/api'

export default function ReasoningPage() {
  const [params] = useSearchParams()
  const [currentKg, setCurrentKg] = useCurrentKg()
  const kgs = useApi(() => api.listKgs(), [])
  const [kg, setKg] = useState(params.get('kg') ?? currentKg ?? '')
  const [version, setVersion] = useState(params.get('version') ?? 'latest')
  const meta = useApi(() => api.versions(kg), [kg], !!kg)

  useEffect(() => {
    if (!kg && kgs.data?.length) setKg(kgs.data[0].id)
  }, [kgs.data, kg])

  useEffect(() => {
    if (kg) setCurrentKg(kg)
  }, [kg, setCurrentKg])

  const versions = meta.data?.versions ?? []
  const hasDraft = meta.data?.kg.has_draft ?? false
  const kgName = kgs.data?.find((k) => k.id === kg)?.name ?? kg
  const versionOptions = [
    { value: 'latest', label: versions[0] ? `latest (v${versions[0].n})` : 'latest' },
    ...(hasDraft ? [{ value: 'draft', label: 'draft (belum di-commit)' }] : []),
    ...versions.map((v) => ({ value: `v${v.n}`, label: `v${v.n} · ${v.message.slice(0, 28)}` }))
  ]

  return (
    <div className="workspace-page flex flex-col gap-4">
      <PageHeader
        eyebrow="Rule Engine Deterministik"
        title="Reasoning (R1–R6)"
        description="Evaluasi Competency Questions CQ1–CQ8 dengan valid-at time (t), evidence cutoff (c), deteksi konflik, dan proof trace."
      />
      <div className="flex flex-col gap-4 lg:flex-row">
        <Card className="min-w-0 flex-1">
          <div className="bg-muted border-divider flex items-center gap-2 rounded-t-md border-b px-4 py-3 text-sm sm:px-6">
            <span className="text-body-text shrink-0 font-semibold">Sumber</span>
            <span className="text-muted-foreground min-w-0 truncate">
              {kgName || 'KG'} · {version}
            </span>
          </div>
          <RuleReasoningPanel kg={kg} version={version} />
        </Card>
        <Card className="flex h-fit shrink-0 flex-col gap-3 p-6 lg:w-80">
          <div className="space-y-1">
            <h2 className="text-lg leading-7 font-semibold">Parameter</h2>
            <p className="text-body-text text-sm">Sumber knowledge graph</p>
          </div>
          <SelectField
            label="Knowledge graph"
            value={kg}
            onChange={(v) => {
              setKg(v)
              setVersion('latest')
            }}
            options={(kgs.data ?? []).map((k) => ({ value: k.id, label: k.name }))}
          />
          <SelectField label="Versi" value={version} onChange={setVersion} options={versionOptions} />
        </Card>
      </div>
    </div>
  )
}
