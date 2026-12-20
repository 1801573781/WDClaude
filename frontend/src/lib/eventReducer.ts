/** 事件流归约器：把后端事件序列归约为可渲染的回合与工具卡片。 */

import type { ChatMessage, Turn, TurnItem } from './types'

let counter = 0
function nextId(prefix: string): string {
  counter += 1
  return `${prefix}_${counter}`
}

export function emptyTurn(index: number): Turn {
  return {
    id: nextId('turn'),
    index,
    startedAt: new Date().toISOString(),
    items: [],
    todos: [],
    errors: [],
  }
}

/** 保证最后一个回合存在且处于进行中。 */
function ensureTurn(turns: Turn[]): Turn {
  const last = turns[turns.length - 1]
  if (!last || last.endedAt) {
    const turn = emptyTurn(turns.length + 1)
    turns.push(turn)
    return turn
  }
  return last
}

/** 把一条事件应用到回合列表（原地修改并返回同一数组）。 */
export function applyEvent(turns: Turn[], event: { type: string; ts?: string; payload?: any }): Turn[] {
  const type = event.type
  const payload = event.payload || {}

  switch (type) {
    case 'turn_start': {
      const turn = emptyTurn(Number(payload.turn ?? turns.length) + 1)
      turn.startedAt = event.ts || new Date().toISOString()
      turns.push(turn)
      return turns
    }

    case 'turn_end': {
      const turn = turns[turns.length - 1]
      if (turn) {
        turn.endedAt = event.ts || new Date().toISOString()
        turn.durationMs = payload.duration_ms
      }
      return turns
    }

    case 'llm_reasoning': {
      const turn = ensureTurn(turns)
      const last = turn.items[turn.items.length - 1]
      if (last && last.kind === 'reasoning') {
        last.text += String(payload.text ?? '')
      } else {
        turn.items.push({ kind: 'reasoning', text: String(payload.text ?? '') })
      }
      return turns
    }

    case 'llm_text': {
      const turn = ensureTurn(turns)
      const last = turn.items[turn.items.length - 1]
      if (last && last.kind === 'text') {
        last.text += String(payload.text ?? '')
      } else {
        turn.items.push({ kind: 'text', text: String(payload.text ?? '') })
      }
      return turns
    }

    case 'info': {
      const turn = ensureTurn(turns)
      turn.items.push({
        kind: 'info',
        text: String(payload.text ?? ''),
        level: String(payload.level ?? 'info'),
      })
      return turns
    }

    case 'tool_call': {
      const turn = ensureTurn(turns)
      turn.items.push({
        kind: 'tool',
        call_id: String(payload.call_id ?? nextId('call')),
        tool: String(payload.tool ?? ''),
        params: payload.params ?? {},
      })
      return turns
    }

    case 'tool_result': {
      const turn = ensureTurn(turns)
      const callId = String(payload.call_id ?? '')
      const tool = turn.items.find(
        (item): item is Extract<TurnItem, { kind: 'tool' }> =>
          item.kind === 'tool' && item.call_id === callId,
      )
      const result = String(payload.result ?? '')
      if (tool) {
        tool.result = result
        tool.truncated = Boolean(payload.truncated)
      } else {
        turn.items.push({
          kind: 'tool',
          call_id: callId || nextId('call'),
          tool: String(payload.tool ?? ''),
          params: payload.params ?? {},
          result,
          truncated: Boolean(payload.truncated),
        })
      }
      return turns
    }

    case 'todo_update': {
      const turn = ensureTurn(turns)
      turn.todos = Array.isArray(payload.items) ? payload.items : []
      return turns
    }

    case 'done': {
      const turn = ensureTurn(turns)
      turn.doneMessage = String(payload.message ?? '')
      turn.doneSynthetic = Boolean(payload.synthetic)
      return turns
    }

    case 'error': {
      const turn = ensureTurn(turns)
      turn.errors.push(String(payload.message ?? '执行异常'))
      return turns
    }

    default:
      return turns
  }
}

/** 把事件列表重构为「消息 + 回合」列表（用于刷新恢复）。 */
export function rebuildTranscript(events: any[]): { messages: ChatMessage[]; turns: Turn[] } {
  const messages: ChatMessage[] = []
  const turns: Turn[] = []
  for (const event of events) {
    if (event.type === 'turn_start' && event.payload?.user_message) {
      messages.push({
        id: nextId('msg'),
        role: 'user',
        content: String(event.payload.user_message),
        ts: event.ts,
      })
    }
    applyEvent(turns, event)
  }
  return { messages, turns }
}
