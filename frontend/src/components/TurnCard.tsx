import { useState } from 'react'
import ReactMarkdown from 'react-markdown'
import remarkGfm from 'remark-gfm'
import { Check, ChevronDown, ChevronRight, Clock, Copy } from 'lucide-react'
import ToolCard from './ToolCard'
import type { Turn, TurnItem } from '../lib/types'

const NOISE_INFO_RE = /^(Thinking-\d+,\s*(开始|结束)时间[:：]|执行\s*\d+\s*个工具)/

function isReasoning(item: TurnItem): item is Extract<TurnItem, { kind: 'reasoning' }> {
  return item.kind === 'reasoning'
}

function isText(item: TurnItem): item is Extract<TurnItem, { kind: 'text' }> {
  return item.kind === 'text'
}

function isInfo(item: TurnItem): item is Extract<TurnItem, { kind: 'info' }> {
  return item.kind === 'info'
}

function isTool(item: TurnItem): item is Extract<TurnItem, { kind: 'tool' }> {
  return item.kind === 'tool'
}

export default function TurnCard({ turn }: { turn: Turn }) {
  const [showReasoning, setShowReasoning] = useState(false)
  const [showInfo, setShowInfo] = useState(false)
  const [copied, setCopied] = useState(false)

  const reasoning = turn.items.filter(isReasoning)
  const texts = turn.items.filter(isText)
  const tools = turn.items.filter(isTool)
  const infos = turn.items.filter(isInfo).filter((item) => !NOISE_INFO_RE.test(item.text))

  const finished = Boolean(turn.endedAt)
  const seconds = turn.durationMs ? (turn.durationMs / 1000).toFixed(1) : ''
  const bodyText = texts.map((item) => item.text).join('\n\n')
  const hasBody = texts.length > 0 || tools.length > 0

  const copyAnswer = async () => {
    if (!bodyText) return
    try {
      await navigator.clipboard.writeText(bodyText)
      setCopied(true)
      window.setTimeout(() => setCopied(false), 1200)
    } catch {
      /* 剪贴板不可用时静默 */
    }
  }

  return (
    <div className="turn-card">
      <div className="turn-avatar">W</div>
      <div className="turn-body">
        {reasoning.length > 0 && (
          <div className="reasoning-wrap">
            <span className="collapsible-head" onClick={() => setShowReasoning((v) => !v)}>
              {showReasoning ? <ChevronDown size={13} /> : <ChevronRight size={13} />}
              {finished && seconds ? `已深度思考（用时 ${seconds} 秒）` : '深度思考中…'}
            </span>
            {showReasoning && (
              <div className="reasoning-body">
                {reasoning.map((item, idx) => (
                  <div key={idx}>{item.text}</div>
                ))}
              </div>
            )}
          </div>
        )}

        {texts.map((item, idx) => (
          <div className="markdown-body" key={`text_${idx}`}>
            <ReactMarkdown remarkPlugins={[remarkGfm]}>{item.text}</ReactMarkdown>
          </div>
        ))}

        {tools.length > 0 && (
          <div className="tool-stack">
            {tools.map((item) => (
              <ToolCard key={item.call_id} item={item} />
            ))}
          </div>
        )}

        {infos.length > 0 && (
          <div className="info-wrap">
            <span className="collapsible-head" onClick={() => setShowInfo((v) => !v)}>
              {showInfo ? <ChevronDown size={13} /> : <ChevronRight size={13} />}
              系统提示（{infos.length} 条）
            </span>
            {showInfo &&
              infos.map((item, idx) => (
                <div className={`info-line ${item.level}`} key={idx}>
                  {item.text}
                </div>
              ))}
          </div>
        )}

        {turn.errors.map((err, idx) => (
          <div className="error-banner" key={idx}>
            错误：{err}
          </div>
        ))}

        {!hasBody && !finished && (
          <div className="thinking-line">
            <span className="dot-anim" />
            <span className="dot-anim" />
            <span className="dot-anim" />
            <span>正在处理…</span>
          </div>
        )}

        {(bodyText || (finished && seconds)) && (
          <div className="turn-footer">
            {bodyText && (
              <button className="icon-action" title="复制回答" onClick={copyAnswer}>
                {copied ? <Check size={14} /> : <Copy size={14} />}
              </button>
            )}
            {finished && seconds && (
              <span className="turn-duration">
                <Clock size={12} />
                {seconds}s
              </span>
            )}
          </div>
        )}
      </div>
    </div>
  )
}
