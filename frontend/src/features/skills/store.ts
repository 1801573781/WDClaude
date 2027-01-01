import { create } from 'zustand'
import { SkillsApi } from './api'
import type {
  BatchResult,
  CreateSkillPayload,
  SkillCard,
  SkillCategory,
  SkillDetail,
  SortKey,
} from './types'

export type SubView = 'market' | 'installed' | 'detail'

interface SkillsState {
  skills: SkillCard[]
  categories: SkillCategory[]
  total: number
  enabledCount: number
  detail: SkillDetail | null
  subView: SubView
  detailName: string | null
  query: string
  category: string
  sort: SortKey
  featuredOffset: number
  installedQuery: string
  batchMode: boolean
  selected: string[]
  loading: boolean
  loadingDetail: boolean
  error: string
  busy: string

  load: () => Promise<void>
  setQuery: (q: string) => void
  setCategory: (c: string) => void
  setSort: (s: SortKey) => void
  refreshFeatured: () => void
  openMarket: () => void
  openInstalled: () => void
  openDetail: (name: string) => Promise<void>
  back: () => void
  toggleEnabled: (name: string) => Promise<void>
  togglePin: (name: string) => Promise<void>
  recordUse: (name: string) => Promise<SkillCard | null>
  createSkill: (payload: CreateSkillPayload) => Promise<SkillCard>
  importZip: (file: File, overwrite?: boolean) => Promise<number>
  removeSkill: (name: string) => Promise<void>
  enterBatch: () => void
  exitBatch: () => void
  toggleSelect: (name: string) => void
  selectAll: () => void
  clearSelect: () => void
  batchAction: (action: string) => Promise<BatchResult[]>
  applyCard: (card: SkillCard) => void
  setError: (e: string) => void
  setInstalledQuery: (q: string) => void
}

function replaceCard(list: SkillCard[], card: SkillCard): SkillCard[] {
  let hit = false
  const next = list.map((item) => {
    if (item.name === card.name) {
      hit = true
      return card
    }
    return item
  })
  return hit ? next : [...next, card]
}

export const useSkillsStore = create<SkillsState>((set, get) => ({
  skills: [],
  categories: [{ key: 'all', label: '全部', count: 0 }],
  total: 0,
  enabledCount: 0,
  detail: null,
  subView: 'market',
  detailName: null,
  query: '',
  category: 'all',
  sort: 'comprehensive',
  featuredOffset: 0,
  installedQuery: '',
  batchMode: false,
  selected: [],
  loading: false,
  loadingDetail: false,
  error: '',
  busy: '',

  load: async () => {
    set({ loading: true, error: '' })
    try {
      const data = await SkillsApi.list({ sort: get().sort })
      set({
        skills: Array.isArray(data?.skills) ? data.skills : [],
        categories: Array.isArray(data?.categories) ? data.categories : [],
        total: Number(data?.total || 0),
        enabledCount: Number(data?.enabled_count || 0),
      })
    } catch (e: any) {
      set({ error: e?.message || '加载技能失败' })
    } finally {
      set({ loading: false })
    }
  },

  setQuery: (q) => set({ query: q }),
  setCategory: (c) => set({ category: c }),
  setSort: (s) => set({ sort: s }),
  refreshFeatured: () => set({ featuredOffset: get().featuredOffset + 4 }),
  openMarket: () => set({ subView: 'market' }),
  openInstalled: () => set({ subView: 'installed', batchMode: false, selected: [] }),
  setInstalledQuery: (q) => set({ installedQuery: q }),

  openDetail: async (name: string) => {
    set({ loadingDetail: true, error: '', detailName: name })
    try {
      const detail = await SkillsApi.detail(name)
      set({ detail, subView: 'detail' })
    } catch (e: any) {
      set({ error: e?.message || '读取技能详情失败', subView: 'market' })
    } finally {
      set({ loadingDetail: false })
    }
  },

  back: () => {
    const state = get()
    if (state.subView === 'detail') {
      set({ detail: null, detailName: null, subView: 'market' })
      return
    }
    if (state.subView === 'installed') {
      set({ subView: 'market' })
    }
  },

  toggleEnabled: async (name: string) => {
    const current = get().skills.find((s) => s.name === name)
    if (!current) return
    try {
      const card = await SkillsApi.setState(name, { enabled: !current.enabled })
      get().applyCard(card)
    } catch (e: any) {
      set({ error: e?.message || '切换技能状态失败' })
    }
  },

  togglePin: async (name: string) => {
    const current = get().skills.find((s) => s.name === name)
    if (!current) return
    try {
      const card = await SkillsApi.setState(name, { pinned: !current.pinned })
      get().applyCard(card)
    } catch (e: any) {
      set({ error: e?.message || '置顶技能失败' })
    }
  },

  recordUse: async (name: string) => {
    try {
      const card = await SkillsApi.use(name)
      get().applyCard(card)
      return card
    } catch {
      return null
    }
  },

  createSkill: async (payload) => {
    const card = await SkillsApi.create(payload)
    get().applyCard(card)
    await get().load()
    return card
  },

  importZip: async (file, overwrite = false) => {
    set({ busy: '导入' })
    try {
      const cards = await SkillsApi.importZip(file, overwrite)
      await get().load()
      return cards.length
    } finally {
      set({ busy: '' })
    }
  },

  removeSkill: async (name) => {
    await SkillsApi.remove(name)
    set({ skills: get().skills.filter((s) => s.name !== name) })
    await get().load()
  },

  enterBatch: () => set({ batchMode: true, selected: [] }),
  exitBatch: () => set({ batchMode: false, selected: [] }),
  toggleSelect: (name) => {
    const list = [...get().selected]
    const idx = list.indexOf(name)
    if (idx >= 0) list.splice(idx, 1)
    else list.push(name)
    set({ selected: list })
  },
  selectAll: () => {
    const items = get().skills.filter((s) => s.source === 'project').map((s) => s.name)
    set({ selected: items })
  },
  clearSelect: () => set({ selected: [] }),

  batchAction: async (action) => {
    const names = get().selected
    if (names.length === 0) return []
    set({ busy: '批量操作' })
    try {
      const results = await SkillsApi.batch(action, names)
      set({ batchMode: false, selected: [] })
      await get().load()
      return results
    } finally {
      set({ busy: '' })
    }
  },

  applyCard: (card) => {
    const next = replaceCard(get().skills, card)
    set({
      skills: next,
      enabledCount: next.filter((s) => s.enabled).length,
    })
  },
  setError: (e) => set({ error: e }),
}))
