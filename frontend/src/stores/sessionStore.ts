/** 会话状态存储（Zustand）：会话列表、当前会话、事件流归约。 */

import { create } from 'zustand'
import { Rest } from '../api/client'
import { ConversationSocket, type ConnectionState } from '../api/ws'
import { applyAnswer, applyEvent, rebuildTranscript } from '../lib/eventReducer'
import type { ChatMessage, Turn } from '../lib/types'

interface SessionState {
  conversations: any[]
  currentId: string | null
  authExpired: boolean
  messages: ChatMessage[]
  turns: Turn[]
  status: string
  connection: ConnectionState
  todos: any[]
  artifacts: any[]
  progress: { stage: string; pct: number } | null
  running: boolean
  commandBusy: { command: string; startedAt: number } | null
  socket: ConversationSocket | null

  refreshConversations: () => Promise<void>
  selectConversation: (id: string) => Promise<void>
  createConversation: (title?: string) => Promise<string | null>
  deleteConversation: (id: string) => Promise<void>
  sendMessage: (text: string) => Promise<void>
  interrupt: () => Promise<void>
  goHome: () => void
  answerQuestion: (requestId: string, answer: string) => Promise<void>
  runCommand: (command: string, argument?: string) => Promise<any>
  runSlashCommand: (text: string) => Promise<boolean>
  removeArtifact: (path: string) => Promise<void>
  clearArtifacts: () => Promise<void>
}

function uid(prefix: string): string {
  return `${prefix}_${Math.random().toString(36).slice(2, 10)}`
}

/** 产物路径的规范化去重键（大小写不敏感、统一正斜杠）。 */
function artifactKey(path: any): string {
  const text = String(path ?? '').trim()
  if (!text) return ''
  return text.replace(/\\/g, '/').toLowerCase()
}

/** 从产物列表移除（payload.all=true 清空全部；否则按 path/paths 匹配移除）。 */
function dropArtifacts(list: any[], payload: any): any[] {
  if (payload?.all) return []
  const keys = new Set<string>()
  const single = artifactKey(payload?.path)
  if (single) keys.add(single)
  for (const p of Array.isArray(payload?.paths) ? payload.paths : []) {
    const k = artifactKey(p)
    if (k) keys.add(k)
  }
  if (keys.size === 0) return list
  return list.filter((item) => !keys.has(artifactKey(item?.path)))
}

/** 产物时间戳（毫秒）：缺失或非法时视为 0（当作最旧）。 */
function artifactTime(item: any): number {
  const raw = item?.ts
  if (raw === undefined || raw === null || raw === '') return 0
  if (typeof raw === 'number') return Number.isFinite(raw) ? raw : 0
  const t = Date.parse(String(raw))
  return Number.isFinite(t) ? t : 0
}

/** 按时间倒序排列：最新生成/最新修改的排最上面；时间相同则后出现的在前。 */
function sortArtifactsByTimeDesc(list: any[]): any[] {
  return list
    .map((item, idx) => ({ item, idx }))
    .sort((a, b) => {
      const diff = artifactTime(b.item) - artifactTime(a.item)
      return diff !== 0 ? diff : b.idx - a.idx
    })
    .map((x) => x.item)
}

/** 按路径合并产物列表：已存在则原地更新，不存在才追加，最后按时间倒序排列。 */
function mergeArtifact(list: any[], artifact: any): any[] {
  const key = artifactKey(artifact?.path)
  const next = [...list]
  if (key) {
    const index = next.findIndex((item) => artifactKey(item?.path) === key)
    if (index >= 0) {
      next[index] = { ...next[index], ...artifact }
      return sortArtifactsByTimeDesc(next)
    }
  }
  next.push(artifact)
  return sortArtifactsByTimeDesc(next)
}

export const useSessionStore = create<SessionState>((set, get) => ({
  conversations: [],
  currentId: null,
  authExpired: false,
  messages: [],
  turns: [],
  status: 'idle',
  connection: 'closed',
  todos: [],
  artifacts: [],
  progress: null,
  running: false,
  commandBusy: null,
  socket: null,

  refreshConversations: async () => {
    try {
      const data = await Rest.listConversations()
      set({ conversations: data.items || [] })
    } catch {
      /* 忽略：未登录时由上层处理 */
    }
  },

  selectConversation: async (id: string) => {
    const previous = get().socket
    previous?.close()

    set({
      currentId: id,
      messages: [],
      turns: [],
      todos: [],
      artifacts: [],
      progress: null,
      status: 'idle',
      running: false,
      commandBusy: null,
    })

    // 先拉事件日志重建历史（含助手回答/工具调用/思考），再从 last_seq 建立连接，
    // 避免 attach 回放与历史重建互相覆盖（重复或丢失历史回答）。
    const history: ChatMessage[] = []
    let rebuiltTurns: Turn[] = []
    let rebuiltArtifacts: any[] = []
    let lastSeq = 0
    try {
      const data = await Rest.events(id, 0)
      const events = Array.isArray(data?.events) ? data.events : []
      lastSeq = Number(data?.last_seq ?? 0) || 0
      if (events.length > 0) {
        const rebuilt = rebuildTranscript(events)
        history.push(...rebuilt.messages)
        rebuiltTurns = rebuilt.turns
        for (const ev of events) {
          if (ev?.type === 'artifact' && ev?.payload) {
            rebuiltArtifacts = mergeArtifact(rebuiltArtifacts, ev.payload)
          } else if (ev?.type === 'artifact_removed' && ev?.payload) {
            rebuiltArtifacts = dropArtifacts(rebuiltArtifacts, ev.payload)
          }
        }
      }
    } catch (error: any) {
      // 401 表示登录态已失效：直接回到登录页，不再建立 WebSocket
      if (error?.status === 401) {
        set({ authExpired: true })
        return
      }
      /* 其他失败不阻塞连接 */
    }
    if (history.length === 0) {
      try {
        const record = await Rest.getConversation(id)
        const conversation = record.conversation || {}
        for (const message of conversation.messages || []) {
          history.push({
            id: uid('msg'),
            role: message.role === 'assistant' ? 'assistant' : message.role === 'system' ? 'system' : 'user',
            content: String(message.content ?? ''),
            ts: message.ts,
          })
        }
        if (rebuiltArtifacts.length === 0 && Array.isArray(conversation.artifacts)) {
          // 旧会话记录里可能已存了同路径的重复产物，展示前再按路径合并一次
          rebuiltArtifacts = conversation.artifacts.reduce(
            (acc: any[], item: any) => mergeArtifact(acc, item),
            [] as any[],
          )
        }
      } catch {
        /* 会话记录读取失败不阻塞连接 */
      }
    }
    if (get().currentId !== id) return
    set({ messages: history, turns: rebuiltTurns, artifacts: rebuiltArtifacts })

    const socket = new ConversationSocket(id)
    socket.onState((connection) => set({ connection }))
    // 登录态失效（服务端重启 / Token 过期）时停止重连并回到登录页
    socket.onAuthError(() => set({ authExpired: true, running: false, status: 'idle' }))
    socket.on((event) => {
      const state = get()
      if (state.currentId !== id) return
      if (event.type === 'status') {
        const phase = String(event.payload?.phase ?? '')
        if (phase === 'thinking_start' || phase === 'thinking_end') {
          // 轮次边界（Thinking-N 开始/结束）：交给归约器记录到 turn 上，
          // 用于界面识别当前在第几轮；不改变会话的 running 状态。
          set({ turns: applyEvent([...state.turns], event) })
          return
        }
        set({
          status: phase,
          running: phase === 'running',
        })
        return
      }
      if (event.type === 'turn_start') {
        set({ running: true, status: 'running' })
      }
      if (event.type === 'user_message') {
        const content = String(event.payload?.content ?? '')
        if (content) {
          set({
            messages: [
              ...state.messages,
              { id: uid('msg'), role: 'user', content, ts: event.ts },
            ],
          })
        }
      }
      if (event.type === 'turn_end' || event.type === 'done' || event.type === 'error') {
        set({ running: false, status: 'idle', progress: null })
      }
      if (event.type === 'progress') {
        const stage = String(event.payload?.stage ?? '')
        // 空 stage 表示阶段结束（如视频证据处理完毕），清空进度回到耗时显示
        set({
          progress: stage
            ? { stage, pct: Number(event.payload?.pct ?? 0) || 0 }
            : null,
        })
      }
      if (event.type === 'todo_update') {
        set({ todos: event.payload?.items || [] })
      }
      if (event.type === 'artifact') {
        const artifact = event.payload || {}
        // 同一路径只保留一条（原地修改类工具有效刷新列表项，不再堆出重复行）
        set({ artifacts: mergeArtifact(state.artifacts, artifact) })
      }
      if (event.type === 'ask_user') {
        // 等待用户回答：归约器会把提问挂到 turn 上并置 waitingUser。
        // 同时把会话状态置为 waiting，避免界面误显示"生成中"。
        set({ status: 'waiting_user' })
      }
      if (event.type === 'answer_ack') {
        set({ status: state.running ? 'running' : 'idle' })
      }
      const nextTurns = applyEvent([...state.turns], event)
      set({ turns: nextTurns })
    })
    socket.connect(lastSeq)

    set({ socket })
  },

  createConversation: async (title?: string) => {
    const state = get()
    // 当前会话尚无任何内容时直接复用，避免重复堆积空的“新会话”
    if (!title && state.currentId && state.messages.length === 0 && state.turns.length === 0) {
      return state.currentId
    }
    try {
      const data = await Rest.createConversation(title || '新会话')
      await get().refreshConversations()
      await get().selectConversation(data.id)
      return data.id
    } catch {
      return null
    }
  },

  deleteConversation: async (id: string) => {
    await Rest.deleteConversation(id)
    await get().refreshConversations()
    if (get().currentId === id) {
      get().socket?.close()
      set({ currentId: null, messages: [], turns: [], todos: [], artifacts: [], status: 'idle', running: false, socket: null })
      const list = get().conversations
      if (list.length > 0) {
        await get().selectConversation(list[0].id)
      }
    }
  },

  sendMessage: async (text: string) => {
    const value = text.trim()
    if (!value) return

    let id = get().currentId
    if (!id) {
      // 未选择会话时自动新建（与 DeepSeek / WorkBuddy 一致：默认可直接输入）
      id = await get().createConversation()
    }
    if (!id) return

    set({
      messages: [
        ...get().messages,
        { id: uid('msg'), role: 'user', content: value, ts: new Date().toISOString() },
      ],
    })

    try {
      await Rest.sendMessage(id, value)
      get().socket?.refresh()
      // 首条消息后后端会用 LLM 总结生成会话标题（参考 DeepSeek 的做法）：
      // 刷新列表，让侧边栏与顶栏同步到总结标题
      await get().refreshConversations()
    } catch (error: any) {
      set({
        turns: applyEvent([...get().turns], {
          type: 'error',
          payload: { message: error?.message || '发送失败' },
        }),
      })
    }
  },

  interrupt: async () => {
    const id = get().currentId
    if (!id) return
    // 等待中的提问会被服务端按「中断」结束等待，这里同步清掉等待态与状态徽章，
    // 避免界面停留在"等你回答"而任务其实已经停了。
    const turns = [...get().turns]
    for (const turn of turns) {
      for (const item of turn.items) {
        if (item.kind === 'ask_user' && !item.answered) {
          item.answer = '（已停止）'
          item.answered = true
        }
      }
      if (turn.waitingUser) {
        turn.waitingUser = false
      }
    }
    set({ turns, status: get().running ? 'running' : 'idle' })
    try {
      await Rest.interrupt(id)
    } catch {
      /* 忽略 */
    }
  },

  goHome: () => {
    // 回到首页（欢迎页）：断开当前会话连接并清空展示状态，不删除会话记录
    get().socket?.close()
    set({
      currentId: null,
      messages: [],
      turns: [],
      todos: [],
      artifacts: [],
      progress: null,
      status: 'idle',
      running: false,
      commandBusy: null,
      socket: null,
    })
  },

  runCommand: async (command: string, argument = '') => {
    const id = get().currentId
    if (!id) return null
    const display = (command + (argument.trim() ? ` ${argument.trim()}` : '')).trim()
    // 有些命令（如 /mem compaction）后端要跑几十秒才返回，期间必须有可见的“在干活”提示
    set({ commandBusy: { command: display, startedAt: Date.now() } })
    try {
      const result = await Rest.runCommand(id, command, argument)
      get().socket?.refresh()
      return result
    } catch (error: any) {
      set({
        turns: applyEvent([...get().turns], {
          type: 'error',
          payload: { message: error?.message || '命令执行失败' },
        }),
      })
      return null
    } finally {
      set({ commandBusy: null })
    }
  },

  /** 输入框斜杠命令：命中已注册命令则走命令通道（不必发给 LLM），未命中返回 false。 */
  runSlashCommand: async (text: string) => {
    const raw = text.trim()
    if (!raw.startsWith('/')) return false
    let names: string[] = []
    try {
      const data = await Rest.commands()
      names = Array.isArray(data?.commands) ? data.commands : []
    } catch {
      names = []
    }
    // 先长后短匹配，避免 "/new session" 被 "/new" 截断（与后端分发器一致）
    const sorted = [...names].filter(Boolean).sort((a, b) => b.length - a.length)
    for (const name of sorted) {
      if (raw === name || raw.startsWith(`${name} `)) {
        const argument = raw === name ? '' : raw.slice(name.length).trim()
        await get().runCommand(name, argument)
        // /new session：先重置上一个会话的模型上下文（后端 new_session），
        // 再真正新建一个会话并切换过去，而不是只弹一行提示留在旧会话里
        if (name === '/new session' || name === '/new') {
          await get().createConversation()
        }
        return true
      }
    }
    return false
  },

  /** 移除单条产物记录（仅列表记录，不删除磁盘文件）。 */
  removeArtifact: async (path: string) => {
    const id = get().currentId
    if (!id || !path) return
    try {
      await Rest.removeArtifact(id, path)
      set({ artifacts: dropArtifacts(get().artifacts, { path }) })
    } catch {
      /* 失败保持列表不变，等待服务端事件同步 */
    }
  },

  /** 清空全部产物记录（仅列表记录，不删除磁盘文件）。 */
  clearArtifacts: async () => {
    const id = get().currentId
    if (!id) return
    try {
      await Rest.clearArtifacts(id)
      set({ artifacts: [] })
    } catch {
      /* 忽略 */
    }
  },

  answerQuestion: async (requestId: string, answer: string) => {
    const id = get().currentId
    if (!id) return
    // 先把回答落到本地回合（界面立刻收起交互面板），再提交给服务端
    set({ turns: applyAnswer([...get().turns], requestId, answer) })
    try {
      await Rest.answer(id, requestId, answer)
    } catch {
      // REST 失败（例如鉴权过期）时改走 WebSocket 再提交一次；两者都失败保持静默
      const socket = get().socket
      try {
        socket?.answer(requestId, answer)
      } catch {
        /* 忽略 */
      }
    }
  },
}))
