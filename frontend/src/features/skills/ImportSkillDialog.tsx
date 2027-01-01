import { useRef, useState } from 'react'
import { Upload, X } from 'lucide-react'

interface Props {
  open: boolean
  busy: string
  onClose: () => void
  onImported: (file: File, overwrite: boolean) => Promise<number>
}

export default function ImportSkillDialog({ open, busy, onClose, onImported }: Props) {
  const [file, setFile] = useState<File | null>(null)
  const [overwrite, setOverwrite] = useState(false)
  const [dragging, setDragging] = useState(false)
  const [error, setError] = useState('')
  const [importing, setImporting] = useState(false)
  const inputRef = useRef<HTMLInputElement>(null)
  if (!open) return null

  const pick = (f: File | null | undefined) => {
    if (!f) return
    if (!f.name.toLowerCase().endsWith('.zip')) {
      setError('仅支持 .zip 技能包（包内需包含 SKILL.md）')
      return
    }
    setError('')
    setFile(f)
  }

  const submit = async () => {
    if (!file) {
      setError('请先选择 zip 技能包')
      return
    }
    setImporting(true)
    setError('')
    try {
      await onImported(file, overwrite)
      setFile(null)
      setOverwrite(false)
      onClose()
    } catch (e: any) {
      setError(e?.message || '导入失败')
    } finally {
      setImporting(false)
    }
  }

  return (
    <div className="sk-dialog-mask" onClick={(e) => e.target === e.currentTarget && onClose()}>
      <div className="sk-dialog">
        <div className="sk-dialog-head">
          <span>导入技能包</span>
          <button className="sk-icon-btn" title="关闭" onClick={onClose}>
            <X size={15} />
          </button>
        </div>
        <div className="sk-dialog-body">
          <div
            className={`sk-drop-zone${dragging ? ' dragging' : ''}`}
            onClick={() => inputRef.current?.click()}
            onDragOver={(e) => {
              e.preventDefault()
              setDragging(true)
            }}
            onDragLeave={() => setDragging(false)}
            onDrop={(e) => {
              e.preventDefault()
              setDragging(false)
              pick(e.dataTransfer?.files?.[0])
            }}
          >
            <Upload size={22} />
            <div className="sk-drop-title">
              {file ? file.name : '拖拽 .zip 技能包到此处，或点击选择'}
            </div>
            <div className="sk-drop-hint">技能包需包含 SKILL.md（位于包根或唯一一级目录）</div>
            <input
              ref={inputRef}
              type="file"
              accept=".zip"
              style={{ display: 'none' }}
              onChange={(e) => {
                pick(e.target.files?.[0])
                e.target.value = ''
              }}
            />
          </div>
          <label className="sk-check-row">
            <input
              type="checkbox"
              checked={overwrite}
              onChange={(e) => setOverwrite(e.target.checked)}
            />
            <span>覆盖同名项目技能（不勾选时遇重名会报错）</span>
          </label>
          {error && <div className="sk-error">{error}</div>}
        </div>
        <div className="sk-dialog-foot">
          <button className="sk-btn sk-btn-ghost" onClick={onClose}>
            取消
          </button>
          <button
            className="sk-btn sk-btn-primary"
            disabled={importing || Boolean(busy) || !file}
            onClick={() => void submit()}
          >
            {importing ? '导入中…' : '导入'}
          </button>
        </div>
      </div>
    </div>
  )
}
