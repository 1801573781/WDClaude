import { useEffect, useMemo, useState } from 'react'
import { ExternalLink, FolderOpen, Play, Pin, Trash2 } from 'lucide-react'
import { Rest } from '../../api/client'
import CategoryTabs from './CategoryTabs'
import CreateSkillDialog from './CreateSkillDialog'
import FeaturedRow from './FeaturedRow'
import ImportSkillDialog from './ImportSkillDialog'
import InstalledView from './InstalledView'
import SkillDetailView from './SkillDetailView'
import SkillGrid from './SkillGrid'
import SkillsTopbar from './SkillsTopbar'
import { useSkillsStore } from './store'
import type { CreateSkillPayload, SkillCard, SkillDetail } from './types'
import './skills.css'

interface Props {
  onBack: () => void
  onTrySkill: (text: string) => void
}

const FEATURED_SIZE = 4

function sortForFeatured(cards: SkillCard[]): SkillCard[] {
  return [...cards].sort((a, b) => {
    const ua = a.usage_count || 0
    const ub = b.usage_count || 0
    if (ub !== ua) return ub - ua
    return a.name.localeCompare(b.name)
  })
}

function featuredSlice(cards: SkillCard[], offset: number): SkillCard[] {
  if (cards.length === 0) return []
  const sorted = sortForFeatured(cards)
  const start = ((offset % sorted.length) + sorted.length) % sorted.length
  const count = Math.min(FEATURED_SIZE, sorted.length)
  const out: SkillCard[] = []
  for (let i = 0; i < count; i += 1) out.push(sorted[(start + i) % sorted.length])
  return out
}

export default function SkillsPage({ onBack, onTrySkill }: Props) {
  const skills = useSkillsStore((s) => s.skills)
  const categories = useSkillsStore((s) => s.categories)
  const detail = useSkillsStore((s) => s.detail)
  const subView = useSkillsStore((s) => s.subView)
  const query = useSkillsStore((s) => s.query)
  const category = useSkillsStore((s) => s.category)
  const sort = useSkillsStore((s) => s.sort)
  const featuredOffset = useSkillsStore((s) => s.featuredOffset)
  const installedQuery = useSkillsStore((s) => s.installedQuery)
  const batchMode = useSkillsStore((s) => s.batchMode)
  const selected = useSkillsStore((s) => s.selected)
  const loading = useSkillsStore((s) => s.loading)
  const loadingDetail = useSkillsStore((s) => s.loadingDetail)
  const error = useSkillsStore((s) => s.error)
  const busy = useSkillsStore((s) => s.busy)

  const load = useSkillsStore((s) => s.load)
  const setQuery = useSkillsStore((s) => s.setQuery)
  const setCategory = useSkillsStore((s) => s.setCategory)
  const setSort = useSkillsStore((s) => s.setSort)
  const refreshFeatured = useSkillsStore((s) => s.refreshFeatured)
  const openInstalled = useSkillsStore((s) => s.openInstalled)
  const openDetail = useSkillsStore((s) => s.openDetail)
  const back = useSkillsStore((s) => s.back)
  const toggleEnabled = useSkillsStore((s) => s.toggleEnabled)
  const togglePin = useSkillsStore((s) => s.togglePin)
  const recordUse = useSkillsStore((s) => s.recordUse)
  const createSkill = useSkillsStore((s) => s.createSkill)
  const importZip = useSkillsStore((s) => s.importZip)
  const removeSkill = useSkillsStore((s) => s.removeSkill)
  const enterBatch = useSkillsStore((s) => s.enterBatch)
  const exitBatch = useSkillsStore((s) => s.exitBatch)
  const toggleSelect = useSkillsStore((s) => s.toggleSelect)
  const selectAll = useSkillsStore((s) => s.selectAll)
  const clearSelect = useSkillsStore((s) => s.clearSelect)
  const batchAction = useSkillsStore((s) => s.batchAction)
  const setError = useSkillsStore((s) => s.setError)
  const setInstalledQuery = useSkillsStore((s) => s.setInstalledQuery)

  const [toast, setToast] = useState<{ text: string; ok: boolean } | null>(null)
  const [menuCard, setMenuCard] = useState<SkillCard | null>(null)
  const [createOpen, setCreateOpen] = useState(false)
  const [importOpen, setImportOpen] = useState(false)

  const notify = (text: string, ok = true) => {
    setToast({ text, ok })
    window.setTimeout(() => setToast((v) => (v && v.text === text ? null : v)), 2200)
  }

  useEffect(() => {
    void load()
  }, [load])

  useEffect(() => {
    if (!error) return
    notify(error, false)
    setError('')
  }, [error, setError])

  const installedSkills = useMemo(
    () => skills.filter((s) => s.source === 'project'),
    [skills],
  )

  const featured = useMemo(() => featuredSlice(skills, featuredOffset), [skills, featuredOffset])

  const visible = useMemo(() => {
    const q = query.trim().toLowerCase()
    let list = skills
    if (category && category !== 'all') list = list.filter((s) => s.category === category)
    if (q) {
      list = list.filter((s) =>
        [s.name, s.description, s.summary, s.category_label, ...(s.tags || [])]
          .join(' ')
          .toLowerCase()
          .includes(q),
      )
    }
    return list
  }, [skills, category, query])

  // 「全部」且无搜索词时，按分类分组展示
  const grouped = useMemo(() => {
    if (category && category !== 'all') return []
    if (query.trim()) return []
    const byCat = new Map<string, SkillCard[]>()
    for (const s of skills) {
      const key = s.category || 'other'
      const arr = byCat.get(key) || []
      arr.push(s)
      byCat.set(key, arr)
    }
    return categories
      .filter((c) => c.key !== 'all')
      .map((c) => ({ key: c.key, label: c.label, cards: byCat.get(c.key) || [] }))
      .filter((g) => g.cards.length > 0)
  }, [skills, categories, category, query])

  const handleTry = async (card: SkillCard) => {
    const template = (card.instruction || '').trim() || `请使用技能「${card.name}」完成任务：`
    try {
      const updated = await recordUse(card.name)
      if (updated) card = updated
    } catch {
      /* 计数失败不阻塞注入 */
    }
    setMenuCard(null)
    onTrySkill(template)
  }

  const resolvedTry = (detail: SkillDetail) => {
    void handleTry(detail.card)
  }

  return (
    <div className="sk-page">
      <SkillsTopbar
        query={query}
        installedCount={installedSkills.length}
        onQuery={setQuery}
        onOpenInstalled={openInstalled}
        onAddCreate={() => setCreateOpen(true)}
        onAddImport={() => setImportOpen(true)}
        onBack={onBack}
      />

      {toast && <div className={`sk-toast ${toast.ok ? 'ok' : 'err'}`}>{toast.text}</div>}

      {subView === 'market' && (
        <div className="sk-content">
          <FeaturedRow
            cards={featured}
            onRefresh={refreshFeatured}
            onOpen={(c) => void openDetail(c.name)}
            onTry={(c) => void handleTry(c)}
            onToggle={(c) => void toggleEnabled(c.name)}
            onMenu={(c) => setMenuCard(c)}
          />
          <CategoryTabs
            categories={categories}
            active={category}
            sort={sort}
            onCategory={setCategory}
            onSort={setSort}
          />
          {loading ? (
            <div className="sk-empty">加载中…</div>
          ) : grouped.length > 0 ? (
            <div className="sk-groups">
              {grouped.map((g) => (
                <div className="sk-group" key={g.key}>
                  <div className="sk-group-head">
                    <span className="sk-group-title">{g.label}</span>
                    <span className="sk-group-count">{g.cards.length}</span>
                  </div>
                  <SkillGrid
                    cards={g.cards}
                    mode="market"
                    emptyText="暂无匹配的技能，可点右上角「添加技能」创建或导入"
                    onOpen={(c) => void openDetail(c.name)}
                    onTry={(c) => void handleTry(c)}
                    onToggle={(c) => void toggleEnabled(c.name)}
                    onMenu={(c) => setMenuCard(c)}
                  />
                </div>
              ))}
            </div>
          ) : (
            <SkillGrid
              cards={visible}
              mode="market"
              emptyText="暂无匹配的技能，可点右上角「添加技能」创建或导入"
              onOpen={(c) => void openDetail(c.name)}
              onTry={(c) => void handleTry(c)}
              onToggle={(c) => void toggleEnabled(c.name)}
              onMenu={(c) => setMenuCard(c)}
            />
          )}
        </div>
      )}

      {subView === 'installed' && (
        <div className="sk-content">
          <InstalledView
            skills={installedSkills}
            batchMode={batchMode}
            selected={selected}
            query={installedQuery}
            busy={busy}
            onBack={back}
            onQuery={setInstalledQuery}
            onEnterBatch={enterBatch}
            onExitBatch={exitBatch}
            onSelectAll={selectAll}
            onClearSelect={clearSelect}
            onToggleSelect={toggleSelect}
            onBatchAction={async (action) => {
              const results = await batchAction(action)
              return results
            }}
            onOpen={(c) => void openDetail(c.name)}
            onTry={(c) => void handleTry(c)}
            onToggle={(c) => void toggleEnabled(c.name)}
            onMenu={(c) => setMenuCard(c)}
            onMessage={notify}
          />
        </div>
      )}

      {subView === 'detail' && (
        <div className="sk-content">
          <SkillDetailView
            detail={detail}
            loading={loadingDetail}
            onBack={back}
            onTry={resolvedTry}
            onOpen={(file) => {
              void Rest.artifactOpen(file).catch((e) => notify(e?.message || '打开失败', false))
            }}
            onReveal={(file) => {
              void Rest.artifactReveal(file).catch((e) => notify(e?.message || '定位失败', false))
            }}
          />
        </div>
      )}

      {menuCard && (
        <div className="sk-menu-mask" onClick={() => setMenuCard(null)}>
          <div className="sk-menu" onClick={(e) => e.stopPropagation()}>
            <button
              className="sk-menu-item"
              onClick={() => {
                void togglePin(menuCard.name)
                setMenuCard(null)
              }}
            >
              <Pin size={13} />
              {menuCard.pinned ? '取消置顶' : '置顶'}
            </button>
            <button
              className="sk-menu-item"
              onClick={() => {
                void handleTry(menuCard)
              }}
            >
              <Play size={13} />
              试一试
            </button>
            <button
              className="sk-menu-item"
              onClick={() => {
                setMenuCard(null)
                void Rest.artifactOpen(menuCard.file).catch((e) =>
                  notify(e?.message || '打开失败', false),
                )
              }}
            >
              <ExternalLink size={13} />
              编辑
            </button>
            <button
              className="sk-menu-item"
              onClick={() => {
                setMenuCard(null)
                void Rest.artifactReveal(menuCard.file).catch((e) =>
                  notify(e?.message || '定位失败', false),
                )
              }}
            >
              <FolderOpen size={13} />
              打开文件夹
            </button>
            {menuCard.source === 'project' && (
              <button
                className="sk-menu-item danger"
                onClick={() => {
                  const target = menuCard
                  setMenuCard(null)
                  if (!window.confirm(`卸载技能「${target.name}」？该操作会删除技能目录，不可恢复。`)) {
                    return
                  }
                  void removeSkill(target.name)
                    .then(() => notify(`已卸载 ${target.name}`))
                    .catch((e) => notify(e?.message || '卸载失败', false))
                }}
              >
                <Trash2 size={13} />
                卸载
              </button>
            )}
          </div>
        </div>
      )}

      <CreateSkillDialog
        open={createOpen}
        busy={busy}
        onClose={() => setCreateOpen(false)}
        onSubmit={async (payload: CreateSkillPayload) => {
          const card = await createSkill(payload)
          notify(`已创建技能 ${card.name}`)
          return card
        }}
      />

      <ImportSkillDialog
        open={importOpen}
        busy={busy}
        onClose={() => setImportOpen(false)}
        onImported={async (file, overwrite) => {
          const count = await importZip(file, overwrite)
          notify(`已导入 ${count} 个技能`)
          return count
        }}
      />
    </div>
  )
}
