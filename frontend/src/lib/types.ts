/** 前端共享类型定义。 */

export interface AskUserItem {
  kind: 'ask_user'
  request_id: string
  question: string
  choices: string[]
  answer?: string
  answered?: boolean
  step?: number
}

export type TurnItem =
  | { kind: 'reasoning'; text: string; turn?: number; step?: number }
  | { kind: 'text'; text: string; step?: number }
  | { kind: 'info'; text: string; level: string; step?: number }
  | {
      kind: 'tool'
      call_id: string
      tool: string
      params: any
      result?: string
      truncated?: boolean
      step?: number
    }
  | AskUserItem

export interface Turn {
  id: string
  index: number
  startedAt: string
  endedAt?: string
  durationMs?: number
  items: TurnItem[]
  doneMessage?: string
  doneSynthetic?: boolean
  todos: any[]
  errors: string[]
  /** 引擎内部轮次（Thinking-N 的 N），用于把同一轮的思考/工具归到一步 */
  loopTurn?: number
  /** 每步（引擎轮次 N）的起止时间，键为步号 */
  stepTimes?: Record<number, { start?: string; end?: string }>
  /** 是否正在等待模型响应（thinking_start 与 thinking_end 之间） */
  thinking?: boolean
  /** 正在等待用户回答问题 */
  waitingUser?: boolean
}

export interface ChatMessage {
  id: string
  role: 'user' | 'assistant' | 'system'
  content: string
  ts?: string
  turn?: Turn
}
