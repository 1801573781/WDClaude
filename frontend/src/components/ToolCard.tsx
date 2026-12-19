import { useState } from 'react'
import { ChevronDown, ChevronRight } from 'lucide-react'
import type { TurnItem } from '../lib/types'

type ToolItem = Extract<TurnItem, { kind: 'tool' }>

const BLOCKED_MARKERS = ['[BLOCKED]', '[熔断]']

export default function ToolCard({ item }: { item: ToolItem }) {
  const [open, setOpen] = useState(false)
  const result = item.result ?? ''
  const blocked = BLOCKED_MARKERS.some((marker) => result.includes(marker))

  const paramsText = (() => {
    try {
      return JSON.stringify(item.params ?? {}, null, 2)
    } catch {
      return String(item.params)
    }
  })()

  const statusBadge =
    item.result === undefined ? (
      <span className="badge">执行中</span>
    ) : blocked ? (
      <span className="badge warn">已阻断</span>
    ) : (
      <span className="badge ok">已完成</span>
    )

  return (
    <div className="tool-card">
      <div className="tool-head">
        <span onClick={() => setOpen((v) => !v)} style={{ display: 'inline-flex', cursor: 'pointer' }}>
          {open ? <ChevronDown size={13} /> : <ChevronRight size={13} />}
        </span>
        <span className="tool-name">{item.tool || 'unknown'}</span>
        {statusBadge}
        {item.truncated && <span className="badge warn">已截断</span>}
      </div>
      {open && paramsText && paramsText !== '{}' && (
        <div className="tool-body">
          <strong>参数</strong>
          {'\n'}
          {paramsText}
        </div>
      )}
      {open && item.result !== undefined && (
        <div className="tool-body">
          <strong>结果</strong>
          {'\n'}
          {result}
        </div>
      )}
    </div>
  )
}
