import { Component, useEffect, type ErrorInfo, type ReactNode } from 'react'
import Graph, { MultiGraph } from 'graphology'
import { SigmaContainer, useLoadGraph, useRegisterEvents, useSetSettings, useSigma } from '@react-sigma/core'
import type { CameraState } from 'sigma/types'
import { createNodeBorderProgram } from '@sigma/node-border'
import '@react-sigma/core/lib/style.css'

import { cn } from '@/lib/utils'
import { typeColor, type GraphData, type NodeMark } from '@/lib/graph'

const DIMMED = '#9b9c92'
const MARK_COLOR: Record<NodeMark, string> = { add: '#2c8c66', del: '#cd4239', mod: '#b17816' }
const EDGE_TONE = { old: DIMMED, add: MARK_COLOR.add, del: MARK_COLOR.del } as const
const LABEL_FONT = '"IBM Plex Sans Variable", system-ui, sans-serif'

const NodeBorder = createNodeBorderProgram({
  borders: [
    { size: { attribute: 'borderSize', defaultValue: 0.18 }, color: { attribute: 'borderColor', defaultValue: '#FFFFFF' } },
    { size: { fill: true }, color: { attribute: 'color' } }
  ]
})

const pairKey = (a: string, b: string) => (a < b ? `${a}\0${b}` : `${b}\0${a}`)

function buildGraph(data: GraphData) {
  const g = new Graph({ multi: true })
  for (const n of data.nodes) {
    g.addNode(n.id, {
      x: n.x,
      y: -n.y,
      label: n.label,
      size: 9,
      color: n.dimmed ? DIMMED : typeColor(n.type),
      entityType: n.type,
      borderColor: n.mark ? MARK_COLOR[n.mark] : '#FFFFFF',
      borderSize: n.mark ? 0.3 : 0.18
    })
  }
  // Combine parallel edge labels per node pair so straight lines don't render overlapping text.
  const pairLabels = new Map<string, string[]>()
  for (const e of data.edges) {
    if (!g.hasNode(e.source) || !g.hasNode(e.target) || !e.label) continue
    const k = pairKey(e.source, e.target)
    const list = pairLabels.get(k) ?? []
    if (!list.includes(e.label)) list.push(e.label)
    pairLabels.set(k, list)
  }
  const labeledPairs = new Set<string>()
  for (const e of data.edges) {
    if (!g.hasNode(e.source) || !g.hasNode(e.target)) continue
    const k = pairKey(e.source, e.target)
    const label = labeledPairs.has(k) ? '' : (pairLabels.get(k)?.join(' · ') ?? e.label)
    labeledPairs.add(k)
    g.addEdgeWithKey(e.id, e.source, e.target, {
      label,
      size: e.tone && e.tone !== 'old' ? 2 : 1.25,
      color: e.tone ? EDGE_TONE[e.tone] : undefined
    })
  }
  return g
}

interface GraphBehaviorProps {
  data: GraphData
  selectedId?: string | null
  onSelect?: (id: string | null) => void
  typeFilter?: string
  dark: boolean
  edgeLabels: boolean
  /** Initial camera, e.g. to keep nodes clear of overlay panels */
  camera?: Partial<CameraState>
}

function GraphBehavior({ data, selectedId, onSelect, typeFilter = 'all', dark, edgeLabels, camera }: GraphBehaviorProps) {
  const sigma = useSigma()
  const loadGraph = useLoadGraph()
  const registerEvents = useRegisterEvents()
  const setSettings = useSetSettings()

  useEffect(() => {
    loadGraph(buildGraph(data))
  }, [data, loadGraph])

  const camX = camera?.x, camY = camera?.y, camRatio = camera?.ratio
  useEffect(() => {
    if (camX === undefined && camY === undefined && camRatio === undefined) return
    sigma.getCamera().setState({ ...(camX !== undefined && { x: camX }), ...(camY !== undefined && { y: camY }), ...(camRatio !== undefined && { ratio: camRatio }) })
  }, [sigma, camX, camY, camRatio])

  useEffect(() => {
    if (!onSelect) return
    registerEvents({
      clickNode: (e) => onSelect(e.node),
      clickStage: () => onSelect(null),
      enterNode: (e) => e.event.original.target && ((e.event.original.target as HTMLElement).style.cursor = 'pointer'),
      leaveNode: (e) => e.event.original.target && ((e.event.original.target as HTMLElement).style.cursor = 'default')
    })
  }, [registerEvents, onSelect])

  useEffect(() => {
    const edgeColor = dark ? '#838578' : '#bfc1b7'
    const selectionColor = dark ? '#dceaf6' : '#1d4ed8'
    setSettings({
      labelColor: { color: dark ? '#fcfcfa' : '#23251d' },
      edgeLabelColor: { color: dark ? '#b6b7af' : '#4d4f46' },
      defaultEdgeColor: edgeColor,
      renderEdgeLabels: edgeLabels,
      labelDensity: data.nodes.length <= 80 ? 10 : 1,
      labelGridCellSize: data.nodes.length <= 80 ? 40 : 100,
      nodeReducer: (node, attrs) => {
        const res = { ...attrs }
        if (typeFilter !== 'all' && attrs.entityType !== typeFilter) res.hidden = true
        if (node === selectedId) {
          res.borderColor = selectionColor
          res.borderSize = 0.35
          res.size = 11
          res.zIndex = 1
        }
        return res
      },
      edgeReducer: (edge, attrs) => {
        const res = { ...attrs }
        if (selectedId && data.edges.some((e) => e.id === edge && (e.source === selectedId || e.target === selectedId))) {
          res.color = selectionColor
          res.size = 2
          res.zIndex = 1
        }
        return res
      }
    })
  }, [setSettings, selectedId, typeFilter, dark, edgeLabels, data])

  return null
}

interface GraphCanvasProps extends GraphBehaviorProps {
  className?: string
  children?: ReactNode
}

const hasWebGL = () => {
  try {
    const canvas = document.createElement('canvas')
    return !!(canvas.getContext('webgl2') || canvas.getContext('webgl'))
  } catch {
    return false
  }
}

function GraphUnavailable({ className, reason }: { className?: string; reason: string }) {
  return (
    <div role="alert" className={cn('bg-muted text-muted-foreground flex size-full flex-col items-center justify-center gap-1 p-4 text-center text-sm', className)}>
      <p className="text-foreground font-medium">Graph tidak bisa ditampilkan</p>
      <p>{reason}</p>
    </div>
  )
}

/** Keeps a renderer failure inside the canvas instead of blanking the whole page. */
class GraphErrorBoundary extends Component<{ className?: string; children: ReactNode }, { error: string | null }> {
  state = { error: null as string | null }

  static getDerivedStateFromError(error: unknown) {
    return { error: error instanceof Error ? error.message : String(error) }
  }

  componentDidCatch(error: unknown, info: ErrorInfo) {
    console.error('GraphCanvas failed', error, info.componentStack)
  }

  render() {
    if (this.state.error) return <GraphUnavailable className={this.props.className} reason={this.state.error} />
    return this.props.children
  }
}

export default function GraphCanvas({ className, ...props }: GraphCanvasProps) {
  if (!hasWebGL()) {
    return (
      <GraphUnavailable
        className={className}
        reason="Browser ini tidak mendukung WebGL. Aktifkan hardware acceleration di pengaturan browser, lalu muat ulang."
      />
    )
  }
  return (
    <GraphErrorBoundary className={className}>
      <SigmaGraph className={className} {...props} />
    </GraphErrorBoundary>
  )
}

function SigmaGraph({ className, children, ...behavior }: GraphCanvasProps) {
  return (
    <SigmaContainer
      graph={MultiGraph}
      className={cn('bg-muted! relative size-full! overflow-hidden', className)}
      settings={{
        allowInvalidContainer: true,
        defaultNodeType: 'border',
        nodeProgramClasses: { border: NodeBorder },
        labelRenderedSizeThreshold: 0,
        labelSize: 12,
        labelWeight: '500',
        labelFont: LABEL_FONT,
        edgeLabelSize: 10,
        edgeLabelFont: LABEL_FONT,
        zIndex: true,
        stagePadding: 48,
        enableEdgeEvents: false
      }}
    >
      <GraphBehavior {...behavior} />
      {children}
    </SigmaContainer>
  )
}
