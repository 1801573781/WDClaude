import { useState } from 'react'
import { ChevronDown, ChevronUp, MessageCircleQuestion, ShieldAlert, ShieldCheck, ShieldQuestion } from 'lucide-react'
import type { AskUserItem } from '../lib/types'

interface Props {
  item: AskUserItem
  onAnswer: (requestId: string, answer: string) => void
}

interface PermissionField {
  label: string
  value: string
}

interface PermissionRequest {
  title: string
  fields: PermissionField[]
}

const PERMISSION_HEAD_RE = /^Computer Use\s*(申请操作权限|申请系统鼠标键盘权限|需要确认破坏性动作)/

/** 识别 Computer Use 授权请求文本并解析为结构化字段（非授权请求返回 null）。 */
function parsePermission(question: string): PermissionRequest | null {
  const lines = String(question || '').split(/\r?\n/)
  const head = (lines[0] || '').trim()
  const matched = PERMISSION_HEAD_RE.exec(head)
  if (!matched) return null
  const title =
    matched[1] === '需要确认破坏性动作'
      ? 'Computer Use 危险操作确认'
      : matched[1] === '申请系统鼠标键盘权限'
        ? '请求使用系统鼠标键盘'
        : 'Computer Use 权限请求'
  const fields: PermissionField[] = []
  for (const raw of lines.slice(1)) {
    const line = raw.trim()
    if (!line || line.startsWith('请选择')) continue
    const idx = line.search(/[：:]/)
    if (idx <= 0) {
      fields.push({ label: '', value: line })
      continue
    }
    fields.push({ label: line.slice(0, idx).trim(), value: line.slice(idx + 1).trim() })
  }
  if (fields.length === 0) return null
  return { title, fields }
}

/** 回答是否属于「拒绝」语义。 */
function isDeniedAnswer(answer: string): boolean {
  const text = String(answer || '').trim().toLowerCase()
  if (!text) return false
  if (['n', 'no', 'cancel', 'deny', 'abort'].includes(text)) return true
  return ['拒绝', '不允许', '不行', '不要', '取消'].some((word) => text.includes(word))
}

/**
 * 交互提问面板：WDClaude 在任务中请求用户确认/补充信息时展示。
 * 与 CLI 的 AskUserQuestion 等价，避免 Web 端「没人能回答、任务干等」。
 */
export default function AskUserPanel({ item, onAnswer }: Props) {
  const [text, setText] = useState('')
  // 已授权的权限请求默认折叠成一行，点击展开查看原始字段
  const [expanded, setExpanded] = useState(false)
  const choices = item.choices || []

  const permission = parsePermission(item.question)

  if (item.answered) {
    if (permission) {
      const denied = isDeniedAnswer(item.answer || '')
      return (
        <div className={`perm-panel answered${denied ? ' denied' : ''}${expanded ? ' expanded' : ' collapsed'}`}>
          <button
            className="perm-collapsed-row"
            title={expanded ? '收起详情' : '展开查看授权详情'}
            onClick={() => setExpanded((v) => !v)}
          >
            {denied ? <ShieldAlert size={15} /> : <ShieldCheck size={15} />}
            <span className="perm-title">{permission.title}</span>
            <span className="perm-status">{denied ? '已拒绝' : '已授权'}</span>
            <span className="perm-answer">你的选择：{item.answer || '（空）'}</span>
            <span className="perm-chevron">{expanded ? <ChevronUp size={14} /> : <ChevronDown size={14} />}</span>
          </button>
          {expanded && (
            <>
              <dl className="perm-fields">
                {permission.fields.map((field, idx) => (
                  <div className="perm-field" key={idx}>
                    {field.label && <dt>{field.label}</dt>}
                    <dd>{field.value}</dd>
                  </div>
                ))}
              </dl>
              <div className="perm-result">
                <span className="perm-result-label">你的选择</span>
                <span className="perm-result-value">{item.answer || '（空）'}</span>
              </div>
            </>
          )}
        </div>
      )
    }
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

  if (permission) {
    return (
      <div className="perm-panel pending">
        <div className="perm-head">
          <ShieldQuestion size={15} />
          <span className="perm-title">{permission.title}</span>
          <span className="perm-status">等待你的授权</span>
        </div>
        <dl className="perm-fields">
          {permission.fields.map((field, idx) => (
            <div className="perm-field" key={idx}>
              {field.label && <dt>{field.label}</dt>}
              <dd>{field.value}</dd>
            </div>
          ))}
        </dl>
        <div className="perm-choices">
          {choices.map((choice, idx) => (
            <button
              key={idx}
              className={`perm-choice${isDeniedAnswer(choice) ? ' danger' : ''}`}
              onClick={() => onAnswer(item.request_id, choice)}
            >
              {choice}
            </button>
          ))}
        </div>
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
