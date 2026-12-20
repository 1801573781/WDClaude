import { MessageSquare, PanelLeftClose, Plus, Trash2 } from 'lucide-react'
import type { ConnectionState } from '../api/ws'

interface Props {
  conversations: any[]
  currentId: string | null
  connection: ConnectionState
  width: number
  onSelect: (id: string) => void
  onCreate: () => void
  onDelete: (id: string) => void
  onCollapse: () => void
}

const CONNECTION_LABEL: Record<ConnectionState, string> = {
  connecting: '连接中',
  open: '实时连接',
  polling: '轮询同步',
  closed: '未连接',
}

export default function SessionList({
  conversations,
  currentId,
  connection,
  width,
  onSelect,
  onCreate,
  onDelete,
  onCollapse,
}: Props) {
  const dotClass = connection === 'open' ? 'ok' : connection === 'polling' ? 'warn' : ''

  return (
    <aside className="sidebar" style={{ width }} data-pane="sidebar">
      <div className="sidebar-brand">
        <img className="brand-dot" src="/logo.png" alt="WDClaude" />
        <span className="brand-title">
          WDClaude <span className="brand-sub">Web</span>
        </span>
        <button className="ghost sidebar-toggle" title="收起侧边栏" onClick={onCollapse}>
          <PanelLeftClose size={15} />
        </button>
      </div>

      <button className="new-chat" onClick={onCreate}>
        <Plus size={15} />
        新建对话
      </button>

      <div className="sidebar-section-label">今日会话</div>

      <div className="conv-list">
        {conversations.length === 0 && (
          <div className="empty-state" style={{ padding: '20px 10px' }}>
            暂无会话，直接输入即可开始
          </div>
        )}
        {conversations.map((item) => (
          <div
            key={item.id}
            className={`conv-item ${item.id === currentId ? 'active' : ''}`}
            onClick={() => onSelect(item.id)}
            title={item.title || '新会话'}
          >
            <span className="conv-icon">
              <MessageSquare size={14} />
            </span>
            <span className="title">{item.title || '新会话'}</span>
            <button
              className="conv-del"
              title="删除会话"
              onClick={(event) => {
                event.stopPropagation()
                onDelete(item.id)
              }}
            >
              <Trash2 size={13} />
            </button>
          </div>
        ))}
      </div>

      <div className="sidebar-footer">
        <span className={`dot ${dotClass}`} />
        {CONNECTION_LABEL[connection]}
      </div>
    </aside>
  )
}
