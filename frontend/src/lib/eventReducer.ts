/** 事件流归约器：把后端事件序列归约为可渲染的回合与工具卡片。 */

import type { ChatMessage, Turn, TurnItem } from './types'

let counter = 0
function nextId(prefix: string): string {
  counter += 1
  return `${prefix}_${counter}`
}

/** 把用户对提问的回答写回对应的 ask_user 项（取消等待态）。 */
export function applyAnswer(turns: Turn[], requestId: string, answer: string): Turn[] {
  const id = String(requestId ?? '')
  if (!id) return turns
  for (let i = turns.length - 1; i >= 0; i -= 1) {
    const turn = turns[i]
    const item = turn.items.find(
      (it): it is Extract<TurnItem, { kind: 'ask_user' }> => it.kind === 'ask_user' && it.request_id === id,
    )
    if (item) {
      item.answer = String(answer ?? '')
      item.answered = true
      turn.waitingUser = turn.items.some((it) => it.kind === 'ask_user' && !it.answered)
      return turns
    }
  }
  return turns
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

/** 记录某一步（引擎轮次 N）的起止时间：首次写入 start，之后不断刷新 end。 */
function touchStep(turn: Turn, step: number | undefined, ts?: string): void {
  const key = Number(step || 0)
  if (!Number.isFinite(key) || key <= 0) return
  const iso = ts || new Date().toISOString()
  if (!turn.stepTimes) turn.stepTimes = {}
  const record = turn.stepTimes[key] || {}
  if (!record.start) record.start = iso
  record.end = iso
  turn.stepTimes[key] = record
}

/** 保证最后一个回合存在且处于进行中。
 *  ts 用于回放历史时把新建回合的开始时间对齐到事件时间戳（而不是“现在”），
 *  否则由孤立提示产生的回合会被丢到时间线末尾，和用户消息排序时错位。 */
function ensureTurn(turns: Turn[], ts?: string): Turn {
  const last = turns[turns.length - 1]
  if (!last || last.endedAt) {
    const turn = emptyTurn(turns.length + 1)
    if (ts) turn.startedAt = ts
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
        turn.thinking = false
        turn.waitingUser = false
        // 回合已结束但提问没人回答（超时/中断）：收起面板，避免界面常驻"等待"假象
        for (const item of turn.items) {
          if (item.kind === 'ask_user' && !item.answered) {
            item.answered = true
            item.answer = item.answer || '（任务已结束，未收到回答）'
          }
        }
        // 收尾：最后一步的结束时间以 turn_end 为准
        if (turn.stepTimes) {
          const keys = Object.keys(turn.stepTimes)
            .map((k) => Number(k))
            .filter((n) => Number.isFinite(n) && n > 0)
          if (keys.length > 0) {
            const lastStep = Math.max(...keys)
            const record = turn.stepTimes[lastStep] || {}
            if (record.start) record.end = event.ts || new Date().toISOString()
            turn.stepTimes[lastStep] = record
          }
        }
      }
      return turns
    }

    case 'llm_reasoning': {
      const turn = ensureTurn(turns)
      // 按引擎轮次（Thinking-N 的 N）分组：同一轮的思考拼成一段，不同轮各自成段。
      // 历史事件从第一天起就带 payload.turn，重放旧日志也能正确还原。
      const loopTurn = payload.turn !== undefined ? Number(payload.turn) : turn.loopTurn
      const turnNo = Number.isFinite(loopTurn as number) ? (loopTurn as number) : undefined
      const last = turn.items[turn.items.length - 1]
      if (last && last.kind === 'reasoning' && last.turn === turnNo) {
        last.text += String(payload.text ?? '')
      } else {
        turn.items.push({
          kind: 'reasoning',
          text: String(payload.text ?? ''),
          turn: turnNo,
          step: Number(turnNo ?? 0) || undefined,
        })
      }
      if (turnNo !== undefined) turn.loopTurn = Number(turnNo)
      touchStep(turn, turnNo, event.ts)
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
      touchStep(turn, Number(turn.loopTurn || 0) || undefined, event.ts)
      return turns
    }

    case 'info': {
      // 斜杠命令的结果：后端在 info 的 payload 里带 command / command_ts。
      // 每条命令单独成一个回合，结果紧跟在它自己的用户气泡后面；
      // 否则所有命令的 info 都会被兜底回合吞进去、堆到最早那次命令的位置，
      // 新敲的命令看起来就像「没有反应」。
      let turn: Turn
      if (payload.command_ts) {
        turn = emptyTurn(turns.length + 1)
        turn.startedAt = event.ts || String(payload.command_ts)
        turns.push(turn)
      } else {
        turn = ensureTurn(turns, event.ts)
      }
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
        step: Number(turn.loopTurn || 0) || undefined,
      })
      touchStep(turn, Number(turn.loopTurn || 0) || undefined, event.ts)
      return turns
    }

    case 'ask_user': {
      const turn = ensureTurn(turns)
      const requestId = String(payload.request_id ?? '')
      if (requestId && turn.items.some((it) => it.kind === 'ask_user' && it.request_id === requestId)) {
        return turns
      }
      turn.items.push({
        kind: 'ask_user',
        request_id: requestId,
        question: String(payload.question ?? ''),
        choices: Array.isArray(payload.choices) ? payload.choices.map((c: any) => String(c)) : [],
        step: Number(turn.loopTurn || 0) || undefined,
      })
      turn.waitingUser = true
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
      touchStep(turn, tool?.step ?? (Number(turn.loopTurn || 0) || undefined), event.ts)
      return turns
    }

    case 'todo_update': {
      const turn = ensureTurn(turns)
      turn.todos = Array.isArray(payload.items) ? payload.items : []
      return turns
    }

    case 'answer_ack': {
      const requestId = String(payload.request_id ?? '')
      if (!requestId) return turns
      return applyAnswer(turns, requestId, String(payload.answer ?? ''))
    }

    case 'done': {
      const turn = ensureTurn(turns)
      turn.doneMessage = String(payload.message ?? '')
      turn.doneSynthetic = Boolean(payload.synthetic)
      turn.waitingUser = false
      touchStep(turn, Number(turn.loopTurn || 0) || undefined, event.ts)
      return turns
    }

    case 'error': {
      const turn = ensureTurn(turns)
      turn.errors.push(String(payload.message ?? '执行异常'))
      turn.waitingUser = false
      return turns
    }

    case 'status': {
      const turn = ensureTurn(turns)
      const phase = String(payload.phase ?? '')
      const label = String(payload.label ?? '')
      if (phase === 'thinking_start' || phase === 'thinking_end') {
        turn.thinking = phase === 'thinking_start'
        const matched = /Thinking-(\d+)/.exec(label)
        if (matched) {
          turn.loopTurn = Number(matched[1])
        }
        touchStep(turn, Number(turn.loopTurn || 0) || undefined, event.ts)
      }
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
  // 兼容旧日志：命令结果 info 以前不带 command_ts，
  // 这里把紧跟在命令 user_message 之后的第一条 info 认作它的结果补上时间戳
  let pendingCommandTs = ''
  for (const raw of events) {
    let event = raw
    if (event.type === 'turn_start' || event.type === 'turn_end') {
      pendingCommandTs = ''
    }
    if (event.type === 'user_message' && event.payload?.type === 'command') {
      pendingCommandTs = event.ts || ''
    } else if (event.type === 'info' && !event.payload?.command_ts && pendingCommandTs) {
      event = { ...event, payload: { ...(event.payload || {}), command_ts: pendingCommandTs } }
      pendingCommandTs = ''
    }
    if (event.type === 'turn_start' && event.payload?.user_message) {
      messages.push({
        id: nextId('msg'),
        role: 'user',
        content: String(event.payload.user_message),
        ts: event.ts,
      })
    } else if (event.type === 'user_message' && event.payload?.content) {
      messages.push({
        id: nextId('msg'),
        role: 'user',
        content: String(event.payload.content),
        ts: event.ts,
      })
    }
    applyEvent(turns, event)
  }
  return { messages, turns }
}
