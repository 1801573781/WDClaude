import { useEffect, useRef, useState } from 'react'
import { MessageSquare, PanelLeftClose, Plus, Puzzle, Settings, Trash2, User } from 'lucide-react'
import type { ConnectionState } from '../api/ws'
import { formatSessionTime } from '../lib/time'

interface Props {
  conversations: any[]
  currentId: string | null
  connection: ConnectionState
  width: number
  username?: string
  /** 主区当前视图：chat=对话，skills=技能整页 */
  view?: 'chat' | 'skills'
  onOpenSkills?: () => void
  onSelect: (id: string) => void
  onHome?: () => void
  onCreate: () => void
  onDelete: (id: string) => void
  onCollapse: () => void
  onOpenSettings?: () => void
  onLogout?: () => void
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
  username = 'adm',
  view = 'chat',
  onOpenSkills,
  onSelect,
  onHome,
  onCreate,
  onDelete,
  onCollapse,
  onOpenSettings,
  onLogout,
}: Props) {
  const dotClass = connection === 'open' ? 'ok' : connection === 'polling' ? 'warn' : ''
  const [menuOpen, setMenuOpen] = useState(false)
  const menuRef = useRef<HTMLDivElement>(null)

  useEffect(() => {
    if (!menuOpen) return
    const onDown = (event: MouseEvent) => {
      if (menuRef.current && !menuRef.current.contains(event.target as Node)) {
        setMenuOpen(false)
      }
    }
    document.addEventListener('mousedown', onDown)
    return () => document.removeEventListener('mousedown', onDown)
  }, [menuOpen])

  return (
    <aside className="sidebar" style={{ width }} data-pane="sidebar">
      <div className="sidebar-brand">
        <button className="brand-home" title="回到首页" onClick={() => onHome?.()}>
          <img className="brand-dot" src="/logo.png" alt="WDClaude" />
          <span className="brand-title">WDClaude</span>
        </button>
        <button className="ghost sidebar-toggle" title="收起侧边栏" onClick={onCollapse}>
          <PanelLeftClose size={15} />
        </button>
      </div>

      <button className="new-chat" onClick={onCreate}>
        <Plus size={15} />
        新建会话
      </button>

      <nav className="side-nav">
        <button
          className={`side-nav-item${view === 'skills' ? ' active' : ''}`}
          title="技能中心"
          onClick={() => onOpenSkills?.()}
        >
          <Puzzle size={15} />
          技能
        </button>
      </nav>

      <div className="sidebar-section-label">全部会话</div>

      <div className="conv-list">
        {conversations.length === 0 && (
          <div className="empty-state" style={{ padding: '20px 10px' }}>
            暂无会话，直接输入即可开始
          </div>
        )}
        {conversations.map((item) => {
          // 会话时间取「最早一条消息的时间」（而非最后更新时间），与标题取材一致
          const timeText = formatSessionTime(item.started_at || item.created_at || item.updated_at)
          const [datePart, clockPart = ''] = timeText.split(' ')
          return (
            <div
              key={item.id}
              className={`conv-item ${item.id === currentId ? 'active' : ''}`}
              onClick={() => onSelect(item.id)}
              title={item.full_title || item.title || '新会话'}
            >
              <span className="conv-icon">
                <MessageSquare size={14} />
              </span>
              <span className="title">{item.title || '新会话'}</span>
              <span className="conv-time" title={timeText}>
                {datePart && <span>{datePart}</span>}
                {clockPart && <span>{clockPart}</span>}
              </span>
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
          )
        })}
      </div>

      <div className="sidebar-footer">
        <div className="sidebar-user" ref={menuRef}>
          <button
            className="user-trigger"
            title={username}
            onClick={() => setMenuOpen((v) => !v)}
          >
            <User size={14} />
            <span className="user-name">{username}</span>
          </button>
          {menuOpen && (
            <div className="user-menu">
              <button
                className="user-menu-item"
                onClick={() => {
                  setMenuOpen(false)
                  onOpenSettings?.()
                }}
              >
                <Settings size={13} />
                配置
              </button>
              {onLogout && (
                <button
                  className="user-menu-item"
                  onClick={() => {
                    setMenuOpen(false)
                    onLogout()
                  }}
                >
                  退出登录
                </button>
              )}
            </div>
          )}
        </div>
        <span className="sidebar-conn">
          <span className={`dot ${dotClass}`} />
          {CONNECTION_LABEL[connection]}
        </span>
      </div>
    </aside>
  )
}
