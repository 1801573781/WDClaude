import SkillCard from './SkillCard'
import type { SkillCard as SkillCardType } from './types'

interface Props {
  cards: SkillCardType[]
  mode?: 'market' | 'installed' | 'batch'
  selected?: string[]
  emptyText?: string
  onOpen?: (card: SkillCardType) => void
  onTry?: (card: SkillCardType) => void
  onToggle?: (card: SkillCardType) => void
  onMenu?: (card: SkillCardType) => void
  onSelect?: (card: SkillCardType) => void
}

export default function SkillGrid({
  cards,
  mode = 'market',
  selected = [],
  emptyText = '暂无技能',
  onOpen,
  onTry,
  onToggle,
  onMenu,
  onSelect,
}: Props) {
  if (!cards || cards.length === 0) {
    return <div className="sk-empty">{emptyText}</div>
  }
  return (
    <div className={mode === 'installed' || mode === 'batch' ? 'sk-grid sk-grid-wide' : 'sk-grid'}>
      {cards.map((card) => (
        <SkillCard
          key={card.name}
          card={card}
          mode={mode}
          selected={selected.includes(card.name)}
          onOpen={onOpen}
          onTry={onTry}
          onToggle={onToggle}
          onMenu={onMenu}
          onSelect={onSelect}
        />
      ))}
    </div>
  )
}
