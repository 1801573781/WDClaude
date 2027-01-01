import { useState } from 'react'
import { ChevronDown, ChevronRight } from 'lucide-react'
import type { TurnItem } from '../lib/types'

type ToolItem = Extract<TurnItem, { kind: 'tool' }>

const BLOCKED_MARKERS = ['[BLOCKED]', '[熔断]']

export default function ToolCard({ item }: { item: ToolItem }) {
  const [open, setOpen] = useState(false)
  const result = item.result ?? ''
  // 只看结果的**第一行**：被系统拦下的调用，返回文本第一行就是
  // 「[BLOCKED] 本轮内重复的 file_view 已跳过: …」/「[BLOCKED] 文件 … 拒绝执行」；
  // 正常执行时结果第一行是「[file_view] 工具执行结果：…」。
  // 这样即使被读文件的内容里写着 [BLOCKED] 字样，也不会误判成「已阻断」。
  const firstLine = result.replace(/^\s+/, '').split('\n')[0].slice(0, 160)
  const blocked =
    BLOCKED_MARKERS.some((marker) => firstLine.includes(marker)) &&
    /(已跳过|本轮内重复|拒绝执行|熔断|已忽略|已取消)/.test(firstLine)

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
      <span className="badge warn" title="这一步被系统自动跳过了：同一文件/同一操作刚刚已经做过，内容已在上下文里，不必重复。属于正常保护，不是故障。">
        已跳过
      </span>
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
          {blocked && (
            <div className="tool-note">
              说明：这不是报错，是系统保护性跳过——同一文件/同一操作刚刚已经执行过，
              内容已在上下文中，重复执行不会带来新信息，所以自动略过。
            </div>
          )}
          <strong>结果</strong>
          {'\n'}
          {result}
        </div>
      )}
    </div>
  )
}
