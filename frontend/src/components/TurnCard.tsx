import { useEffect, useRef, useState } from 'react'
import ReactMarkdown from 'react-markdown'
import remarkGfm from 'remark-gfm'
import {
  Check,
  ChevronDown,
  ChevronRight,
  Clock,
  Copy,
  Database,
  MessageCircleQuestion,
  RefreshCw,
  Share2,
  ThumbsDown,
  ThumbsUp,
  Volume2,
  VolumeX,
} from 'lucide-react'
import { Rest } from '../api/client'
import AskUserPanel from './AskUserPanel'
import ToolCard from './ToolCard'
import type { AskUserItem, Turn, TurnItem } from '../lib/types'
import { formatClock, formatDuration } from '../lib/time'
import { useSessionStore } from '../stores/sessionStore'

const NOISE_INFO_RE = /^(Thinking-\d+,\s*(开始|结束)时间[:：]|执行\s*\d+\s*个工具)/
// 纯运行提示：视觉输入通道说明等，对用户无信息量，一律不展示
const HIDDEN_INFO_RE = /^\[视觉输入\]/

function isHiddenInfo(text: string): boolean {
  return NOISE_INFO_RE.test(text) || HIDDEN_INFO_RE.test(text)
}
// 「重要结果」类提示（工具落盘、保存成功等）：从系统提示里提出来，醒目展示在正文区
const KEY_INFO_RE = /(已完成|生成成功|输出至|已保存|已写入|已导出|已修改|文件已创建)/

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

type StepGroup = {
  key: string
  step?: number
  items: TurnItem[]
}

/** 把扁平 items 按引擎轮次（step）切成若干步，保持原始时序。
 *  没有 step 的条目（说明文字、系统提示等）归入当前步；若位于最前则单独成组。 */
function groupSteps(items: TurnItem[]): StepGroup[] {
  const groups: StepGroup[] = []
  let current: StepGroup | null = null
  for (const item of items) {
    const step = 'step' in item && typeof item.step === 'number' ? item.step : undefined
    if (step !== undefined && step > 0) {
      if (!current || current.step !== step) {
        current = { key: `step_${step}_${groups.length}`, step, items: [] }
        groups.push(current)
      }
      current.items.push(item)
    } else if (current) {
      current.items.push(item)
    } else {
      const head = groups[groups.length - 1]
      if (head && head.step === undefined) {
        head.items.push(item)
      } else {
        current = { key: `head_${groups.length}`, items: [item] }
        groups.push(current)
      }
    }
  }
  return groups
}

function stepSummary(items: TurnItem[]): string {
  let reasoning = 0
  let tools = 0
  let texts = 0
  for (const item of items) {
    if (item.kind === 'reasoning') reasoning += 1
    else if (item.kind === 'tool') tools += 1
    else if (item.kind === 'text') texts += 1
  }
  const parts: string[] = []
  if (reasoning > 0) parts.push('思考')
  if (tools > 0) parts.push(`${tools} 个工具`)
  if (texts > 0) parts.push('回复')
  return parts.join(' · ') || '内容'
}

export default function TurnCard({
  turn,
  onRegenerate,
}: {
  turn: Turn
  onRegenerate?: () => void
}) {
  const [showInfo, setShowInfo] = useState(true)
  const [copied, setCopied] = useState(false)
  const [openSteps, setOpenSteps] = useState<Record<string, boolean>>({})
  const [speaking, setSpeaking] = useState(false)
  const [savedMemory, setSavedMemory] = useState(false)
  const [hintText, setHintText] = useState('')
  const [feedback, setFeedback] = useState<string>('')
  const hintTimer = useRef<number | null>(null)
  const speakingRef = useRef(false)
  const answerQuestion = useSessionStore((s) => s.answerQuestion)
  const conversationId = useSessionStore((s) => s.currentId)
  const running = useSessionStore((s) => s.running)
  const feedbackKey = `wd.feedback.${conversationId || 'local'}.${turn.index}`

  // 按会话+轮次读取已保存的反馈（点赞/点踩）
  useEffect(() => {
    try {
      setFeedback(window.localStorage.getItem(feedbackKey) || '')
    } catch {
      setFeedback('')
    }
  }, [feedbackKey])

  // 卸载时停止仍在进行的语音朗读
  speakingRef.current = speaking
  useEffect(
    () => () => {
      if (speakingRef.current) {
        try {
          window.speechSynthesis?.cancel()
        } catch {
          /* ignore */
        }
      }
    },
    [],
  )

  const flash = (text: string) => {
    setHintText(text)
    if (hintTimer.current) window.clearTimeout(hintTimer.current)
    hintTimer.current = window.setTimeout(() => setHintText(''), 1800)
  }

  // 步骤默认收起；仅展开当前仍在进行的最后一步（历史步骤不占屏）
  // 注意：归约器对 turn.items 是原地 push（可变更新），数组引用不变，
  // 若用 useMemo([turn.items]) 会一直命中缓存、新条目永远不显示。
  // 这里每轮直接重算（线性开销，可忽略）。
  // 噪声 info（Thinking-N 开始/结束时间、执行 N 个工具）在 renderItem 中会被过滤掉。
  // 归约器给 info 条目不写 step，回合开头这类噪声先于第一个 step 组到达，
  // groupSteps 会为它单独建一个「开头的说明」组，组内条目全被过滤 -> 空卡片。
  // 因此分组前剔除这些噪声，并去掉没有任何可渲染条目的组（仅含 ask_user 的组，
  // 其回答面板在步骤列表下方单独渲染）。
  const visibleItems = turn.items.filter(
    (item) => !(item.kind === 'info' && isHiddenInfo(item.text)) && item.kind !== 'ask_user',
  )
  const groups = groupSteps(visibleItems)
  const lastKey = groups.length > 0 ? groups[groups.length - 1].key : ''
  // 回合结束后默认展开「最后一个含正文回复的步骤」，否则收完所有步骤后看不到最终回答
  let answerKey = lastKey
  for (let i = groups.length - 1; i >= 0; i -= 1) {
    if (groups[i].items.some(isText)) {
      answerKey = groups[i].key
      break
    }
  }
  const isStepOpen = (group: StepGroup): boolean => {
    const explicit = openSteps[group.key]
    if (explicit !== undefined) return explicit
    return turn.endedAt ? group.key === answerKey : group.key === lastKey
  }
  const toggleStep = (group: StepGroup) => {
    setOpenSteps((prev) => ({ ...prev, [group.key]: !isStepOpen(group) }))
  }
  // 某一步的起止时间（毫秒精度，取事件时间戳），并计算该步耗时
  const stepTimeOf = (
    step?: number,
  ): { start: string; end: string; range: string; duration: string } => {
    if (step === undefined) return { start: '', end: '', range: '', duration: '' }
    const record = turn.stepTimes?.[step]
    const start = formatClock(record?.start)
    const end = formatClock(record?.end)
    const range = start && end && end !== start ? `${start} → ${end}` : start || end
    const startMs = record?.start ? new Date(record.start).getTime() : NaN
    const endMs = record?.end ? new Date(record.end).getTime() : NaN
    const duration =
      Number.isFinite(startMs) && Number.isFinite(endMs)
        ? formatDuration(Math.max(0, endMs - startMs))
        : ''
    return { start, end, range, duration }
  }

  const doneMessage = (turn.doneMessage || '').trim()
  // 只有 LLM 真正输出的 done 才展示横幅；引擎兜底的 synthetic「任务完成」不展示，
  // 避免误报成功（结果内容已在正文中）
  const texts = turn.items.filter(isText)
  const bodyText = texts.map((item) => item.text).join('\n\n')
  const showDoneBanner =
    Boolean(doneMessage) &&
    !turn.doneSynthetic &&
    doneMessage !== '任务完成' &&
    !bodyText.includes(doneMessage)
  const tools = turn.items.filter(isTool)
  const reasoningCount = turn.items.filter(isReasoning).filter((it) => Boolean(it.text.trim())).length
  const allInfos = turn.items
    .filter(isInfo)
    .filter((item) => !isHiddenInfo(item.text))
    // 完成结果已经通过横幅（或直接在正文中）呈现，不再在系统提示里重复
    .filter((item) => !doneMessage || turn.doneSynthetic || item.text.trim() !== doneMessage)

  // 关键结果（工具输出的成功信息）提到正文区直接展示，其余放进可折叠的「系统提示」
  const keyInfos = allInfos.filter((item) => item.level !== 'error' && KEY_INFO_RE.test(item.text))
  // 纯系统提示组（如命令结果回合）已在上方 step-body 平铺渲染，底部折叠区不再重复一遍
  const flatInfoItems = new Set<TurnItem>(
    groups
      .filter((group) => group.step === undefined && group.items.length > 0 && group.items.every(isInfo))
      .flatMap((group) => group.items),
  )
  const infos = allInfos.filter((item) => !keyInfos.includes(item) && !flatInfoItems.has(item))

  const finished = Boolean(turn.endedAt)
  const seconds = turn.durationMs ? (turn.durationMs / 1000).toFixed(1) : ''
  const durationText = turn.durationMs ? formatDuration(turn.durationMs) : ''
  const hasBody = texts.length > 0 || tools.length > 0 || groups.length > 0
  const askItems = turn.items.filter(
    (item): item is AskUserItem => item.kind === 'ask_user',
  )

  const renderItem = (item: TurnItem, idx: number) => {
    if (item.kind === 'reasoning') {
      return (
        <div className="reasoning-body" key={`r_${idx}`}>
          {item.text}
        </div>
      )
    }
    if (item.kind === 'text') {
      return (
        <div className="markdown-body" key={`t_${idx}`}>
          <ReactMarkdown remarkPlugins={[remarkGfm]}>{item.text}</ReactMarkdown>
        </div>
      )
    }
    if (item.kind === 'tool') {
      return <ToolCard key={item.call_id || `tool_${idx}`} item={item} />
    }
    if (item.kind === 'info') {
      if (isHiddenInfo(item.text)) return null
      return (
        <div className={`info-line ${item.level}`} key={`i_${idx}`}>
          {item.text}
        </div>
      )
    }
    if (item.kind === 'ask_user') {
      // 交互提问统一在步骤列表下方渲染，保证等待回答时一定可见
      return null
    }
    return null
  }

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

  const applyFeedback = (choice: 'up' | 'down') => {
    const next = feedback === choice ? '' : choice
    setFeedback(next)
    try {
      if (next) window.localStorage.setItem(feedbackKey, next)
      else window.localStorage.removeItem(feedbackKey)
    } catch {
      /* localStorage 不可用时仅状态生效 */
    }
    flash(next ? '感谢反馈' : '已取消反馈')
  }

  const toggleSpeak = () => {
    if (typeof window === 'undefined' || !('speechSynthesis' in window)) {
      flash('当前浏览器不支持语音朗读')
      return
    }
    if (speaking) {
      try {
        window.speechSynthesis.cancel()
      } catch {
        /* ignore */
      }
      setSpeaking(false)
      return
    }
    try {
      window.speechSynthesis.cancel()
      const utter = new SpeechSynthesisUtterance(bodyText)
      utter.lang = 'zh-CN'
      utter.onend = () => setSpeaking(false)
      utter.onerror = () => setSpeaking(false)
      window.speechSynthesis.speak(utter)
      setSpeaking(true)
    } catch {
      setSpeaking(false)
      flash('朗读失败')
    }
  }

  const shareAnswer = async () => {
    if (!bodyText) return
    const nav = navigator as Navigator & {
      share?: (data: { title?: string; text?: string }) => Promise<void>
    }
    if (typeof nav.share === 'function') {
      try {
        await nav.share({ title: 'WDClaude 回答', text: bodyText })
        flash('已分享')
        return
      } catch {
        /* 用户取消分享或不可用，退回复制 */
      }
    }
    try {
      await navigator.clipboard.writeText(bodyText)
      flash('已复制回答，可粘贴分享')
    } catch {
      flash('分享失败')
    }
  }

  const saveToMemory = async () => {
    if (!bodyText || savedMemory) return
    try {
      await Rest.memoryAdd(bodyText)
      setSavedMemory(true)
      flash('已存入记忆')
    } catch {
      flash('存入记忆失败')
    }
  }

  return (
    <div className="turn-card">
      <img className="turn-avatar" src="/logo.png" alt="WDClaude" />
      <div className="turn-body">
        <div className="step-stack">
          {groups.map((group, groupIdx) => (
            <div key={group.key} className="step-block">
              {group.step === undefined && group.items.every(isInfo) ? (
                /* 纯系统提示（如命令结果）：直接平铺，不显示可折叠的步骤头 */
                <div className="step-body">
                  {group.items.map((item, idx) => renderItem(item, idx))}
                </div>
              ) : (
                <>
                  <div className="step-row">
                    <button
                      className="collapsible-head step-head"
                      onClick={() => toggleStep(group)}
                      title="展开/收起这一段执行过程"
                    >
                      {isStepOpen(group) ? <ChevronDown size={13} /> : <ChevronRight size={13} />}
                      <span>{group.step !== undefined ? `第 ${group.step} 轮` : '开头的说明'}</span>
                      {group.step !== undefined && stepTimeOf(group.step).range && (
                        <span
                          className="step-time"
                          title={`开始 ${stepTimeOf(group.step).start || '-'} / 结束 ${
                            stepTimeOf(group.step).end || '-'
                          }`}
                        >
                          {stepTimeOf(group.step).range}
                        </span>
                      )}
                      {group.step !== undefined && stepTimeOf(group.step).duration && (
                        <span className="step-duration">
                          耗时{stepTimeOf(group.step).duration}
                        </span>
                      )}
                      <span className="step-summary">{stepSummary(group.items)}</span>
                    </button>
                  </div>
                  {isStepOpen(group) && (
                    <div className="step-body">
                      {group.items.map((item, idx) => renderItem(item, idx))}
                    </div>
                  )}
                </>
              )}
              {!isStepOpen(group) && groupIdx === groups.length - 1 && !finished && (
                <div className="step-live">
                  {turn.thinking ? '深度思考中…' : turn.waitingUser ? '等待你的回答…' : '执行中…'}
                </div>
              )}
            </div>
          ))}
        </div>

        {askItems.length > 0 && (
          <div className="ask-stack">
            {askItems.map((item) => (
              <AskUserPanel
                key={item.request_id || `ask_${item.step || 0}`}
                item={item}
                onAnswer={(requestId, answer) => {
                  void answerQuestion(requestId, answer)
                }}
              />
            ))}
          </div>
        )}

        {showDoneBanner && (
          <div className="done-banner">
            <span className="done-banner-icon">✓</span>
            <span className="done-banner-text">{doneMessage}</span>
          </div>
        )}

        {keyInfos.length > 0 && (
          <div className="result-lines">
            {keyInfos.map((item, idx) => (
              <div className="result-line" key={`key_${idx}`}>
                {item.text}
              </div>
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

        {groups.length > 1 && finished && reasoningCount > 0 && (
          <div className="turn-summary-line">
            共 {groups.filter((g) => g.step !== undefined).length} 轮思考 · {tools.length} 个工具调用 · 用时 {durationText || '-'}
          </div>
        )}

        {turn.waitingUser && (
          <div className="thinking-line waiting-user">
            <MessageCircleQuestion size={13} />
            <span>等待你的回答…</span>
          </div>
        )}

        {!hasBody && !finished && (
          <div className="thinking-line">
            <span className="dot-anim" />
            <span className="dot-anim" />
            <span className="dot-anim" />
            <span>{turn.thinking ? '深度思考中…' : '正在处理…'}</span>
          </div>
        )}

        {(bodyText || (finished && seconds)) && (
          <div className="turn-footer">
            {bodyText && (
              <button className="icon-action" title="复制回答" onClick={copyAnswer}>
                {copied ? <Check size={14} /> : <Copy size={14} />}
              </button>
            )}
            {bodyText && finished && onRegenerate && (
              <button
                className="icon-action"
                title="重新生成"
                disabled={running}
                onClick={onRegenerate}
              >
                <RefreshCw size={14} />
              </button>
            )}
            {bodyText && (
              <>
                <button
                  className={`icon-action${feedback === 'up' ? ' active' : ''}`}
                  title="赞同"
                  onClick={() => applyFeedback('up')}
                >
                  <ThumbsUp size={14} />
                </button>
                <button
                  className={`icon-action${feedback === 'down' ? ' active' : ''}`}
                  title="不赞同"
                  onClick={() => applyFeedback('down')}
                >
                  <ThumbsDown size={14} />
                </button>
                <button
                  className={`icon-action${speaking ? ' active' : ''}`}
                  title={speaking ? '停止朗读' : '朗读'}
                  onClick={toggleSpeak}
                >
                  {speaking ? <VolumeX size={14} /> : <Volume2 size={14} />}
                </button>
                <button className="icon-action" title="分享" onClick={shareAnswer}>
                  <Share2 size={14} />
                </button>
                <button
                  className={`icon-action${savedMemory ? ' active' : ''}`}
                  title={savedMemory ? '已存入记忆' : '存入记忆'}
                  onClick={saveToMemory}
                >
                  <Database size={14} />
                </button>
              </>
            )}
            {finished && durationText && (
              <span className="turn-duration">
                <Clock size={12} />
                耗时{durationText}
              </span>
            )}
            {hintText && <span className="turn-toast">{hintText}</span>}
          </div>
        )}
      </div>
    </div>
  )
}
