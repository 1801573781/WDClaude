import { useEffect, useMemo, useRef, useState, useSyncExternalStore } from 'react'
import { ArrowUp, FileText, Loader2, Mic, Paperclip, Square, Video, X } from 'lucide-react'
import { Rest } from '../api/client'
import {
  getRecorderSnapshot,
  setRecordingCompletedHandler,
  startAudioRecording,
  startScreenRecording,
  stopRecording,
  subscribeRecorder,
} from '../lib/screenRecorder'
import { useDraftStore } from '../stores/draftStore'

interface Props {
  running: boolean
  busy?: boolean
  onSend: (text: string) => void
  onInterrupt: () => void
  commands: string[]
  placeholder?: string
  hero?: boolean
}

interface Attachment {
  id: string
  name: string
  displayName: string
  path: string
  size: number
  kind: 'image' | 'audio' | 'other'
}

const DEFAULT_PLACEHOLDER = '给 WDClaude 发送消息，Enter 发送，Shift+Enter 换行，输入 / 调用命令'
const IMAGE_NAME_RE = /\.(png|jpe?g|gif|webp|bmp|svg)$/i
const VIDEO_NAME_RE = /\.(webm|mp4|mov|mkv)$/i
const AUDIO_NAME_RE = /\.(wav|mp3|m4a|flac|ogg|weba)$/i

/** 同名附件统一编号：只有一个时保持原名，出现多个同名文件时按 image1.png、image2.png … 区分展示。 */
function renumberDisplayNames(items: Attachment[]): Attachment[] {
  const groups = new Map<string, number>()
  for (const item of items) {
    const key = item.name.toLowerCase()
    groups.set(key, (groups.get(key) || 0) + 1)
  }
  const counters = new Map<string, number>()
  return items.map((item) => {
    const key = item.name.toLowerCase()
    if ((groups.get(key) || 0) === 1) {
      return item.displayName === item.name ? item : { ...item, displayName: item.name }
    }
    const index = (counters.get(key) || 0) + 1
    counters.set(key, index)
    const dot = item.name.lastIndexOf('.')
    const base = dot > 0 ? item.name.slice(0, dot) : item.name
    const ext = dot > 0 ? item.name.slice(dot) : ''
    return { ...item, displayName: `${base}${index}${ext}` }
  })
}

export default function Composer({
  running,
  busy = false,
  onSend,
  onInterrupt,
  commands,
  placeholder = DEFAULT_PLACEHOLDER,
  hero = false,
}: Props) {
  // 输入草稿保存在 Composer 自身：若放在 App 顶层，每次按键都会触发整个 App 重渲染，
  // 重建全部对话时间线（Timeline / TurnCard / Workbench），导致打字明显卡顿。
  const [value, setValue] = useState('')
  const onChange = setValue
  const ref = useRef<HTMLTextAreaElement>(null)
  const fileInputRef = useRef<HTMLInputElement>(null)
  const [dragging, setDragging] = useState(false)
  const [uploading, setUploading] = useState('')
  const [uploadingLabel, setUploadingLabel] = useState('上传中')
  const dragDepth = useRef(0)
  const [attachments, setAttachments] = useState<Attachment[]>([])
  const [preview, setPreview] = useState<Attachment | null>(null)
  // 命令补全弹层：当前高亮项（默认第一项）、Esc 关闭标记
  const [hintIndex, setHintIndex] = useState(0)
  const [hintDismissed, setHintDismissed] = useState(false)
  const hintPopRef = useRef<HTMLDivElement>(null)
  // 录屏状态提升到模块级单例（../lib/screenRecorder）：
  // 新建/切换会话或回到欢迎页时输入框会卸载重建，若状态留在组件里，
  // 「停止录屏」按钮就会随卸载丢失，而 MediaRecorder 仍在后台继续录制。
  const rec = useSyncExternalStore(subscribeRecorder, getRecorderSnapshot)
  const recording = rec.recording
  const recSeconds = rec.seconds
  // 技能「试一试」通过草稿 store 注入指令模板（只订阅 seq，避免整体重渲染）
  const draftSeq = useDraftStore((s) => s.seq)
  const lastDraftSeqRef = useRef(0)
  useEffect(() => {
    if (!draftSeq || draftSeq === lastDraftSeqRef.current) return
    lastDraftSeqRef.current = draftSeq
    const incoming = useDraftStore.getState().text
    if (!incoming) return
    setValue((prev) => (prev.trim() ? `${prev}\n${incoming}` : incoming))
    window.setTimeout(() => {
      const el = ref.current
      if (el) {
        el.focus()
        el.style.height = 'auto'
        el.style.height = `${Math.min(el.scrollHeight, 180)}px`
      }
    }, 0)
  }, [draftSeq])

  // 登记上传回调：录制结束后文件优先交给当前挂载的输入框上传，未挂载则暂存待补传
  useEffect(() => {
    setRecordingCompletedHandler((files) => {
      void uploadFiles(files)
    })
    return () => setRecordingCompletedHandler(null)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  /** 上传拖入/粘贴的文件，成功后以附件卡片展示（不再把原始路径塞进输入框）。 */
  const uploadFiles = async (files: FileList | File[] | null) => {
    if (!files) return
    const list = Array.from(files).filter((f) => f && f.name)
    if (list.length === 0) return
    // 录屏/录音文件进入音视频处理管线，提示语用「正在生成中」而不是「正在上传」
    const isMedia = list.every((f) => VIDEO_NAME_RE.test(f.name) || AUDIO_NAME_RE.test(f.name))
    setUploading(
      isMedia
        ? list.length === 1
          ? list[0].name
          : `${list.length} 个媒体文件`
        : list.length === 1
          ? list[0].name
          : `${list.length} 个文件`,
    )
    setUploadingLabel(isMedia ? '正在生成中' : '上传中')
    const added: Attachment[] = []
    const failures: string[] = []
    for (const file of list) {
      try {
        const result = await Rest.uploadFile(file)
        const name = result.name || file.name
        added.push({
          id: `${Date.now()}_${Math.random().toString(36).slice(2, 8)}`,
          name,
          displayName: name,
          path: result.path,
          size: result.size,
          kind: IMAGE_NAME_RE.test(name) ? 'image' : AUDIO_NAME_RE.test(name) ? 'audio' : 'other',
        })
      } catch (error: any) {
        failures.push(`${file.name}：${error?.message || '上传失败'}`)
      }
    }
    setUploading('')
    if (added.length > 0) {
      setAttachments((prev) => renumberDisplayNames([...prev, ...added]))
      window.setTimeout(() => ref.current?.focus(), 0)
    }
    if (failures.length > 0) {
      window.alert(`上传失败：\n${failures.join('\n')}`)
    }
  }

  const removeAttachment = (id: string) => {
    setAttachments((prev) => renumberDisplayNames(prev.filter((item) => item.id !== id)))
  }

  /** 把附件路径拼到消息文本末尾（保持与原有「路径写入消息」的后端契约一致）。 */
  const composeOutgoing = (text: string): string => {
    const trimmed = text.trim()
    if (attachments.length === 0) return trimmed
    const paths = attachments.map((item) => item.path).join(' ')
    return trimmed ? `${trimmed}\n${paths}` : paths
  }

  const formatSize = (size: number): string => {
    if (!size) return ''
    if (size >= 1024 * 1024) return `${(size / 1024 / 1024).toFixed(1)} MB`
    if (size >= 1024) return `${(size / 1024).toFixed(1)} KB`
    return `${size} B`
  }

  // 斜杠命令补全：输入以 / 开头时，列出所有前缀匹配的命令
  // （包含 "/new session"、"/mem show" 这类含空格的命令与子命令）
  const hint = useMemo(() => {
    if (hintDismissed) return []
    const trimmed = value.trimStart()
    if (!trimmed.startsWith('/')) return []
    const query = trimmed.toLowerCase()
    const matched = commands.filter((c) => c.toLowerCase().startsWith(query))
    // 精确命中某条命令时不再弹出（用户已选定，正在输入参数或准备回车执行）
    if (matched.length === 1 && matched[0].toLowerCase() === query) return []
    return matched.slice(0, 12)
  }, [value, commands, hintDismissed])

  // 输入变化时高亮回到第一项（顶部命令默认选中），并恢复被 Esc 关闭的弹层
  useEffect(() => {
    setHintIndex(0)
    setHintDismissed(false)
  }, [value])

  const activeHintIndex = hint.length > 0 ? Math.min(hintIndex, hint.length - 1) : 0

  // 高亮项滚动到可见区域（列表高度超出弹层时）
  useEffect(() => {
    const pop = hintPopRef.current
    if (!pop) return
    const active = pop.querySelector<HTMLElement>('.command-item.active')
    active?.scrollIntoView({ block: 'nearest' })
  }, [hint, activeHintIndex])

  useEffect(() => {
    const el = ref.current
    if (!el) return
    el.style.height = 'auto'
    el.style.height = `${Math.min(el.scrollHeight, 180)}px`
  }, [value])

  // 拖到页面其他区域时，阻止浏览器直接打开文件（否则页面会被替换）
  useEffect(() => {
    const hasFiles = (event: DragEvent) => Boolean(event.dataTransfer?.types?.includes('Files'))
    const onWindowDragOver = (event: DragEvent) => {
      if (hasFiles(event)) event.preventDefault()
    }
    const onWindowDrop = (event: DragEvent) => {
      if (hasFiles(event)) event.preventDefault()
    }
    window.addEventListener('dragover', onWindowDragOver)
    window.addEventListener('drop', onWindowDrop)
    return () => {
      window.removeEventListener('dragover', onWindowDragOver)
      window.removeEventListener('drop', onWindowDrop)
    }
  }, [])

  const submit = () => {
    const text = composeOutgoing(value)
    if (!text || running || busy) return
    onSend(text)
    onChange('')
    setAttachments([])
    setPreview(null)
  }

  const applyHint = (item: string) => {
    onChange(`${item} `)
    setHintIndex(0)
    window.setTimeout(() => ref.current?.focus(), 0)
  }

  const handleKeyDown = (event: React.KeyboardEvent<HTMLTextAreaElement>) => {
    // 补全弹层打开时：上下键移动高亮，Enter/Tab 采用当前高亮项，Esc 关闭
    if (hint.length > 0) {
      if (event.key === 'ArrowDown') {
        event.preventDefault()
        setHintIndex((i) => (i + 1) % hint.length)
        return
      }
      if (event.key === 'ArrowUp') {
        event.preventDefault()
        setHintIndex((i) => (i - 1 + hint.length) % hint.length)
        return
      }
      if (event.key === 'Tab' || (event.key === 'Enter' && !event.shiftKey)) {
        event.preventDefault()
        applyHint(hint[activeHintIndex] || hint[0])
        return
      }
      if (event.key === 'Escape') {
        event.preventDefault()
        setHintDismissed(true)
        return
      }
    }
    if (event.key === 'Enter' && !event.shiftKey) {
      event.preventDefault()
      submit()
    }
  }

  const handleDragEnter = (event: React.DragEvent) => {
    if (!event.dataTransfer?.types?.includes('Files')) return
    event.preventDefault()
    dragDepth.current += 1
    setDragging(true)
  }

  const handleDragOver = (event: React.DragEvent) => {
    if (!event.dataTransfer?.types?.includes('Files')) return
    event.preventDefault()
    event.dataTransfer.dropEffect = 'copy'
  }

  const handleDragLeave = (event: React.DragEvent) => {
    if (!event.dataTransfer?.types?.includes('Files')) return
    dragDepth.current = Math.max(0, dragDepth.current - 1)
    if (dragDepth.current === 0) setDragging(false)
  }

  const handleDrop = (event: React.DragEvent) => {
    if (!event.dataTransfer?.files?.length) return
    event.preventDefault()
    dragDepth.current = 0
    setDragging(false)
    void uploadFiles(event.dataTransfer.files)
  }

  const handlePaste = (event: React.ClipboardEvent<HTMLTextAreaElement>) => {
    const files = event.clipboardData?.files
    if (files && files.length > 0) {
      event.preventDefault()
      void uploadFiles(files)
    }
  }

  return (
    <div
      className={`composer${hero ? ' hero' : ''}${dragging ? ' dragging' : ''}`}
      onDragEnter={handleDragEnter}
      onDragOver={handleDragOver}
      onDragLeave={handleDragLeave}
      onDrop={handleDrop}
    >
      <div className="composer-inner">
        {hint.length > 0 && (
          <div className="command-pop" ref={hintPopRef}>
            {hint.map((item, index) => (
              <div
                key={item}
                className={`command-item${index === activeHintIndex ? ' active' : ''}`}
                onMouseEnter={() => setHintIndex(index)}
                onClick={() => applyHint(item)}
              >
                {item}
              </div>
            ))}
          </div>
        )}

        <div className="composer-box">
          {attachments.length > 0 && (
            <div className="attach-row">
              {attachments.map((item) => (
                <div
                  className={`attach-card${item.kind === 'image' ? ' image' : ''}`}
                  key={item.id}
                  title={item.path}
                  onClick={() => item.kind === 'image' && setPreview(item)}
                >
                  {item.kind === 'image' ? (
                    <img
                      className="attach-thumb"
                      src={Rest.artifactDownloadUrl(item.path)}
                      alt={item.displayName}
                    />
                  ) : (
                    <span className="attach-icon">
                      {item.kind === 'audio' ? <Mic size={18} /> : <FileText size={18} />}
                    </span>
                  )}
                  <span className="attach-meta">
                    <span className="attach-name">{item.displayName}</span>
                    <span className="attach-size">{formatSize(item.size)}</span>
                  </span>
                  <button
                    className="attach-remove"
                    title="移除"
                    onClick={(event) => {
                      event.stopPropagation()
                      removeAttachment(item.id)
                    }}
                  >
                    <X size={12} />
                  </button>
                </div>
              ))}
            </div>
          )}

          {preview && (
            <div className="attach-preview" onClick={() => setPreview(null)}>
              <img src={Rest.artifactDownloadUrl(preview.path)} alt={preview.displayName} />
              <div className="attach-preview-name">{preview.displayName}</div>
            </div>
          )}

          <div className="composer-row">
            <textarea
              ref={ref}
              value={value}
              placeholder={placeholder}
              onChange={(event) => onChange(event.target.value)}
              onKeyDown={handleKeyDown}
              onPaste={handlePaste}
              rows={1}
            />
            <input
              ref={fileInputRef}
              type="file"
              multiple
              className="composer-file-input"
              onChange={(event) => {
                void uploadFiles(event.target.files)
                event.target.value = ''
              }}
            />
            <div className="composer-tools">
            <button
              className="icon-btn attach-btn"
              title="添加文件（也可以把文件直接拖进来）"
              onClick={() => fileInputRef.current?.click()}
            >
              {uploading ? <Loader2 size={16} className="spin" /> : <Paperclip size={16} />}
            </button>
            {recording ? (
              <button
                className="icon-btn rec-stop-btn"
                title={rec.mode === 'audio' ? '停止录音' : '停止录屏'}
                onClick={stopRecording}
              >
                <Square size={12} fill="currentColor" />
                <span className="rec-stop-text">{rec.mode === 'audio' ? '停止录音' : '停止录屏'}</span>
              </button>
            ) : (
              <>
                <button
                  className="icon-btn attach-btn"
                  title="录制屏幕（可选整个屏幕/窗口，可带人声）"
                  onClick={() => void startScreenRecording()}
                >
                  <Video size={16} />
                </button>
                <button
                  className="icon-btn attach-btn"
                  title="录制音频（仅录音，不录屏）"
                  onClick={() => void startAudioRecording()}
                >
                  <Mic size={16} />
                </button>
              </>
            )}
            {recording && (
              <span className="composer-uploading">
                {rec.mode === 'audio' ? '录音中' : '录屏中'}：{recSeconds}秒
              </span>
            )}
            {uploading && (
              <span className="composer-uploading">
                {uploadingLabel}
                {uploadingLabel === '正在生成中' ? '' : `：${uploading}`}
              </span>
            )}
            {running ? (
              <button className="icon-btn stop-btn" title="停止生成" onClick={onInterrupt}>
                <Square size={14} fill="currentColor" />
              </button>
            ) : (
              <button
                className="icon-btn send-btn"
                title="发送"
                disabled={(!value.trim() && attachments.length === 0) || recording || busy}
                onClick={submit}
              >
                <ArrowUp size={17} />
              </button>
            )}
            </div>
          </div>
        </div>
        <div className="composer-hint">
          {hero ? 'Enter 发送 / Shift+Enter 换行 · 内容由 AI 生成，请仔细甄别' : '内容由 AI 生成，请仔细甄别'}
        </div>
      </div>
    </div>
  )
}
