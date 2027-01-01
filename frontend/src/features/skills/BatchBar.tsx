import type { BatchResult } from './types'

interface Props {
  selectedCount: number
  totalCount: number
  busy: string
  onSelectAll: () => void
  onClear: () => void
  onAction: (action: string) => Promise<BatchResult[] | void>
  onExit: () => void
  onMessage: (text: string, ok: boolean) => void
}

export default function BatchBar({
  selectedCount,
  totalCount,
  busy,
  onSelectAll,
  onClear,
  onAction,
  onExit,
  onMessage,
}: Props) {
  const run = async (action: string) => {
    if (selectedCount === 0) return
    try {
      const results = await onAction(action)
      if (Array.isArray(results)) {
        const failed = results.filter((r) => !r.ok)
        if (failed.length > 0) {
          onMessage(`部分失败：${failed.map((r) => r.name).join('、')}`, false)
        } else {
          onMessage('批量操作已完成', true)
        }
      }
    } catch (e: any) {
      onMessage(e?.message || '批量操作失败', false)
    }
  }
  return (
    <div className="sk-batch-bar">
      <div className="sk-batch-left">
        <span>已选 {selectedCount} 项</span>
        <button className="sk-link-btn" onClick={onSelectAll}>
          全选（{totalCount}）
        </button>
        <button className="sk-link-btn" onClick={onClear}>
          清空
        </button>
      </div>
      <div className="sk-batch-right">
        <button
          className="sk-btn sk-btn-ghost"
          disabled={selectedCount === 0 || Boolean(busy)}
          onClick={() => void run('enable')}
        >
          启用
        </button>
        <button
          className="sk-btn sk-btn-ghost"
          disabled={selectedCount === 0 || Boolean(busy)}
          onClick={() => void run('disable')}
        >
          关闭
        </button>
        <button
          className="sk-btn sk-btn-danger"
          disabled={selectedCount === 0 || Boolean(busy)}
          onClick={() => void run('delete')}
        >
          卸载
        </button>
        <button className="sk-btn sk-btn-ghost" onClick={onExit}>
          取消
        </button>
      </div>
    </div>
  )
}
