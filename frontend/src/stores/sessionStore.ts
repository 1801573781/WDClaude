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
  running: boolean
  socket: ConversationSocket | null

  refreshConversations: () => Promise<void>
  selectConversation: (id: string) => Promise<void>
  createConversation: (title?: string) => Promise<string | null>
  deleteConversation: (id: string) => Promise<void>
  sendMessage: (text: string) => Promise<void>
  interrupt: () => Promise<void>
  answerQuestion: (requestId: string, answer: string) => Promise<void>
}

function uid(prefix: string): string {
  return `${prefix}_${Math.random().toString(36).slice(2, 10)}`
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
  running: false,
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
      status: 'idle',
      running: false,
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
        rebuiltArtifacts = events
          .filter((ev: any) => ev?.type === 'artifact' && ev?.payload)
          .map((ev: any) => ev.payload)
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
          rebuiltArtifacts = conversation.artifacts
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
      if (event.type === 'turn_end' || event.type === 'done' || event.type === 'error') {
        set({ running: false, status: 'idle' })
      }
      if (event.type === 'todo_update') {
        set({ todos: event.payload?.items || [] })
      }
      if (event.type === 'artifact') {
        const artifact = event.payload || {}
        set({ artifacts: [...state.artifacts, artifact] })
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
    const isFirst = get().messages.length === 0 && get().turns.length === 0
    if (!id) {
      // 未选择会话时自动新建（与 DeepSeek / WorkBuddy 一致：默认可直接输入）
      id = await get().createConversation(value.slice(0, 30))
    }
    if (!id) return

    set({
      messages: [
        ...get().messages,
        { id: uid('msg'), role: 'user', content: value, ts: new Date().toISOString() },
      ],
    })

    if (isFirst) {
      try {
        await Rest.renameConversation(id, value.slice(0, 30))
        await get().refreshConversations()
      } catch {
        /* 重命名失败不影响发送 */
      }
    }

    try {
      await Rest.sendMessage(id, value)
      get().socket?.refresh()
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
