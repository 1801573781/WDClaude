import { RefreshCw } from 'lucide-react'
import SkillCard from './SkillCard'
import type { SkillCard as SkillCardType } from './types'

interface Props {
  cards: SkillCardType[]
  onRefresh: () => void
  onOpen: (card: SkillCardType) => void
  onTry: (card: SkillCardType) => void
  onToggle: (card: SkillCardType) => void
  onMenu: (card: SkillCardType) => void
}

export default function FeaturedRow({ cards, onRefresh, onOpen, onTry, onToggle, onMenu }: Props) {
  if (!cards || cards.length === 0) return null
  return (
    <div className="sk-featured">
      <div className="sk-section-head">
        <h3 className="sk-section-title">精选技能</h3>
        <button className="sk-link-btn" onClick={onRefresh}>
          <RefreshCw size={12} />
          换一批
        </button>
      </div>
      <div className="sk-grid sk-featured-grid">
        {cards.map((card) => (
          <SkillCard
            key={card.name}
            card={card}
            mode="market"
            onOpen={onOpen}
            onTry={onTry}
            onToggle={onToggle}
            onMenu={onMenu}
          />
        ))}
      </div>
    </div>
  )
}
