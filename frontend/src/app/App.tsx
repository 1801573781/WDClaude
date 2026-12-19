import { useEffect, useRef, useState } from 'react'
import { Check, Copy, PanelRight } from 'lucide-react'
import { Rest } from '../api/client'
import Composer from '../components/Composer'
import SessionList from '../components/SessionList'
import TurnCard from '../components/TurnCard'
import Workbench from '../components/Workbench'
import { useSessionStore } from '../stores/sessionStore'
import LoginPage from './LoginPage'

const CATEGORIES = [
  { key: 'doc', label: '创作文档', placeholder: '例如：写一封催进度的邮件 / 整理一份会议纪要模板' },
  { key: 'data', label: '分析数据', placeholder: '例如：分析这份 Excel 的月度趋势与占比' },
  { key: 'code', label: '代码开发', placeholder: '例如：给 user 模块增加一个分页查询接口' },
  { key: 'media', label: '生图生视频', placeholder: '例如：给这张海报写提示词 / 出一份短视频分镜' },
  { key: 'finance', label: '金融服务', placeholder: '例如：测算这个项目的 ROI 与 NPV' },
  { key: 'ppt', label: '制作PPT', placeholder: '例如：做一份季度汇报 PPT，10 页左右' },
  { key: 'research', label: '深度研究', placeholder: '例如：调研某技术的发展现状并给出结论' },
]

export default function App() {
  const [ready, setReady] = useState(false)
  const [authed, setAuthed] = useState(true)
  const [commands, setCommands] = useState<string[]>([])
  const [tokens, setTokens] = useState<any>(null)
  const [draft, setDraft] = useState('')
  const [category, setCategory] = useState(CATEGORIES[0].key)
  const [copiedId, setCopiedId] = useState<string | null>(null)
  const [showWorkbench, setShowWorkbench] = useState(() => window.innerWidth > 1100)

  const copyUserMessage = async (id: string, content: string) => {
    try {
      await navigator.clipboard.writeText(content)
      setCopiedId(id)
      window.setTimeout(() => setCopiedId((v) => (v === id ? null : v)), 1200)
    } catch {
      /* 剪贴板不可用时静默 */
    }
  }

  const streamRef = useRef<HTMLDivElement>(null)

  const {
    conversations,
    currentId,
    messages,
    turns,
    todos,
    artifacts,
    running,
    status,
    connection,
    authExpired,
    refreshConversations,
    selectConversation,
    createConversation,
    deleteConversation,
    sendMessage,
    interrupt,
  } = useSessionStore()

  // 登录态失效（Token 过期或被服务端重启作废）：直接回到登录页
  useEffect(() => {
    if (!authExpired) return
    useSessionStore.setState({ authExpired: false })
    setAuthed(false)
  }, [authExpired])

  useEffect(() => {
    ;(async () => {
      try {
        await Rest.me()
        setAuthed(true)
      } catch {
        setAuthed(false)
        setReady(true)
        return
      }
      setReady(true)
      await refreshConversations()
      try {
        const data = await Rest.commands()
        setCommands(data.commands || [])
      } catch {
        /* 忽略 */
      }
      const list = useSessionStore.getState().conversations
      if (list.length > 0) {
        await selectConversation(list[0].id)
      }
    })()
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  useEffect(() => {
    if (!currentId) return
    Rest.tokens(currentId)
      .then(setTokens)
      .catch(() => setTokens(null))
  }, [currentId, turns.length])

  // 新消息到达时滚到底部
  useEffect(() => {
    const el = streamRef.current
    if (!el) return
    el.scrollTop = el.scrollHeight
  }, [messages, turns])

  if (!ready) {
    return <div className="login-wrap">正在加载...</div>
  }

  if (!authed) {
    return (
      <LoginPage
        onSuccess={async () => {
          setAuthed(true)
          await refreshConversations()
        }}
      />
    )
  }

  const currentTitle =
    conversations.find((item) => item.id === currentId)?.title || (currentId ? '新会话' : '新对话')

  const isEmpty = messages.length === 0 && turns.length === 0

  const activeCategory = CATEGORIES.find((item) => item.key === category) || CATEGORIES[0]

  const statusLabel = running ? '生成中' : status === 'idle' ? '空闲' : status

  // 空态从场景胶囊进入时，自动把场景名作为技能触发词拼到消息最前面，
  // 让后端按对应 Skill 执行；进入会话后按用户原文发送。
  const submitText = (text: string) => {
    const value = text.trim()
    if (!value) return
    void sendMessage(isEmpty ? `${activeCategory.label}：${value}` : value)
  }

  // 交织渲染：用户消息与助手回合按顺序交替
  const rows: React.ReactNode[] = []
  const maxLen = Math.max(messages.length, turns.length)
  for (let i = 0; i < maxLen; i += 1) {
    const message = messages[i]
    if (message) {
      if (message.role === 'user') {
        rows.push(
          <div className="user-row" key={message.id}>
            <div className="user-wrap">
              <div className="user-bubble">{message.content}</div>
              <button
                className="icon-action user-copy"
                title="复制"
                onClick={() => copyUserMessage(message.id, message.content)}
              >
                {copiedId === message.id ? <Check size={13} /> : <Copy size={13} />}
              </button>
            </div>
          </div>,
        )
      } else {
        rows.push(
          <div className="system-line" key={message.id}>
            {message.content}
          </div>,
        )
      }
    }
    const turn = turns[i]
    if (turn) rows.push(<TurnCard key={turn.id} turn={turn} />)
  }

  return (
    <div className="app-shell">
      <div className="main-columns">
        <SessionList
          conversations={conversations}
          currentId={currentId}
          connection={connection}
          onSelect={selectConversation}
          onCreate={() => createConversation()}
          onDelete={deleteConversation}
        />

        <div className="center">
          <div className="chat-header">
            <span className="chat-title">{currentTitle}</span>
            <span className={`status-pill ${running ? 'running' : ''}`}>
              <span className={`dot ${running ? 'warn' : 'ok'}`} />
              {statusLabel}
            </span>
            <span className="spacer" />
            <button
              className={`ghost ${showWorkbench ? 'active' : ''}`}
              onClick={() => setShowWorkbench((v) => !v)}
              title="切换工作台"
            >
              <PanelRight size={15} />
              工作台
            </button>
          </div>

          <div className="chat-stream" ref={streamRef}>
            {isEmpty ? (
              <div className="welcome">
                <img className="welcome-logo" src="/logo.png" alt="WDClaude" />
                <h1 className="welcome-title">WDClaude，我帮你</h1>
                <div className="category-row">
                  {CATEGORIES.map((item) => (
                    <button
                      key={item.key}
                      className={`category-pill ${item.key === category ? 'active' : ''}`}
                      onClick={() => setCategory(item.key)}
                    >
                      {item.label}
                    </button>
                  ))}
                </div>
                <Composer
                  hero
                  value={draft}
                  onChange={setDraft}
                  running={running}
                  commands={commands}
                  placeholder={activeCategory.placeholder}
                  onSend={submitText}
                  onInterrupt={interrupt}
                />
              </div>
            ) : (
              <div className="chat-inner">{rows}</div>
            )}
          </div>

          {!isEmpty && (
            <Composer
              value={draft}
              onChange={setDraft}
              running={running}
              commands={commands}
              onSend={submitText}
              onInterrupt={interrupt}
            />
          )}
        </div>

        {showWorkbench && (
          <Workbench
            todos={todos}
            artifacts={artifacts}
            currentId={currentId}
            tokens={tokens}
          />
        )}
      </div>
    </div>
  )
}
