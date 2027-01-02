/** REST 客户端：统一处理鉴权、错误与 JSON 解析。 */

export interface ApiError {
  code: string
  message: string
  detail?: string
}

export class ApiException extends Error {
  status: number
  code: string
  detail?: string

  constructor(status: number, code: string, message: string, detail?: string) {
    super(message)
    this.status = status
    this.code = code
    this.detail = detail
  }
}

async function parse<T>(response: Response): Promise<T> {
  let body: any = null
  const text = await response.text()
  if (text) {
    try {
      body = JSON.parse(text)
    } catch {
      body = { message: text }
    }
  }
  if (!response.ok) {
    const code = body?.code || `HTTP_${response.status}`
    const message = body?.message || response.statusText || '请求失败'
    throw new ApiException(response.status, code, message, body?.detail)
  }
  if (body && typeof body === 'object' && 'data' in body && body.ok !== undefined) {
    return body.data as T
  }
  return body as T
}

export async function apiGet<T = any>(path: string): Promise<T> {
  const response = await fetch(path, {
    method: 'GET',
    credentials: 'include',
  })
  return parse<T>(response)
}

export async function apiPost<T = any>(path: string, payload?: unknown): Promise<T> {
  const response = await fetch(path, {
    method: 'POST',
    credentials: 'include',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload ?? {}),
  })
  return parse<T>(response)
}

export async function apiDelete<T = any>(path: string): Promise<T> {
  const response = await fetch(path, {
    method: 'DELETE',
    credentials: 'include',
  })
  return parse<T>(response)
}

/* ---------- 业务接口 ---------- */

export const Rest = {
  health: () => apiGet('/api/health'),
  me: () =>
    apiGet<{
      authenticated: boolean
      auth_enabled: boolean
      username?: string
      code_project?: string
      workspace?: string
      settings_ready?: boolean
    }>('/api/auth/me'),
  login: (password: string, username = 'adm') =>
    apiPost<{ token: string; username?: string; expires_at: number }>('/api/auth/login', {
      password,
      username,
    }),
  logout: () => apiPost('/api/auth/logout'),

  getSettings: () =>
    apiGet<{ username: string; code_project: string; workspace: string; settings_ready: boolean }>(
      '/api/settings',
    ),
  pickDir: (initial = '', title = '选择目录') =>
    apiPost<{ path: string }>('/api/settings/pick-dir', { initial, title }),
  saveSettings: (code_project: string, workspace: string) =>
    apiPost<{ username: string; code_project: string; workspace: string; settings_ready: boolean }>(
      '/api/settings',
      { code_project, workspace },
    ),
  deleteSettings: (field = '') =>
    apiDelete<{ username: string; code_project: string; workspace: string; settings_ready: boolean }>(
      `/api/settings${field ? `?field=${encodeURIComponent(field)}` : ''}`,
    ),

  listConversations: () => apiGet<{ items: any[]; total: number }>('/api/conversations'),
  createConversation: (title = '新会话', project_root = '') =>
    apiPost<{ conversation: any; id: string }>('/api/conversations', { title, project_root }),
  getConversation: (id: string) => apiGet<{ conversation: any }>(`/api/conversations/${id}`),
  deleteConversation: (id: string) => apiDelete(`/api/conversations/${id}`),
  renameConversation: (id: string, title: string) =>
    apiPost(`/api/conversations/${id}/rename`, { title }),

  sendMessage: (id: string, message: string) =>
    apiPost(`/api/conversations/${id}/message`, { message }),
  interrupt: (id: string) => apiPost(`/api/conversations/${id}/interrupt`),
  answer: (id: string, request_id: string, answer: string) =>
    apiPost(`/api/conversations/${id}/answer`, { request_id, answer }),
  runCommand: (id: string, command: string, argument = '') =>
    apiPost(`/api/conversations/${id}/command`, { command, argument }),
  events: (id: string, afterSeq = 0) =>
    apiGet<{ events: any[]; last_seq: number }>(`/api/conversations/${id}/events?after_seq=${afterSeq}`),
  tokens: (id: string) => apiGet(`/api/conversations/${id}/tokens`),
  exportConversation: (id: string, format = 'md') =>
    apiPost<{ path: string; format: string }>(`/api/conversations/${id}/export`, { format }),
  removeArtifact: (id: string, path: string) =>
    apiPost<{ count: number }>(`/api/conversations/${id}/artifacts/remove`, { path }),
  clearArtifacts: (id: string) =>
    apiPost<{ count: number }>(`/api/conversations/${id}/artifacts/remove`, { all: true }),

  commands: () => apiGet<{ commands: string[]; total: number }>('/api/utils/commands'),
  skills: () => apiGet<{ skills: any[]; total: number }>('/api/utils/skills'),
  deleteSkill: (name: string) => apiPost('/api/utils/skills/delete', { name }),
  config: () => apiGet<{ config: any }>('/api/utils/config'),

  projectTree: (path = '', depth = 3) =>
    apiGet<{ tree: any }>(`/api/project/tree?path=${encodeURIComponent(path)}&depth=${depth}`),
  projectFile: (path: string) => apiGet(`/api/project/file?path=${encodeURIComponent(path)}`),
  projectRoot: () => apiGet<{ project_root: string }>('/api/project/root'),
  videoAnalysisSessions: () =>
    apiGet<{ root: string; sessions: any[] }>('/api/video/analysis/sessions'),
  videoAnalysisFiles: (conversationId: string, task: string) =>
    apiGet<{ tree: any }>(
      `/api/video/analysis/files?conversation_id=${encodeURIComponent(conversationId)}&task=${encodeURIComponent(task)}`,
    ),
  videoAnalysisDelete: (conversationId: string, task: string) =>
    apiDelete(
      `/api/video/analysis/task?conversation_id=${encodeURIComponent(conversationId)}&task=${encodeURIComponent(task)}`,
    ),
  setProjectRoot: (projectRoot: string) =>
    apiPost<{ ok: boolean; project_root: string }>('/api/project/root', { project_root: projectRoot }),

  artifactPreview: (path: string) => apiGet(`/api/artifacts?path=${encodeURIComponent(path)}`),
  artifactDownloadUrl: (path: string) => `/api/artifacts/download?path=${encodeURIComponent(path)}`,
  artifactOpen: (path: string) => apiPost('/api/artifacts/open', { path }),
  artifactReveal: (path: string) => apiPost('/api/artifacts/reveal', { path }),

  /** 上传文件（原始二进制直传，文件名走 query），返回落盘后的绝对路径。 */
  uploadFile: async (file: File): Promise<{ name: string; path: string; size: number }> => {
    const response = await fetch(`/api/upload?filename=${encodeURIComponent(file.name)}`, {
      method: 'POST',
      credentials: 'include',
      headers: { 'Content-Type': 'application/octet-stream' },
      body: file,
    })
    return parse<{ name: string; path: string; size: number }>(response)
  },

  memoryAdd: (content: string) => apiPost('/api/memory/add', { content }),
  memoryStats: () => apiGet('/api/memory/stats'),
  memoryEntries: (limit = 50, offset = 0, q = '', tag = '') =>
    apiGet<{ total: number; entries: any[] }>(
      `/api/memory/entries?limit=${limit}&offset=${offset}&q=${encodeURIComponent(q)}&tag=${encodeURIComponent(tag)}`,
    ),
  memoryCompactions: (limit = 20) =>
    apiGet<{ total: number; items: any[] }>(`/api/memory/compactions?limit=${limit}`),
  memoryEvolutions: (limit = 20) =>
    apiGet<{ total: number; items: any[] }>(`/api/memory/evolutions?limit=${limit}`),
  memorySessionLogs: (limit = 50, offset = 0) =>
    apiGet<{ total: number; items: any[] }>(`/api/memory/session-logs?limit=${limit}&offset=${offset}`),
  memorySessionLog: (name: string) =>
    apiGet<{ name: string; path: string; content: string; truncated?: boolean }>(
      `/api/memory/session-log?name=${encodeURIComponent(name)}`,
    ),
  memoryRecall: (query: string) => apiPost('/api/memory/recall', { query }),
  memoryAction: (action: string) => apiPost(`/api/memory/${action}`),
  memoryProgress: () => apiGet('/api/memory/progress'),

  bugStats: () => apiGet('/api/bugs/stats'),
  bugList: (limit = 100) => apiGet<{ items: any[] }>(`/api/bugs?limit=${limit}`),
  bugRecall: (query: string) => apiPost('/api/bugs/recall', { query }),
  bugAction: (action: string) => apiPost(`/api/bugs/${action}`),

  triggerTest: (kind: string, payload: any = {}) => apiPost(`/api/tests/${kind}`, payload),
  testKinds: () => apiGet<{ kinds: string[] }>('/api/tests/kinds'),
}
