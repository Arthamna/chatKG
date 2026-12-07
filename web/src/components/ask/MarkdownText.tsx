import { Fragment, type ReactNode } from 'react'

function renderInline(text: string): ReactNode[] {
  const nodes: ReactNode[] = []
  const tokenRe = /(<br\s*\/?>|\*\*[^*]+\*\*|`[^`]+`|\*[^*]+\*|\[(\d+)\]|\[([^\]]+)\]\((https?:\/\/[^\s)]+)\))/gi
  let last = 0
  let match: RegExpExecArray | null
  let key = 0

  while ((match = tokenRe.exec(text)) !== null) {
    if (match.index > last) {
      nodes.push(text.slice(last, match.index))
    }
    const full = match[0]
    if (/^<br\s*\/?>$/i.test(full)) {
      nodes.push(<br key={key++} />)
    } else if (full.startsWith('**') && full.endsWith('**')) {
      nodes.push(<strong key={key++} className="text-foreground font-semibold">{renderInline(full.slice(2, -2))}</strong>)
    } else if (full.startsWith('`') && full.endsWith('`')) {
      nodes.push(
        <code key={key++} className="bg-background border-divider rounded border px-1 py-0.5 font-mono text-xs">
          {full.slice(1, -1)}
        </code>
      )
    } else if (full.startsWith('*') && full.endsWith('*')) {
      nodes.push(<em key={key++}>{renderInline(full.slice(1, -1))}</em>)
    } else if (match[2]) {
      nodes.push(
        <span key={key++} className="text-link font-semibold">
          [{match[2]}]
        </span>
      )
    } else if (match[3] && match[4]) {
      nodes.push(
        <a key={key++} href={match[4]} target="_blank" rel="noreferrer" className="text-link underline">
          {match[3]}
        </a>
      )
    }
    last = tokenRe.lastIndex
  }
  if (last < text.length) {
    nodes.push(text.slice(last))
  }
  return nodes
}

function isTableDivider(line: string): boolean {
  return /^\|?(\s*:?-+:?\s*\|)+\s*:?-+:?\s*\|?$/.test(line.trim())
}

function splitTableRow(line: string): string[] {
  return line
    .trim()
    .replace(/^\|/, '')
    .replace(/\|$/, '')
    .split('|')
    .map((c) => c.trim())
}

export default function MarkdownText({ text, streaming = false }: { text: string; streaming?: boolean }) {
  const lines = text.replace(/\r\n/g, '\n').split('\n')
  const blocks: ReactNode[] = []
  let i = 0
  let key = 0

  while (i < lines.length) {
    const line = lines[i]
    const trimmed = line.trim()

    if (!trimmed) {
      i++
      continue
    }

    // Code block
    if (trimmed.startsWith('```')) {
      const codeLines: string[] = []
      i++
      while (i < lines.length && !lines[i].trim().startsWith('```')) {
        codeLines.push(lines[i])
        i++
      }
      i++
      blocks.push(
        <pre key={key++} className="bg-background border-divider overflow-x-auto rounded-md border p-3 font-mono text-xs">
          <code>{codeLines.join('\n')}</code>
        </pre>
      )
      continue
    }

    // Markdown table
    if (trimmed.includes('|') && i + 1 < lines.length && isTableDivider(lines[i + 1])) {
      const headers = splitTableRow(line)
      i += 2
      const rows: string[][] = []
      while (i < lines.length && lines[i].trim().includes('|') && lines[i].trim() !== '') {
        rows.push(splitTableRow(lines[i]))
        i++
      }
      blocks.push(
        <div key={key++} className="border-divider overflow-x-auto rounded-md border">
          <table className="w-full border-collapse text-left text-xs">
            <thead className="bg-background">
              <tr>
                {headers.map((h, hi) => (
                  <th key={hi} className="border-divider border-b px-2.5 py-1.5 font-semibold">
                    {renderInline(h)}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {rows.map((r, ri) => (
                <tr key={ri} className="border-divider border-b last:border-b-0">
                  {headers.map((_, ci) => (
                    <td key={ci} className="px-2.5 py-1.5 align-top">
                      {renderInline(r[ci] ?? '')}
                    </td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )
      continue
    }

    // Heading
    const heading = /^(#{1,3})\s+(.+)$/.exec(trimmed)
    if (heading) {
      const level = heading[1].length
      const cls = level === 1 ? 'text-base font-semibold' : level === 2 ? 'text-sm font-semibold' : 'text-sm font-medium'
      blocks.push(
        <p key={key++} className={`text-foreground ${cls}`}>
          {renderInline(heading[2])}
        </p>
      )
      i++
      continue
    }

    // Unordered list
    if (/^[-*]\s+/.test(trimmed)) {
      const items: string[] = []
      while (i < lines.length && /^[-*]\s+/.test(lines[i].trim())) {
        items.push(lines[i].trim().replace(/^[-*]\s+/, ''))
        i++
      }
      blocks.push(
        <ul key={key++} className="list-disc space-y-1 pl-5">
          {items.map((item, idx) => (
            <li key={idx}>{renderInline(item)}</li>
          ))}
        </ul>
      )
      continue
    }

    // Ordered list
    if (/^\d+\.\s+/.test(trimmed)) {
      const items: string[] = []
      while (i < lines.length && /^\d+\.\s+/.test(lines[i].trim())) {
        items.push(lines[i].trim().replace(/^\d+\.\s+/, ''))
        i++
      }
      blocks.push(
        <ol key={key++} className="list-decimal space-y-1 pl-5">
          {items.map((item, idx) => (
            <li key={idx}>{renderInline(item)}</li>
          ))}
        </ol>
      )
      continue
    }

    // Paragraph (collect consecutive plain lines)
    const para: string[] = []
    while (
      i < lines.length &&
      lines[i].trim() &&
      !lines[i].trim().startsWith('```') &&
      !/^(#{1,3})\s+/.test(lines[i].trim()) &&
      !/^[-*]\s+/.test(lines[i].trim()) &&
      !/^\d+\.\s+/.test(lines[i].trim()) &&
      !(lines[i].trim().includes('|') && i + 1 < lines.length && isTableDivider(lines[i + 1]))
    ) {
      para.push(lines[i])
      i++
    }
    blocks.push(
      <p key={key++} className="wrap-anywhere">
        {para.map((pl, pi) => (
          <Fragment key={pi}>
            {pi > 0 && <br />}
            {renderInline(pl)}
          </Fragment>
        ))}
        {streaming && i >= lines.length && (
          <span className="bg-foreground/70 ml-0.5 inline-block h-3.5 w-1.5 animate-pulse align-middle" />
        )}
      </p>
    )
  }

  return <div className="text-body-text space-y-2 text-sm leading-6">{blocks}</div>
}
