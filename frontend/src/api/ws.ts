/** 会话事件流客户端：WebSocket 自动重连 + seq 补齐 + 心跳；
 *  WS 不可用（例如服务端未安装 websockets 库）时自动降级为 HTTP 轮询。
 */

export type WsEvent = {
  seq?: number
  ts?: string
  conversation_id?: string
  type: string
  payload?: any
}

export type ConnectionState = 'connecting' | 'open' | 'polling' | 'closed'

type Handler = (event: WsEvent) => void

const POLL_INTERVAL_MS = 800
const OPEN_TIMEOUT_MS = 4000

export class ConversationSocket {
  private ws: WebSocket | null = null
  private conversationId: string
  private handlers: Set<Handler> = new Set()
  private closedByUser = false
  private reconnectTimer: number | null = null
  private openTimer: number | null = null
  private pollTimer: number | null = null
  private polling = false
  private lastSeq = 0
  private retry = 0
  private state: ConnectionState = 'connecting'
  private stateHandler: ((state: ConnectionState) => void) | null = null
  private authHandler: (() => void) | null = null
  private authFailed = false

  constructor(conversationId: string) {
    this.conversationId = conversationId
  }

  on(handler: Handler): () => void {
    this.handlers.add(handler)
    return () => this.handlers.delete(handler)
  }

  /** 订阅连接状态变化（connecting / open / polling / closed）。 */
  onState(handler: (state: ConnectionState) => void): void {
    this.stateHandler = handler
    handler(this.state)
  }

  /** 订阅登录失效（Token 过期或被服务端重启作废）：收到后应回到登录页。 */
  onAuthError(handler: () => void): void {
    this.authHandler = handler
  }

  getLastSeq(): number {
    return this.lastSeq
  }

  connect(afterSeq = 0): void {
    this.closedByUser = false
    this.authFailed = false
    this.lastSeq = Math.max(this.lastSeq, afterSeq)
    this.setState('connecting')

    const protocol = window.location.protocol === 'https:' ? 'wss' : 'ws'
    let ws: WebSocket
    try {
      ws = new WebSocket(`${protocol}://${window.location.host}/ws/conversations/${this.conversationId}`)
    } catch {
      this.startPolling()
      return
    }
    this.ws = ws

    // WS 超时未建立（例如服务端缺 websockets 库导致升级被拒）：直接降级轮询
    this.clearOpenTimer()
    this.openTimer = window.setTimeout(() => {
      if (this.ws === ws && ws.readyState !== WebSocket.OPEN) this.startPolling()
    }, OPEN_TIMEOUT_MS)

    ws.onopen = () => {
      this.clearOpenTimer()
      this.retry = 0
      this.stopPolling()
      this.setState('open')
      ws.send(JSON.stringify({ type: 'attach', after_seq: this.lastSeq }))
    }

    ws.onmessage = (raw) => {
      let event: WsEvent
      try {
        event = JSON.parse(raw.data)
      } catch {
        return
      }
      if (event.type === 'ping' || event.type === 'pong' || event.type === 'hello') return
      if (event.type === 'replay' && Array.isArray((event as any).events)) {
        this.applyEvents((event as any).events as WsEvent[])
        return
      }
      this.applyEvents([event])
    }

    ws.onclose = (ev) => {
      this.clearOpenTimer()
      if (this.closedByUser || this.ws !== ws) return
      if (ev.code === 1008) {
        this.failAuth()
        return
      }
      // 握手阶段被拒（服务端未 accept 就 close）时浏览器只给 1006，
      // 拿不到服务端的 1008，必须先探测 /api/auth/me 才能区分“登录失效”与“后端不可用”。
      void this.handleUnexpectedClose()
    }

    ws.onerror = () => {
      /* onclose 会被触发，统一在此处理重连与轮询兜底 */
    }
  }

  /** 立即拉取一次事件（轮询兜底或发送消息后加速到达）。 */
  async pollOnce(): Promise<void> {
    if (this.closedByUser) return
    try {
      const response = await fetch(
        `/api/conversations/${this.conversationId}/events?after_seq=${this.lastSeq}`,
        { credentials: 'include' },
      )
      if (response.status === 401) {
        this.failAuth()
        return
      }
      if (!response.ok) return
      const body = await response.json()
      const data = body?.data ?? body
      const events: WsEvent[] = Array.isArray(data?.events) ? data.events : []
      if (events.length > 0) this.applyEvents(events)
    } catch {
      /* 轮询失败静默，下次再试 */
    }
  }

  /** 让 store 在发送消息后调用：轮询模式下立刻拉一次，降低延迟。 */
  refresh(): void {
    if (this.polling || !this.ws || this.ws.readyState !== WebSocket.OPEN) {
      this.pollOnce()
    }
  }

  /** 探测登录态：仅 401 视为鉴权失效，网络异常不误判。 */
  private async probeAuth(): Promise<boolean> {
    try {
      const response = await fetch('/api/auth/me', { credentials: 'include' })
      return response.status !== 401
    } catch {
      return true
    }
  }

  /** 非预期断开：先确认登录态，再决定降级轮询 + 重连，还是判定登录失效。 */
  private async handleUnexpectedClose(): Promise<void> {
    if (this.closedByUser || this.authFailed) return
    const stillAuthed = await this.probeAuth()
    if (this.closedByUser || this.authFailed) return
    if (!stillAuthed) {
      this.failAuth()
      return
    }
    this.startPolling()
    this.scheduleReconnect()
  }

  /** 登录态失效：停止重连与轮询，通知上层回到登录页。 */
  private failAuth(): void {
    if (this.authFailed) return
    this.authFailed = true
    this.closedByUser = true
    this.clearOpenTimer()
    this.stopPolling()
    if (this.reconnectTimer !== null) {
      window.clearTimeout(this.reconnectTimer)
      this.reconnectTimer = null
    }
    const ws = this.ws
    this.ws = null
    try {
      ws?.close()
    } catch {
      /* 已关闭则忽略 */
    }
    this.setState('closed')
    this.authHandler?.()
  }

  private applyEvents(events: WsEvent[]): void {
    for (const item of events) {
      if (!item || typeof item.type !== 'string') continue
      if (typeof item.seq === 'number') {
        if (item.seq <= this.lastSeq) continue
        this.lastSeq = item.seq
      }
      this.emit(item)
    }
  }

  private emit(event: WsEvent): void {
    for (const handler of this.handlers) {
      try {
        handler(event)
      } catch {
        /* 单个订阅者异常不影响其它订阅者 */
      }
    }
  }

  private setState(state: ConnectionState): void {
    if (this.state === state) return
    this.state = state
    this.stateHandler?.(state)
  }

  private startPolling(): void {
    if (this.polling || this.closedByUser) return
    this.polling = true
    this.setState('polling')
    this.pollOnce()
    this.pollTimer = window.setInterval(() => {
      this.pollOnce()
    }, POLL_INTERVAL_MS)
  }

  private stopPolling(): void {
    this.polling = false
    if (this.pollTimer !== null) {
      window.clearInterval(this.pollTimer)
      this.pollTimer = null
    }
  }

  private clearOpenTimer(): void {
    if (this.openTimer !== null) {
      window.clearTimeout(this.openTimer)
      this.openTimer = null
    }
  }

  private scheduleReconnect(): void {
    if (this.reconnectTimer !== null) return
    const delay = Math.min(8000, 500 * Math.pow(2, this.retry))
    this.retry += 1
    this.reconnectTimer = window.setTimeout(() => {
      this.reconnectTimer = null
      this.connect(this.lastSeq)
    }, delay)
  }

  send(payload: Record<string, unknown>): void {
    if (this.ws && this.ws.readyState === WebSocket.OPEN) {
      this.ws.send(JSON.stringify(payload))
    }
  }

  interrupt(): void {
    this.send({ type: 'interrupt' })
  }

  answer(requestId: string, answer: string): void {
    this.send({ type: 'answer', request_id: requestId, answer })
  }

  close(): void {
    this.closedByUser = true
    this.clearOpenTimer()
    this.stopPolling()
    if (this.reconnectTimer !== null) {
      window.clearTimeout(this.reconnectTimer)
      this.reconnectTimer = null
    }
    this.ws?.close()
    this.ws = null
    this.state = 'closed'
    this.stateHandler?.('closed')
  }
}
