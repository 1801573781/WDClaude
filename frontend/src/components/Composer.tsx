import { useEffect, useMemo, useRef, useState } from 'react'
import { ArrowUp, Square } from 'lucide-react'

interface Props {
  value: string
  onChange: (value: string) => void
  running: boolean
  onSend: (text: string) => void
  onInterrupt: () => void
  commands: string[]
  placeholder?: string
  hero?: boolean
}

const DEFAULT_PLACEHOLDER = '给 WDClaude 发送消息，Enter 发送，Shift+Enter 换行，输入 / 调用命令'

export default function Composer({
  value,
  onChange,
  running,
  onSend,
  onInterrupt,
  commands,
  placeholder = DEFAULT_PLACEHOLDER,
  hero = false,
}: Props) {
  const ref = useRef<HTMLTextAreaElement>(null)

  const hint = useMemo(() => {
    const trimmed = value.trimStart()
    if (trimmed.startsWith('/') && !trimmed.includes(' ')) {
      return commands.filter((c) => c.startsWith(trimmed)).slice(0, 8)
    }
    return []
  }, [value, commands])

  useEffect(() => {
    const el = ref.current
    if (!el) return
    el.style.height = 'auto'
    el.style.height = `${Math.min(el.scrollHeight, 180)}px`
  }, [value])

  const submit = () => {
    const text = value.trim()
    if (!text || running) return
    onSend(text)
    onChange('')
  }

  const handleKeyDown = (event: React.KeyboardEvent<HTMLTextAreaElement>) => {
    if (event.key === 'Enter' && !event.shiftKey) {
      event.preventDefault()
      submit()
    }
  }

  return (
    <div className={`composer${hero ? ' hero' : ''}`}>
      <div className="composer-inner">
        {hint.length > 0 && (
          <div className="command-pop">
            {hint.map((item) => (
              <div
                key={item}
                className="command-item"
                onClick={() => {
                  onChange(`${item} `)
                  ref.current?.focus()
                }}
              >
                {item}
              </div>
            ))}
          </div>
        )}

        <div className="composer-box">
          <textarea
            ref={ref}
            value={value}
            placeholder={placeholder}
            onChange={(event) => onChange(event.target.value)}
            onKeyDown={handleKeyDown}
            rows={1}
          />
          <div className="composer-tools">
            {hero && <span className="composer-tip">Enter 发送 / Shift+Enter 换行</span>}
            {running ? (
              <button className="icon-btn stop-btn" title="停止生成" onClick={onInterrupt}>
                <Square size={14} fill="currentColor" />
              </button>
            ) : (
              <button
                className="icon-btn send-btn"
                title="发送"
                disabled={!value.trim()}
                onClick={submit}
              >
                <ArrowUp size={17} />
              </button>
            )}
          </div>
        </div>
        <div className="composer-hint">内容由 AI 生成，请仔细甄别</div>
      </div>
    </div>
  )
}
