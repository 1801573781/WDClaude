export type SkillSource = 'project' | 'builtin'

export interface SkillCard {
  name: string
  description: string
  summary: string
  icon: string
  category: string
  category_label: string
  tags: string[]
  source: SkillSource
  path: string
  file: string
  enabled: boolean
  pinned: boolean
  usage_count: number
  last_used_at: string
  updated_at: string
  version: string
  instruction: string
}

export interface SkillDetail {
  card: SkillCard
  content: string
  body: string
  metadata: Record<string, string>
}

export interface SkillCategory {
  key: string
  label: string
  count: number
}

export interface SkillListData {
  skills: SkillCard[]
  categories: SkillCategory[]
  total: number
  enabled_count: number
  sort: string
}

export interface CreateSkillPayload {
  name: string
  description: string
  icon: string
  category: string
  instruction: string
}

export interface BatchResult {
  name: string
  ok: boolean
  error?: string
  code?: string
}

export type SortKey = 'comprehensive' | 'usage' | 'updated' | 'name'
