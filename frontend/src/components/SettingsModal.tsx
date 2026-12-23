import { useEffect, useState } from 'react'
import { X } from 'lucide-react'
import { Rest } from '../api/client'

export interface DirSettings {
  username: string
  code_project: string
  workspace: string
  settings_ready?: boolean
}

interface Props {
  settings: DirSettings
  onClose: () => void
  onSaved: (next: DirSettings) => void
}

/** 「配置」弹窗：设置编码项目目录（code_project）与工作区（workspace），可修改、可删除。 */
export default function SettingsModal({ settings, onClose, onSaved }: Props) {
  const [codeProject, setCodeProject] = useState(settings.code_project || '')
  const [workspace, setWorkspace] = useState(settings.workspace || '')
  const [error, setError] = useState('')
  const [saving, setSaving] = useState(false)

  useEffect(() => {
    setCodeProject(settings.code_project || '')
    setWorkspace(settings.workspace || '')
  }, [settings.code_project, settings.workspace])

  const save = async () => {
    const cp = codeProject.trim()
    const ws = workspace.trim()
    if (!cp && !ws) {
      setError('请至少填写一个目录')
      return
    }
    setSaving(true)
    setError('')
    try {
      const next = await Rest.saveSettings(cp, ws)
      onSaved({ ...next, username: next.username || settings.username })
      onClose()
    } catch (err: any) {
      setError(err?.message || '保存失败')
    } finally {
      setSaving(false)
    }
  }

  const pickDirectory = async (target: 'code_project' | 'workspace') => {
    const title = target === 'code_project' ? '选择编码项目目录' : '选择工作区目录'
    const initial = target === 'code_project' ? codeProject : workspace
    setError('')
    try {
      const data = await Rest.pickDir(initial.trim(), title)
      const picked = String(data?.path || '').trim()
      if (!picked) return
      if (target === 'code_project') setCodeProject(picked)
      else setWorkspace(picked)
    } catch (err: any) {
      setError(err?.message || '目录选择失败')
    }
  }

  const removeField = async (field: string, label: string) => {
    if (!window.confirm(`确定删除${label}吗？`)) return
    setSaving(true)
    setError('')
    try {
      const next = await Rest.deleteSettings(field)
      if (field === 'code_project') setCodeProject('')
      if (field === 'workspace') setWorkspace('')
      onSaved({ ...next, username: next.username || settings.username })
    } catch (err: any) {
      setError(err?.message || '删除失败')
    } finally {
      setSaving(false)
    }
  }

  return (
    <div className="settings-mask" onClick={onClose}>
      <div className="settings-card" onClick={(e) => e.stopPropagation()}>
        <div className="settings-head">
          <span>配置</span>
          <button className="ghost" title="关闭" onClick={onClose}>
            <X size={15} />
          </button>
        </div>

        <div className="settings-body">
          <label className="settings-label">编码项目目录（code_project）</label>
          <div className="settings-row">
            <input
              type="text"
              value={codeProject}
              placeholder="例如 D:/AI/WDClaude"
              onChange={(e) => setCodeProject(e.target.value)}
            />
            <button
              className="ghost"
              title="选择编码项目目录"
              disabled={saving}
              onClick={() => pickDirectory('code_project')}
            >
              选择目录
            </button>
            <button
              className="ghost danger"
              disabled={saving || !settings.code_project}
              onClick={() => removeField('code_project', '编码项目目录')}
            >
              删除
            </button>
          </div>

          <label className="settings-label">工作区（workspace）</label>
          <div className="settings-row">
            <input
              type="text"
              value={workspace}
              placeholder="例如 D:/AI/work"
              onChange={(e) => setWorkspace(e.target.value)}
            />
            <button
              className="ghost"
              title="选择工作区目录"
              disabled={saving}
              onClick={() => pickDirectory('workspace')}
            >
              选择目录
            </button>
            <button
              className="ghost danger"
              disabled={saving || !settings.workspace}
              onClick={() => removeField('workspace', '工作区')}
            >
              删除
            </button>
          </div>

          {error && (
            <div className="badge err" style={{ display: 'block', marginBottom: 8 }}>
              {error}
            </div>
          )}

          <div className="settings-actions">
            <button className="ghost" onClick={onClose} disabled={saving}>
              取消
            </button>
            <button className="primary" onClick={save} disabled={saving}>
              {saving ? '保存中...' : '保存'}
            </button>
          </div>
        </div>
      </div>
    </div>
  )
}
