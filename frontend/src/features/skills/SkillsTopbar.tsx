import { ArrowLeft, Plus, Search, Upload } from 'lucide-react'

interface Props {
  query: string
  installedCount: number
  onQuery: (q: string) => void
  onOpenInstalled: () => void
  onAddCreate: () => void
  onAddImport: () => void
  onBack: () => void
}

export default function SkillsTopbar({
  query,
  installedCount,
  onQuery,
  onOpenInstalled,
  onAddCreate,
  onAddImport,
  onBack,
}: Props) {
  return (
    <div className="sk-topbar">
      <button className="sk-btn sk-btn-ghost" title="返回会话" onClick={onBack}>
        <ArrowLeft size={14} />
      </button>
      <h2 className="sk-title">技能</h2>
      <div className="sk-topbar-right">
        <div className="sk-search">
          <Search size={13} />
          <input
            value={query}
            placeholder="搜索技能"
            onChange={(e) => onQuery(e.target.value)}
          />
        </div>
        <button className="sk-btn sk-btn-ghost" onClick={onOpenInstalled}>
          我安装的
          {installedCount > 0 && <span className="sk-pill">{installedCount}</span>}
        </button>
        <button className="sk-btn sk-btn-primary" onClick={onAddCreate}>
          <Plus size={14} />
          添加技能
        </button>
        <button className="sk-btn sk-btn-ghost" title="导入技能包（zip）" onClick={onAddImport}>
          <Upload size={13} />
        </button>
      </div>
    </div>
  )
}
