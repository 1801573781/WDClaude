import { useState } from 'react'
import { MessageCircleQuestion } from 'lucide-react'
import type { AskUserItem } from '../lib/types'

interface Props {
  item: AskUserItem
  onAnswer: (requestId: string, answer: string) => void
}

/**
 * 交互提问面板：WDClaude 在任务中请求用户确认/补充信息时展示。
 * 与 CLI 的 AskUserQuestion 等价，避免 Web 端「没人能回答、任务干等」。
 */
export default function AskUserPanel({ item, onAnswer }: Props) {
  const [text, setText] = useState('')
  const choices = item.choices || []

  if (item.answered) {
    return (
      <div className="ask-panel answered">
        <div className="ask-head">
          <MessageCircleQuestion size={14} />
          <span>已提交回答</span>
        </div>
        <div className="ask-question">{item.question}</div>
        <div className="ask-answer">{item.answer || '（空）'}</div>
      </div>
    )
  }

  return (
    <div className="ask-panel pending">
      <div className="ask-head">
        <MessageCircleQuestion size={14} />
        <span>等待你的回答</span>
      </div>
      <div className="ask-question">{item.question}</div>
      {choices.length > 0 && (
        <div className="ask-choices">
          {choices.map((choice, idx) => (
            <button
              key={idx}
              className="ask-choice"
              title={`发送选项：${choice}`}
              onClick={() => onAnswer(item.request_id, choice)}
            >
              {idx + 1}. {choice}
            </button>
          ))}
        </div>
      )}
      <div className="ask-input-row">
        <input
          value={text}
          placeholder={choices.length > 0 ? '也可直接输入自定义回答' : '输入回答后回车或点击提交'}
          onChange={(event) => setText(event.target.value)}
          onKeyDown={(event) => {
            if (event.key === 'Enter' && text.trim()) {
              event.preventDefault()
              onAnswer(item.request_id, text.trim())
            }
          }}
        />
        <button
          className="primary ask-submit"
          disabled={!text.trim()}
          onClick={() => onAnswer(item.request_id, text.trim())}
        >
          提交
        </button>
      </div>
    </div>
  )
}
