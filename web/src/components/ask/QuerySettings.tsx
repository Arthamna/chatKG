import { SelectField } from '@/components/common/Field'
import type { KnowledgeGraph, Version } from '@/lib/api'

export interface AskSettings {
  kg: string
  version: string
  topK: string
  pointInTime: string // datetime-local value
  model: string
}

interface QuerySettingsProps {
  value: AskSettings
  onChange: (v: AskSettings) => void
  kgs: KnowledgeGraph[]
  versions: Version[]
  hasDraft: boolean
  models: string[]
}

export default function QuerySettings({ value, onChange, kgs, versions, hasDraft }: QuerySettingsProps) {
  const set = <K extends keyof AskSettings>(k: K, v: AskSettings[K]) => onChange({ ...value, [k]: v })
  const versionOptions = [
    { value: 'latest', label: versions[0] ? `latest (v${versions[0].n})` : 'latest' },
    ...(hasDraft ? [{ value: 'draft', label: 'draft (belum di-commit)' }] : []),
    ...versions.map((v) => ({ value: `v${v.n}`, label: `v${v.n} · ${v.message.slice(0, 28)}` }))
  ]
  return (
    <div className="flex h-full flex-col gap-3">
      <div className="space-y-1">
        <h2 className="text-lg leading-7 font-semibold">Parameter</h2>
        <p className="text-body-text text-sm">Sumber knowledge graph</p>
      </div>
      <SelectField label="Knowledge graph" value={value.kg} onChange={(v) => onChange({ ...value, kg: v, version: 'latest' })} options={kgs.map((k) => ({ value: k.id, label: k.name }))} />
      <SelectField label="Versi" value={value.version} onChange={(v) => set('version', v)} options={versionOptions} />
    </div>
  )
}
