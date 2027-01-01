import { useState } from 'react'
import { X } from 'lucide-react'
import type { CreateSkillPayload, SkillCard } from './types'

interface Props {
  open: boolean
  busy: string
  onClose: () => void
  onSubmit: (payload: CreateSkillPayload) => Promise<SkillCard>
}

const NAME_RE = /^[a-z0-9][a-z0-9_-]{0,63}$/

const EMPTY: CreateSkillPayload = {
  name: '',
  description: '',
  icon: '🛠',
  category: '',
  instruction: '',
}

export default function CreateSkillDialog({ open, busy, onClose, onSubmit }: Props) {
  const [form, setForm] = useState<CreateSkillPayload>(EMPTY)
  const [error, setError] = useState('')
  const [saving, setSaving] = useState(false)
  if (!open) return null

  const setField = (key: keyof CreateSkillPayload, value: string) => {
    setForm({ ...form, [key]: value })
    setError('')
  }

  const validate = (): string => {
    const name = form.name.trim().toLowerCase()
    if (!NAME_RE.test(name)) {
      return '技能名需为小写字母、数字、下划线或短横线，长度 1~64（如 weekly_report）'
    }
    if (form.description.trim().length > 200) return '描述不能超过 200 个字符'
    if (form.icon.trim().length > 4) return '图标最多 4 个字符'
    if (form.category.trim().length > 20) return '分类不能超过 20 个字符'
    if (form.instruction.trim().length < 5) return '指令模板至少 5 个字符'
    if (form.instruction.trim().length > 2000) return '指令模板不能超过 2000 个字符'
    return ''
  }

  const submit = async () => {
    const message = validate()
    if (message) {
      setError(message)
      return
    }
    setSaving(true)
    setError('')
    try {
      await onSubmit({
        name: form.name.trim().toLowerCase(),
        description: form.description.trim(),
        icon: form.icon.trim() || '🛠',
        category: form.category.trim(),
        instruction: form.instruction.trim(),
      })
      setForm(EMPTY)
      onClose()
    } catch (e: any) {
      setError(e?.message || '创建失败')
    } finally {
      setSaving(false)
    }
  }

  return (
    <div className="sk-dialog-mask" onClick={(e) => e.target === e.currentTarget && onClose()}>
      <div className="sk-dialog">
        <div className="sk-dialog-head">
          <span>创建自定义技能</span>
          <button className="sk-icon-btn" title="关闭" onClick={onClose}>
            <X size={15} />
          </button>
        </div>
        <div className="sk-dialog-body">
          <label className="sk-field">
            <span>技能名称 *</span>
            <input
              value={form.name}
              placeholder="如：weekly_report"
              maxLength={64}
              onChange={(e) => setField('name', e.target.value)}
            />
          </label>
          <label className="sk-field">
            <span>描述</span>
            <input
              value={form.description}
              placeholder="一句话说明技能用途（最多 200 字）"
              maxLength={200}
              onChange={(e) => setField('description', e.target.value)}
            />
          </label>
          <div className="sk-field-row">
            <label className="sk-field">
              <span>图标（emoji）</span>
              <input
                value={form.icon}
                maxLength={4}
                onChange={(e) => setField('icon', e.target.value)}
              />
            </label>
            <label className="sk-field">
              <span>分类</span>
              <input
                value={form.category}
                placeholder="如 office / dev / data"
                maxLength={20}
                onChange={(e) => setField('category', e.target.value)}
              />
            </label>
          </div>
          <label className="sk-field">
            <span>指令模板 *</span>
            <textarea
              rows={5}
              value={form.instruction}
              placeholder={'发送给 Agent 的指令内容，用 {} 标记待补充部分。\n例如：请把 {会议记录路径} 整理成结构化会议纪要并输出行动项清单。'}
              onChange={(e) => setField('instruction', e.target.value)}
            />
          </label>
          {error && <div className="sk-error">{error}</div>}
        </div>
        <div className="sk-dialog-foot">
          <button className="sk-btn sk-btn-ghost" onClick={onClose}>
            取消
          </button>
          <button
            className="sk-btn sk-btn-primary"
            disabled={saving || Boolean(busy)}
            onClick={() => void submit()}
          >
            {saving ? '保存中…' : '保存技能'}
          </button>
        </div>
      </div>
    </div>
  )
}
