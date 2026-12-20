/** 前端共享类型定义。 */

export type TurnItem =
  | { kind: 'reasoning'; text: string }
  | { kind: 'text'; text: string }
  | { kind: 'info'; text: string; level: string }
  | { kind: 'tool'; call_id: string; tool: string; params: any; result?: string; truncated?: boolean }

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
}

export interface ChatMessage {
  id: string
  role: 'user' | 'assistant' | 'system'
  content: string
  ts?: string
  turn?: Turn
}
