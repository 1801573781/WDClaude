import type { SkillCategory, SortKey } from './types'

interface Props {
  categories: SkillCategory[]
  active: string
  sort: SortKey
  onCategory: (key: string) => void
  onSort: (sort: SortKey) => void
}

const SORT_OPTIONS: Array<{ value: SortKey; label: string }> = [
  { value: 'comprehensive', label: '综合' },
  { value: 'usage', label: '使用量' },
  { value: 'updated', label: '最新' },
  { value: 'name', label: '名称' },
]

export default function CategoryTabs({ categories, active, sort, onCategory, onSort }: Props) {
  const list = categories.length > 0 ? categories : [{ key: 'all', label: '全部', count: 0 }]
  return (
    <div className="sk-tabs-row">
      <div className="sk-tabs">
        {list.map((cat) => (
          <button
            key={cat.key}
            className={`sk-tab${active === cat.key ? ' active' : ''}`}
            onClick={() => onCategory(cat.key)}
          >
            {cat.label}
            {cat.count > 0 && cat.key !== 'all' && <span className="sk-tab-count">{cat.count}</span>}
          </button>
        ))}
      </div>
      <div className="sk-sort">
        {SORT_OPTIONS.map((option) => (
          <button
            key={option.value}
            className={`sk-sort-btn${sort === option.value ? ' active' : ''}`}
            onClick={() => onSort(option.value)}
          >
            {option.label}
          </button>
        ))}
      </div>
    </div>
  )
}
