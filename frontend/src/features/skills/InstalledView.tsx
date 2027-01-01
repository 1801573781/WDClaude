import { ArrowLeft, Search } from 'lucide-react'
import BatchBar from './BatchBar'
import SkillGrid from './SkillGrid'
import type { BatchResult, SkillCard } from './types'

interface Props {
  skills: SkillCard[]
  batchMode: boolean
  selected: string[]
  query: string
  busy: string
  onBack: () => void
  onQuery: (q: string) => void
  onEnterBatch: () => void
  onExitBatch: () => void
  onSelectAll: () => void
  onClearSelect: () => void
  onToggleSelect: (name: string) => void
  onBatchAction: (action: string) => Promise<BatchResult[] | void>
  onOpen: (card: SkillCard) => void
  onTry: (card: SkillCard) => void
  onToggle: (card: SkillCard) => void
  onMenu: (card: SkillCard, event?: React.MouseEvent) => void
  onMessage: (text: string, ok: boolean) => void
}

export default function InstalledView({
  skills,
  batchMode,
  selected,
  query,
  busy,
  onBack,
  onQuery,
  onEnterBatch,
  onExitBatch,
  onSelectAll,
  onClearSelect,
  onToggleSelect,
  onBatchAction,
  onOpen,
  onTry,
  onToggle,
  onMenu,
  onMessage,
}: Props) {
  const keyword = query.trim().toLowerCase()
  const filtered = keyword
    ? skills.filter(
        (s) =>
          s.name.toLowerCase().includes(keyword) ||
          (s.description || '').toLowerCase().includes(keyword),
      )
    : skills

  return (
    <div className="sk-installed">
      <div className="sk-installed-head">
        <button className="sk-btn sk-btn-ghost" onClick={onBack}>
          <ArrowLeft size={14} />
          全部技能
        </button>
        <h3 className="sk-installed-title">
          我安装的
          <span className="sk-pill">{skills.length}</span>
        </h3>
        <div className="sk-installed-actions">
          <div className="sk-search">
            <Search size={13} />
            <input
              value={query}
              placeholder="搜索已安装的技能"
              onChange={(e) => onQuery(e.target.value)}
            />
          </div>
          {!batchMode && skills.length > 0 && (
            <button className="sk-btn sk-btn-ghost" onClick={onEnterBatch}>
              批量管理
            </button>
          )}
        </div>
      </div>
      {batchMode && (
        <BatchBar
          selectedCount={selected.length}
          totalCount={skills.length}
          busy={busy}
          onSelectAll={onSelectAll}
          onClear={onClearSelect}
          onAction={onBatchAction}
          onExit={onExitBatch}
          onMessage={onMessage}
        />
      )}
      <SkillGrid
        cards={filtered}
        mode={batchMode ? 'batch' : 'installed'}
        selected={selected}
        emptyText={
          skills.length === 0
            ? '还没有安装任何技能：可在编码项目 .wdclaude/skills 下创建，或点右上角「添加技能」'
            : '没有找到匹配的技能'
        }
        onOpen={onOpen}
        onTry={onTry}
        onToggle={onToggle}
        onMenu={onMenu}
        onSelect={(card) => onToggleSelect(card.name)}
      />
    </div>
  )
}
