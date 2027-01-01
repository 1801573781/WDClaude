import { apiDelete, apiGet, apiPost } from '../../api/client'
import type {
  BatchResult,
  CreateSkillPayload,
  SkillCard,
  SkillDetail,
  SkillListData,
} from './types'

async function parseBody<T>(response: Response): Promise<T> {
  const text = await response.text()
  let body: any = null
  if (text) {
    try {
      body = JSON.parse(text)
    } catch {
      body = { message: text }
    }
  }
  if (!response.ok) {
    throw new Error(body?.message || `请求失败（${response.status}）`)
  }
  if (body && typeof body === 'object' && 'data' in body && body.ok !== undefined) {
    return body.data as T
  }
  return body as T
}

export const SkillsApi = {
  list: async (params: {
    q?: string
    category?: string
    sort?: string
    installed?: boolean
  }): Promise<SkillListData> => {
    const qs = new URLSearchParams()
    if (params.q) qs.set('q', params.q)
    if (params.category && params.category !== 'all') qs.set('category', params.category)
    if (params.sort) qs.set('sort', params.sort)
    if (params.installed) qs.set('installed', '1')
    const suffix = qs.toString() ? `?${qs.toString()}` : ''
    return apiGet<SkillListData>(`/api/skills${suffix}`)
  },

  featured: async (limit = 4, offset = 0): Promise<SkillCard[]> => {
    const data = await apiGet<{ items: SkillCard[] }>(
      `/api/skills/featured?limit=${limit}&offset=${offset}`,
    )
    return Array.isArray(data?.items) ? data.items : []
  },

  detail: async (name: string): Promise<SkillDetail> => {
    const data = await apiGet<{ skill: SkillDetail }>(
      `/api/skills/${encodeURIComponent(name)}`,
    )
    return data.skill
  },

  create: async (payload: CreateSkillPayload): Promise<SkillCard> => {
    const data = await apiPost<{ skill: SkillCard }>('/api/skills', payload)
    return data.skill
  },

  importZip: async (file: File, overwrite = false): Promise<SkillCard[]> => {
    const response = await fetch(
      `/api/skills/import?filename=${encodeURIComponent(file.name)}&overwrite=${overwrite ? 1 : 0}`,
      {
        method: 'POST',
        credentials: 'include',
        headers: { 'Content-Type': 'application/octet-stream' },
        body: file,
      },
    )
    const data = await parseBody<{ imported: SkillCard[] }>(response)
    return Array.isArray(data?.imported) ? data.imported : []
  },

  setState: async (
    name: string,
    patch: { enabled?: boolean; pinned?: boolean },
  ): Promise<SkillCard> => {
    const data = await apiPost<{ skill: SkillCard }>(
      `/api/skills/${encodeURIComponent(name)}/state`,
      patch,
    )
    return data.skill
  },

  use: async (name: string): Promise<SkillCard> => {
    const data = await apiPost<{ skill: SkillCard }>(
      `/api/skills/${encodeURIComponent(name)}/use`,
      {},
    )
    return data.skill
  },

  remove: async (name: string): Promise<void> => {
    await apiDelete(`/api/skills/${encodeURIComponent(name)}`)
  },

  batch: async (action: string, names: string[]): Promise<BatchResult[]> => {
    const data = await apiPost<{ results: BatchResult[] }>('/api/skills/batch', {
      action,
      names,
    })
    return Array.isArray(data?.results) ? data.results : []
  },
}
