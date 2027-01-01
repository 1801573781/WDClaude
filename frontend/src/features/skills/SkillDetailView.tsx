import { ArrowLeft, ExternalLink, FolderOpen, Play } from 'lucide-react'
import type { SkillDetail } from './types'

interface Props {
  detail: SkillDetail | null
  loading: boolean
  onBack: () => void
  onTry: (detail: SkillDetail) => void
  onOpen: (file: string) => void
  onReveal: (file: string) => void
}

export default function SkillDetailView({ detail, loading, onBack, onTry, onOpen, onReveal }: Props) {
  if (loading || !detail) {
    return (
      <div className="sk-detail">
        <div className="sk-empty">加载中…</div>
      </div>
    )
  }
  const { card } = detail
  const metaItems: Array<[string, string]> = [
    ['来源', card.source === 'project' ? '项目技能' : '内置技能'],
    ['分类', card.category_label || '未分类'],
    ['版本', card.version || '1.0.0'],
    ['使用次数', String(card.usage_count || 0)],
    ['最近更新', (card.updated_at || '').replace('T', ' ').replace('Z', '') || '—'],
    ['启停状态', card.enabled ? '已启用' : '已关闭'],
  ]

  return (
    <div className="sk-detail">
      <div className="sk-detail-head">
        <button className="sk-btn sk-btn-ghost" onClick={onBack}>
          <ArrowLeft size={14} />
          技能
        </button>
        <div className="sk-detail-title">
          <span className="sk-card-icon sk-detail-icon">{card.icon}</span>
          <div>
            <div className="sk-detail-name">{card.name}</div>
            <div className="sk-detail-path" title={card.file}>
              {card.file}
            </div>
          </div>
        </div>
        <div className="sk-detail-actions">
          <button
            className="sk-btn sk-btn-primary"
            onClick={() => {
              if (!card.instruction) {
                card.instruction = `请使用技能「${card.name}」完成任务：`
              }
              onTry(detail)
            }}
          >
            <Play size={13} />
            试一试
          </button>
          <button className="sk-btn sk-btn-ghost" title="打开 SKILL.md" onClick={() => onOpen(card.file)}>
            <ExternalLink size={13} />
            编辑
          </button>
          <button className="sk-btn sk-btn-ghost" title="定位技能目录" onClick={() => onReveal(card.file)}>
            <FolderOpen size={13} />
            打开文件夹
          </button>
        </div>
      </div>
      <div className="sk-detail-meta">
        {metaItems.map(([label, value]) => (
          <div className="sk-meta-item" key={label}>
            <span className="sk-meta-label">{label}</span>
            <span className="sk-meta-value">{value}</span>
          </div>
        ))}
      </div>
      {detail.body ? (
        <pre className="sk-detail-body">{detail.body}</pre>
      ) : (
        <pre className="sk-detail-body">{detail.content || '暂无内容'}</pre>
      )}
    </div>
  )
}
