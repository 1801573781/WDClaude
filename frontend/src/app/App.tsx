import { useEffect, useRef, useState } from 'react'
import { Check, Copy, Loader2, PanelLeftOpen, PanelRight, Plus } from 'lucide-react'
import { Rest } from '../api/client'
import Composer from '../components/Composer'
import QuestionRail from '../components/QuestionRail'
import SessionList from '../components/SessionList'
import SettingsModal, { type DirSettings } from '../components/SettingsModal'
import TurnCard from '../components/TurnCard'
import Workbench from '../components/Workbench'
import { formatClock } from '../lib/time'
import type { ChatMessage, Turn } from '../lib/types'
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

const SIDEBAR_MIN = 180
const SIDEBAR_MAX = 420
const WORKBENCH_MIN = 260
const WORKBENCH_MAX = 640

function clamp(value: number, min: number, max: number): number {
  return Math.max(min, Math.min(max, value))
}

function readStoredNumber(key: string, fallback: number): number {
  try {
    const raw = window.localStorage.getItem(key)
    const parsed = Number(raw)
    return Number.isFinite(parsed) && parsed > 0 ? parsed : fallback
  } catch {
    return fallback
  }
}

function storeNumber(key: string, value: number): void {
  try {
    window.localStorage.setItem(key, String(Math.round(value)))
  } catch {
    /* 无痕模式等场景下 localStorage 不可用，忽略 */
  }
}

// 只把「纯 ASCII 路径」当附件路径 token：中文紧跟路径的整句（如 'D:/x.md，生成代码'）
// 是用户真实提问，不能剔除，否则标题会被截成只剩几个中文字。
const PATH_TOKEN_RE = /^(?:[A-Za-z]:[\\/]|\/|~[\\/])[\x21-\x7e]*$/

function collapseSpaces(text: string): string {
  return text.replace(/\s+/g, ' ').trim()
}

/**
 * 从当前会话的消息列表实时推导顶栏标题（与后端 derive_title 口径一致）。
 *
 * 规则（按最新用户消息倒序匹配，命中即返回）：
 * - 斜杠命令（如 /mem show）：原样显示，不能把 "/mem" 当绝对路径 token 剔除只剩 "show"；
 * - 普通输入（含附件路径）：剔除附件绝对路径 token，只保留文字部分；
 * - 纯附件路径输入（只上传了视频/图片，没有文字）：直接显示路径本身，
 *   绝不能跳过它去取更早的消息，否则标题会长期停留在上一条命令/对话上。
 */
// 内嵌在文本中的绝对路径（路径本身只含 ASCII 可见字符；可紧贴中文、无空格）
const EMBEDDED_PATH_RE = /(?:[A-Za-z]:[\\/]|(?<![\w.])\/|~[\\/])[\x21-\x7e]*/g

/** 把文本中内嵌的绝对路径替换为文件名（只保留可读部分）。 */
function shortenPaths(text: string): string {
  return text.replace(EMBEDDED_PATH_RE, (raw) => {
    const cleaned = raw.replace(/\\/g, '/').replace(/\/+$/, '')
    return cleaned.split('/').pop() || raw
  })
}

function deriveHeaderTitle(
  messages: ChatMessage[],
  conv: any,
  busyCommand?: string | null,
): { currentTitle: string; currentTitleFull: string } {
  for (let i = messages.length - 1; i >= 0; i -= 1) {
    const message = messages[i]
    if (message.role !== 'user') continue
    if ((message as any).type === 'answer') continue
    const raw = String(message.content ?? '').trim()
    if (!raw) continue
    if (raw.startsWith('/')) {
      const full = collapseSpaces(raw)
      return { currentTitle: full.slice(0, 30), currentTitleFull: full }
    }
    const tokens = raw.split(/\s+/).filter(Boolean)
    const hasText = tokens.some((tok) => !PATH_TOKEN_RE.test(tok))
    if (hasText) {
      // 路径替换成文件名（只保留可读部分），避免标题被长目录占满、截断后只剩几个字；
      // 路径与中文粘连（无空格）时同样把 token 内部内嵌的路径替换掉。
      const displayTokens = tokens.map((tok) => shortenPaths(tok))
      const full = collapseSpaces(displayTokens.join(' ')) || collapseSpaces(raw)
      return { currentTitle: full.slice(0, 30), currentTitleFull: collapseSpaces(raw) }
    }
    // 纯附件路径输入：完整路径就是这条用户输入（不截断，由 CSS 省略显示）
    const fullPath = collapseSpaces(raw)
    return { currentTitle: fullPath, currentTitleFull: fullPath }
  }
  const fallback = busyCommand || conv?.title || '新会话'
  return { currentTitle: fallback, currentTitleFull: String(conv?.full_title || fallback) }
}

export default function App() {
  const [ready, setReady] = useState(false)
  const [authed, setAuthed] = useState(true)
  const [commands, setCommands] = useState<string[]>([])
  const [tokens, setTokens] = useState<any>(null)
  const [projectRoot, setProjectRootState] = useState('')
  const [username, setUsername] = useState('adm')
  const [settings, setSettings] = useState<DirSettings>({
    username: 'adm',
    code_project: '',
    workspace: '',
  })
  const [showSettings, setShowSettings] = useState(false)
  const [category, setCategory] = useState(CATEGORIES[0].key)
  const [copiedId, setCopiedId] = useState<string | null>(null)
  const [showWorkbench, setShowWorkbench] = useState(() => window.innerWidth > 1100)
  const [showSidebar, setShowSidebar] = useState(() => window.innerWidth > 860)
  const [sidebarWidth, setSidebarWidth] = useState(() => readStoredNumber('wd.sidebarWidth', 260))
  const [workbenchWidth, setWorkbenchWidth] = useState(() =>
    readStoredNumber('wd.workbenchWidth', 336),
  )
  // 拖拽调整列宽：side 指定调整哪一栏，startWidth 为按下时该栏宽度
  const dragState = useRef<{ startX: number; startWidth: number; side: 'left' | 'right' } | null>(null)
  // 只高亮被拖拽的那一个手柄（不再给 body 加全局类，避免两个手柄同时变蓝）
  const [resizing, setResizing] = useState<'left' | 'right' | null>(null)

  // 鼠标按下拖拽手柄：记录起始位置与当前宽度，移动时按位移实时调整（左栏向右变宽，右栏向左变宽）
  const beginResize = (side: 'left' | 'right') => (event: React.MouseEvent) => {
    event.preventDefault()
    const startWidth = side === 'left' ? sidebarWidth : workbenchWidth
    dragState.current = { startX: event.clientX, startWidth, side }
    setResizing(side)
  }

  useEffect(() => {
    const endDrag = () => {
      if (!dragState.current && resizing === null) return
      dragState.current = null
      setResizing(null)
    }

    const onMove = (event: MouseEvent) => {
      const state = dragState.current
      if (!state) return
      // 兜底：鼠标移出窗口后松开（收不到 mouseup），buttons 会变 0，此时结束拖拽，
      // 否则手柄会一直保持蓝色高亮（看起来像两栏一起被“选中”）
      if (event.buttons === 0) {
        endDrag()
        return
      }
      const dx = event.clientX - state.startX
      if (state.side === 'left') {
        // 左侧栏：向右拖动变宽
        setSidebarWidth(clamp(state.startWidth + dx, SIDEBAR_MIN, SIDEBAR_MAX))
      } else {
        // 右侧工作台：向左拖动变宽
        setWorkbenchWidth(clamp(state.startWidth - dx, WORKBENCH_MIN, WORKBENCH_MAX))
      }
    }

    window.addEventListener('mousemove', onMove)
    window.addEventListener('mouseup', endDrag)
    window.addEventListener('pointerup', endDrag)
    window.addEventListener('pointercancel', endDrag)
    window.addEventListener('blur', endDrag)
    return () => {
      window.removeEventListener('mousemove', onMove)
      window.removeEventListener('mouseup', endDrag)
      window.removeEventListener('pointerup', endDrag)
      window.removeEventListener('pointercancel', endDrag)
      window.removeEventListener('blur', endDrag)
    }
  }, [resizing])

  useEffect(() => {
    storeNumber('wd.sidebarWidth', sidebarWidth)
  }, [sidebarWidth])

  useEffect(() => {
    storeNumber('wd.workbenchWidth', workbenchWidth)
  }, [workbenchWidth])

  // 选择隔离：浏览器原生选区可以跨栏（拖动选择离开某栏时会把另一栏一起选中）。
  // 这里在鼠标按下时清除既有的跨栏选区，并在拖动过程中一旦选区越过所在栏边界就截断它。
  useEffect(() => {
    let activePane: Element | null = null

    const paneOf = (node: Node | null): Element | null => {
      let el: Node | null = node
      if (el && el.nodeType === Node.TEXT_NODE) el = el.parentElement
      if (!(el instanceof Element)) return null
      return el.closest('[data-pane]')
    }

    const onMouseDown = (event: MouseEvent) => {
      const pane = paneOf(event.target as Node)
      activePane = pane
      const selection = window.getSelection()
      // 按下新的一栏时，清掉其它栏遗留的选区
      if (pane && selection && selection.rangeCount > 0) {
        const anchorPane = paneOf(selection.anchorNode)
        const focusPane = paneOf(selection.focusNode)
        if (anchorPane !== pane || focusPane !== pane) {
          selection.removeAllRanges()
        }
      }
    }

    const onSelectionChange = () => {
      if (!activePane) return
      const selection = window.getSelection()
      if (!selection || selection.rangeCount === 0 || selection.isCollapsed) return
      const range = selection.getRangeAt(0)
      const startPane = paneOf(range.startContainer)
      const endPane = paneOf(range.endContainer)
      if (startPane === activePane && endPane !== activePane) {
        // 选区越界：把选区收回到所在栏内
        const clamped = range.cloneRange()
        const paneNode = activePane
        if (paneNode && paneNode.contains(range.startContainer)) {
          try {
            clamped.setEnd(paneNode, paneNode.childNodes.length)
            selection.removeAllRanges()
            selection.addRange(clamped)
          } catch {
            /* 边界异常时放弃截断 */
          }
        }
      } else if (startPane !== activePane && endPane === activePane) {
        const clamped = range.cloneRange()
        const paneNode = activePane
        if (paneNode && paneNode.contains(range.endContainer)) {
          try {
            clamped.setStart(paneNode, 0)
            selection.removeAllRanges()
            selection.addRange(clamped)
          } catch {
            /* 忽略 */
          }
        }
      }
    }

    const onMouseUp = () => {
      activePane = null
    }

    document.addEventListener('mousedown', onMouseDown)
    document.addEventListener('selectionchange', onSelectionChange)
    window.addEventListener('mouseup', onMouseUp)
    return () => {
      document.removeEventListener('mousedown', onMouseDown)
      document.removeEventListener('selectionchange', onSelectionChange)
      window.removeEventListener('mouseup', onMouseUp)
    }
  }, [])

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
  // 右侧问题导航：当前高亮
  const [activeAnchor, setActiveAnchor] = useState('')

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
    progress,
    commandBusy,
    refreshConversations,
    selectConversation,
    createConversation,
    deleteConversation,
    sendMessage,
    interrupt,
    runCommand,
    runSlashCommand,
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
        const me = await Rest.me()
        setAuthed(true)
        if (me?.username) setUsername(me.username)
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

  useEffect(() => {
    if (!authed) return
    Rest.getSettings()
      .then((data) => {
        const next: DirSettings = {
          username: data?.username || username,
          code_project: data?.code_project || '',
          workspace: data?.workspace || '',
          settings_ready: Boolean(data?.code_project && data?.workspace),
        }
        setSettings(next)
        setUsername(next.username)
        setProjectRootState(next.code_project || '')
        if (!next.settings_ready) setShowSettings(true)
      })
      .catch(() => {
        /* 读取失败不阻塞界面 */
      })
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [authed])

  /** 打开「配置」弹窗（设置编码项目目录与工作区）。 */

  // 新消息到达时滚到底部
  useEffect(() => {
    const el = streamRef.current
    if (!el) return
    el.scrollTop = el.scrollHeight
  }, [messages, turns, commandBusy])

  // 右侧问题锚点：随滚动高亮当前阅读到的那一个问题
  useEffect(() => {
    const stream = streamRef.current
    if (!stream) return
    let raf = 0
    const compute = () => {
      raf = 0
      const nodes = Array.from(stream.querySelectorAll<HTMLElement>('[data-anchor]'))
      if (nodes.length === 0) {
        setActiveAnchor('')
        return
      }
      const threshold = stream.getBoundingClientRect().top + 96
      let active = nodes[0].dataset.anchor || ''
      for (const node of nodes) {
        if (node.getBoundingClientRect().top <= threshold) {
          active = node.dataset.anchor || active
        } else {
          break
        }
      }
      setActiveAnchor((prev) => (prev === active ? prev : active))
    }
    const onScroll = () => {
      if (!raf) raf = window.requestAnimationFrame(compute)
    }
    compute()
    stream.addEventListener('scroll', onScroll, { passive: true })
    window.addEventListener('resize', onScroll)
    return () => {
      stream.removeEventListener('scroll', onScroll)
      window.removeEventListener('resize', onScroll)
      if (raf) window.cancelAnimationFrame(raf)
    }
  }, [messages, turns])

  // 正在思考耗时：从进入思考状态开始计时，每秒刷新一次；退出思考时清零
  const [thinkSeconds, setThinkSeconds] = useState(0)
  const thinkStartRef = useRef<number | null>(null)
  const isThinkingNow = running && status !== 'waiting_user'
  useEffect(() => {
    if (isThinkingNow) {
      if (thinkStartRef.current === null) {
        thinkStartRef.current = Date.now()
        setThinkSeconds(0)
      }
      const timer = window.setInterval(() => {
        const start = thinkStartRef.current
        if (start !== null) {
          setThinkSeconds(Math.floor((Date.now() - start) / 1000))
        }
      }, 1000)
      return () => window.clearInterval(timer)
    }
    thinkStartRef.current = null
    setThinkSeconds(0)
    return undefined
  }, [isThinkingNow])

  // 斜杠命令执行耗时：命令执行期间每秒刷新（整理记忆可能耗时 20 秒以上）
  const [cmdSeconds, setCmdSeconds] = useState(0)
  useEffect(() => {
    if (!commandBusy) {
      setCmdSeconds(0)
      return undefined
    }
    const started = commandBusy.startedAt
    const tick = () => setCmdSeconds(Math.max(0, Math.floor((Date.now() - started) / 1000)))
    tick()
    const timer = window.setInterval(tick, 1000)
    return () => window.clearInterval(timer)
  }, [commandBusy?.startedAt])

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

  const currentConv = conversations.find((item) => item.id === currentId)
  // 标题实时取「当前会话最新一条用户输入」而非会话列表里的旧 meta：
  // 列表刷新存在延迟，会导致标题停留在上一条用户对话上。
  // 斜杠命令与纯附件路径输入同样计入最新输入，发送/执行时标题立即刷新。
  const { currentTitle, currentTitleFull } = deriveHeaderTitle(
    messages,
    currentConv,
    commandBusy?.command,
  )

  const isEmpty = messages.length === 0 && turns.length === 0

  const settingsReady = Boolean(settings.code_project && settings.workspace)

  const activeCategory = CATEGORIES.find((item) => item.key === category) || CATEGORIES[0]

  const statusLabel =
    status === 'waiting_user' ? '等待你的回答' : running ? '生成中' : status === 'idle' ? '空闲' : status

  // 正在思考：后端在跑且不是等待用户回答
  const thinking = running && status !== 'waiting_user'

  // 斜杠命令执行中（如 /mem compaction 需要几十秒）：独立的进行中状态与耗时秒数
  const commandRunning = Boolean(commandBusy)

  // 场景胶囊只用于切换输入框占位提示，不再把场景名拼到用户消息前
  // （避免污染用户的原始输入与会话标题）；Skill 由系统提示词按描述自动匹配。
  const submitText = async (text: string) => {
    const value = text.trim()
    if (!value) return
    if (commandRunning) return
    // 斜杠命令：命中已注册/内置命令时走命令通道（/new session、/mem 等），不发给 LLM
    if (value.startsWith('/') && !running) {
      const handled = await runSlashCommand(value)
      if (handled) return
    }
    if (!settingsReady) {
      // 需求 6：未设置编码项目目录与 workspace 前不允许做任何事
      setShowSettings(true)
      return
    }
    void sendMessage(value)
  }

  // 点击右侧问题锚点：滚动到对应的用户提问位置
  const jumpToAnchor = (id: string) => {
    const stream = streamRef.current
    if (!stream) return
    const nodes = Array.from(stream.querySelectorAll<HTMLElement>('[data-anchor]'))
    const target = nodes.find((node) => node.dataset.anchor === id)
    if (!target) return
    const top =
      target.getBoundingClientRect().top -
      stream.getBoundingClientRect().top +
      stream.scrollTop -
      12
    stream.scrollTo({ top: Math.max(0, top), behavior: 'smooth' })
    setActiveAnchor(id)
  }

  // 交织渲染：用户消息与助手回合合并成一条时间线按先后顺序渲染。
  // 不能再按下标配对 messages[i] + turns[i]：会话里可能存在不属于任何用户消息的
  // 孤儿回合（例如 /new session 等命令产生的提示），此时 turns 比 messages 多，
  // 按索引配对会让每个用户气泡都配上错位的助手回复。
  type TimelineEntry =
    | { kind: 'message'; ts: string; order: number; message: ChatMessage }
    | { kind: 'turn'; ts: string; order: number; turn: Turn }

  const timeline: TimelineEntry[] = []
  for (const message of messages) {
    timeline.push({ kind: 'message', ts: message.ts || '', order: 0, message })
  }
  for (const turn of turns) {
    timeline.push({ kind: 'turn', ts: turn.startedAt || '', order: 1, turn })
  }
  // 同一时间戳时消息排在回合之前（两者来自同一个 turn_start 事件，需要稳定次序）
  timeline.sort((a, b) => {
    if (a.ts !== b.ts) return a.ts < b.ts ? -1 : 1
    return a.order - b.order
  })

  const rows: React.ReactNode[] = []
  let lastUserText = ''
  for (const entry of timeline) {
    if (entry.kind === 'message') {
      const message = entry.message
      if (message.role === 'user') {
        lastUserText = message.content
        rows.push(
          <div className="user-row" key={message.id} data-anchor={message.id}>
            <div className="user-wrap">
              {message.ts && (
                <span className="user-time" title={message.ts}>
                  {formatClock(message.ts)}
                </span>
              )}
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
      continue
    }
    const turn = entry.turn
    const promptText = lastUserText
    rows.push(
      <TurnCard
        key={turn.id}
        turn={turn}
        onRegenerate={promptText ? () => void submitText(promptText) : undefined}
      />,
    )
  }

  if (commandBusy) {
    rows.push(
      <div className="turn-card" key="__command_pending">
        <img className="turn-avatar" src="/logo.png" alt="WDClaude" />
        <div className="turn-body">
          <div className="thinking-line">
            <span className="dot-anim" />
            <span className="dot-anim" />
            <span className="dot-anim" />
            <span>正在执行命令 {commandBusy.command}… 请稍候</span>
          </div>
        </div>
      </div>,
    )
  }

  // 每个用户提问对应右侧锚点轨道上的一条横线
  const userAnchors = messages.filter((message) => message.role === 'user')
  const railAnchors = userAnchors.map((message) => ({
    id: message.id,
    text: message.content.replace(/\s+/g, ' ').trim(),
  }))

  return (
    <div className={`app-shell${resizing ? ' resizing' : ''}`}>
      {showSettings && (
        <SettingsModal
          settings={settings}
          onClose={() => setShowSettings(false)}
          onSaved={(next) => {
            setSettings(next)
            setUsername(next.username || username)
            setProjectRootState(next.code_project || '')
          }}
        />
      )}
      <div className="main-columns">
        {showSidebar && (
          <>
            <SessionList
              conversations={conversations}
              currentId={currentId}
              connection={connection}
              width={sidebarWidth}
              username={username}
              onSelect={selectConversation}
              onCreate={() => createConversation()}
              onDelete={deleteConversation}
              onCollapse={() => setShowSidebar(false)}
              onOpenSettings={() => setShowSettings(true)}
              onLogout={async () => {
                try {
                  await Rest.logout()
                } catch {
                  /* 忽略 */
                }
                setAuthed(false)
              }}
            />
            <div
              className={`resize-handle${resizing === 'left' ? ' active' : ''}`}
              title="拖动调整侧边栏宽度"
              onMouseDown={beginResize('left')}
            />
          </>
        )}

        <div className="center" data-pane="center">
          <div className="chat-header">
            {!showSidebar && (
              <button
                className="ghost"
                title="展开侧边栏"
                onClick={() => setShowSidebar(true)}
              >
                <PanelLeftOpen size={15} />
              </button>
            )}
            <span className="chat-title" title={currentTitleFull}>
              {currentTitle}
            </span>
            <span
              className={`status-pill ${running || commandRunning ? 'running' : ''}${
                thinking || commandRunning ? ' thinking' : ''
              }`}
              title={commandRunning ? `正在执行命令 ${commandBusy!.command}` : undefined}
            >
              {thinking || commandRunning ? (
                <Loader2 size={12} className="spin" />
              ) : (
                <span className={`dot ${running ? 'warn' : 'ok'}`} />
              )}
              {commandRunning
                ? `正在执行命令 ${commandBusy!.command}… ${cmdSeconds}秒`
                : thinking
                  ? `正在思考… ${thinkSeconds}秒${progress?.stage ? ` · ${progress.stage} ${Math.round(progress.pct * 100)}%` : ''}`
                  : statusLabel}
            </span>
            <span className="spacer" />
            <button
              className="new-session-btn"
              title="开启新 Session：清空模型上下文（界面历史、记忆与日志文件保留）"
              disabled={!currentId || running || commandRunning}
              onClick={() => void runCommand('/new', 'session')}
            >
              <Plus size={14} />
              New Session
            </button>
            <button
              className={`ghost ${showWorkbench ? 'active' : ''}`}
              onClick={() => setShowWorkbench((v) => !v)}
              title="切换工作台"
            >
              <PanelRight size={15} />
              工作台
            </button>
          </div>

          <div className="chat-area">
            <div className="chat-stream" ref={streamRef}>
            {isEmpty ? (
              <div className="welcome">
                <img className="welcome-logo" src="/logo.png" alt="WDClaude" />
                <h1 className="welcome-title">WDClaude，我帮你</h1>
                {!settingsReady && (
                  <div className="settings-warning">
                    请先在左下角用户名菜单中的「配置」里设置编码项目目录与工作区，否则无法开始任何任务。
                  </div>
                )}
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
                  running={running}
                  busy={commandRunning}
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

            {!isEmpty && userAnchors.length > 1 && (
              <QuestionRail
                anchors={railAnchors}
                activeId={activeAnchor}
                onJump={jumpToAnchor}
              />
            )}
          </div>

          {!isEmpty && (
            <Composer
              running={running}
              busy={commandRunning}
              commands={commands}
              onSend={submitText}
              onInterrupt={interrupt}
            />
          )}
        </div>

        {showWorkbench && (
          <>
            <div
              className={`resize-handle${resizing === 'right' ? ' active' : ''}`}
              title="拖动调整工作台宽度"
              onMouseDown={beginResize('right')}
            />
            <Workbench
              todos={todos}
              artifacts={artifacts}
              currentId={currentId}
              tokens={tokens}
              width={workbenchWidth}
            />
          </>
        )}
      </div>
    </div>
  )
}
