import { Check, MoreHorizontal, Play, Plus, Sparkles } from 'lucide-react'
import type { SkillCard as SkillCardType } from './types'

interface Props {
  card: SkillCardType
  mode?: 'market' | 'installed' | 'batch'
  selected?: boolean
  onOpen?: (card: SkillCardType) => void
  onTry?: (card: SkillCardType) => void
  onToggle?: (card: SkillCardType) => void
  onMenu?: (card: SkillCardType) => void
  onSelect?: (card: SkillCardType) => void
}

export default function SkillCard({
  card,
  mode = 'market',
  selected = false,
  onOpen,
  onTry,
  onToggle,
  onMenu,
  onSelect,
}: Props) {
  const displayIcon = card.icon || <Sparkles size={18} />
  const desc = card.description || card.summary || '暂无描述'
  const isBatch = mode === 'batch'

  return (
    <div
      className={`sk-card${isBatch ? ' sk-card-batch' : ''}${selected ? ' sk-card-selected' : ''}`}
      onClick={() => {
        if (isBatch) onSelect?.(card)
      }}
    >
      {isBatch && (
        <span className={`sk-checkbox${selected ? ' checked' : ''}`} aria-hidden="true">
          {selected && <Check size={12} />}
        </span>
      )}
      <div className="sk-card-head">
        <span className="sk-card-icon">{displayIcon}</span>
        <div className="sk-card-title" onClick={() => onOpen?.(card)} title={card.name}>
          <span className="sk-card-name">{card.name}</span>
          <span className="sk-card-source">
            {card.source === 'project' ? '项目技能' : '内置技能'}
            {card.category_label ? ` · ${card.category_label}` : ''}
          </span>
        </div>
        {!isBatch && (
          <div className="sk-card-actions" onClick={(e) => e.stopPropagation()}>
            {card.enabled && mode === 'installed' && (
              <button
                className="sk-icon-btn sk-card-ok"
                title="去试一试"
                onClick={() => onTry?.(card)}
              >
                <Check size={14} />
              </button>
            )}
            {mode === 'market' && (
              <button
                className={`sk-icon-btn sk-card-add${card.enabled ? ' installed' : ''}`}
                title={card.enabled ? '已启用' : '启用技能'}
                onClick={() => onToggle?.(card)}
              >
                {card.enabled ? <Check size={13} /> : <Plus size={14} />}
              </button>
            )}
            <button
              className="sk-icon-btn"
              title="更多操作"
              onClick={() => onMenu?.(card)}
            >
              <MoreHorizontal size={15} />
            </button>
          </div>
        )}
      </div>
      <div className="sk-card-desc" onClick={() => onOpen?.(card)} title={desc}>
        {desc}
      </div>
      {card.tags && card.tags.length > 0 && (
        <div className="sk-card-tags">
          {card.tags.slice(0, 4).map((tag) => (
            <span className="sk-tag" key={tag}>
              {tag}
            </span>
          ))}
        </div>
      )}
      <div className="sk-card-foot">
        <span className="sk-card-stat">
          {card.source === 'project' ? '本机' : '系统'} · {card.enabled ? '已启用' : '已关闭'}
          {card.usage_count > 0 ? ` · 使用 ${card.usage_count}` : ''}
        </span>
        {!isBatch && mode !== 'market' && (
          <button
            className="sk-btn sk-btn-small sk-btn-primary"
            onClick={(e) => {
              e.stopPropagation()
              onTry?.(card)
            }}
          >
            <Play size={12} />
            试一试
          </button>
        )}
      </div>
    </div>
  )
}
