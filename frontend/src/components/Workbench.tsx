import { useEffect, useRef, useState } from 'react'
import type { MouseEvent as ReactMouseEvent } from 'react'
import {
  ChevronDown,
  ChevronRight,
  Download,
  ExternalLink,
  FileText,
  Film,
  Folder,
  FolderOpen,
  Image as ImageIcon,
  RefreshCw,
  Trash2,
} from 'lucide-react'
import { Rest } from '../api/client'
import { useSessionStore } from '../stores/sessionStore'
import CopyMenu, { type CopyMenuItem, type CopyMenuState } from './CopyMenu'

const TABS = ['产物', '文件', 'Todo', '记忆', 'Bug', 'Token', '项目'] as const
type Tab = (typeof TABS)[number]

const TAB_HINT: Record<Tab, string> = {
  产物: '本次会话生成的文件（图片/视频/文档），点击可预览、打开或定位',
  文件: '项目目录树，点击文件即可预览内容',
  Todo: 'AI 当前的任务计划与执行进度',
  记忆: '跨会话的长期记忆概览与条目',
  Bug: '历史 Bug 库，修改代码时用于提醒',
  Token: '本会话的 Token 消耗统计',
  项目: '当前项目根目录',
}

const STATUS_LABEL: Record<string, string> = {
  pending: '待办',
  in_progress: '进行中',
  completed: '已完成',
  cancelled: '已取消',
}

// 统计字段的中文标签：面板直接展示中文，不再暴露 layer1_entries 这类内部键名
const STAT_LABELS: Record<string, string> = {
  total: '总数',
  count: '数量',
  backend: '存储方式',
  layer1_entries: '记忆总条数',
  layer1_lines: '索引文件行数',
  layer1_tokens: '索引估算词元',
  metadata_entries: '元数据条目数',
  unconsumed: '待消费',
  unevolved: '待进化条数',
  compaction_logs: '整理记录条数',
  evolution_logs: '进化记录条数',
  md_total: '会话日志总数',
  md_extracted: '已提取会话',
  md_pending: '待提取会话',
  raw_pending: '待提取',
  size: '大小',
  last_updated: '最近更新',
  modules: '模块数',
  records: '记录数',
}

function fmtNum(value: any): string {
  const n = Number(value)
  if (!Number.isFinite(n)) return '0'
  return n.toLocaleString('zh-CN')
}

function StatsView({ stats }: { stats: any }) {
  if (stats === null || stats === undefined) return <div className="info-line">暂无数据</div>
  if (typeof stats !== 'object') return <div className="info-line">{String(stats)}</div>
  const scalar = Object.entries(stats).filter(([, v]) => v === null || typeof v !== 'object')
  if (scalar.length === 0) {
    return <pre className="artifact-text">{JSON.stringify(stats, null, 2)}</pre>
  }
  return (
    <div>
      {scalar.map(([key, value]) => (
        <div className="kv" key={key}>
          <span>{STAT_LABELS[key] || key}</span>
          <span>{String(value)}</span>
        </div>
      ))}
    </div>
  )
}

function TreeNode({
  node,
  depth,
  onOpen,
  onMenu,
  onLoadChildren,
  activePath,
}: {
  node: any
  depth: number
  onOpen: (path: string) => void
  onMenu?: (event: ReactMouseEvent, node: any) => void
  onLoadChildren?: (node: any) => Promise<any[]>
  activePath?: string
}) {
  const isDir = node?.type === 'dir'
  const [open, setOpen] = useState(depth < 1)
  const initial: any[] = Array.isArray(node?.children) ? node.children : []
  const [children, setChildren] = useState<any[]>(initial)
  const [loaded, setLoaded] = useState(initial.length > 0)
  const [loading, setLoading] = useState(false)

  // 刷新后父节点对象更新：同步子节点并重置懒加载状态
  useEffect(() => {
    const next = Array.isArray(node?.children) ? node.children : []
    setChildren(next)
    setLoaded(next.length > 0)
    setLoading(false)
  }, [node])

  const toggle = async () => {
    if (!isDir) return
    if (open) {
      setOpen(false)
      return
    }
    setOpen(true)
    // 目录树受深度限制时 children 为空，展开时按需向后端拉取子目录
    if (!loaded && onLoadChildren) {
      setLoading(true)
      try {
        const list = await onLoadChildren(node)
        setChildren(Array.isArray(list) ? list : [])
        setLoaded(true)
      } catch {
        // 加载失败不标记 loaded，再次展开可重试
      } finally {
        setLoading(false)
      }
    }
  }

  return (
    <div className="tree-node">
      <div
        className={`tree-row${node?.path === activePath ? ' active' : ''}`}
        style={{ paddingLeft: depth * 12 + 4 }}
        onClick={() => (isDir ? void toggle() : onOpen(String(node?.path || '')))}
        onContextMenu={(event) => onMenu?.(event, node)}
        title={node?.path}
      >
        {isDir ? (
          <>
            {open ? <ChevronDown size={12} /> : <ChevronRight size={12} />}
            {open ? <FolderOpen size={13} /> : <Folder size={13} />}
          </>
        ) : (
          <>
            <span className="tree-spacer" />
            <FileText size={13} />
          </>
        )}
        <span className="tree-name">{node?.name || node?.path}</span>
        {loading && <span className="tree-name"> …</span>}
      </div>
      {isDir &&
        open &&
        children.map((child: any) => (
          <TreeNode
            key={child?.path || child?.name}
            node={child}
            depth={depth + 1}
            onOpen={onOpen}
            onMenu={onMenu}
            onLoadChildren={onLoadChildren}
            activePath={activePath}
          />
        ))}
    </div>
  )
}

interface Props {
  todos: any[]
  artifacts: any[]
  currentId: string | null
  tokens: any
  width?: number
}

export default function Workbench({ todos, artifacts, currentId, tokens, width }: Props) {
  const [tab, setTab] = useState<Tab>('产物')
  const [data, setData] = useState<any>(null)
  const [message, setMessage] = useState('')
  const [preview, setPreview] = useState<any>(null)
  const [previewMessage, setPreviewMessage] = useState('')
  const [messageOk, setMessageOk] = useState(false)
  const [loading, setLoading] = useState(false)
  const [filePreview, setFilePreview] = useState<any>(null)
  const [fileMessage, setFileMessage] = useState('')
  const [recallQuery, setRecallQuery] = useState('')
  const [recallResult, setRecallResult] = useState<any>(null)
  // 记忆长耗时操作（提取/整理/进化，整理一次要 20 秒以上）的执行中状态
  const [memBusy, setMemBusy] = useState('')
  const [copyMenu, setCopyMenu] = useState<CopyMenuState | null>(null)
  const previewRef = useRef<HTMLDivElement>(null)
  // 产物记录移除（store 动作：调用后端接口并同步本会话产物列表）
  const removeArtifact = useSessionStore((s) => s.removeArtifact)
  const clearArtifacts = useSessionStore((s) => s.clearArtifacts)

  useEffect(() => {
    if (preview) {
      previewRef.current?.scrollIntoView({ block: 'nearest' })
    }
  }, [preview])

  const notify = (text: string, ok: boolean) => {
    setMessage(text)
    setMessageOk(ok)
    window.setTimeout(() => setMessage((v) => (v === text ? '' : v)), 1800)
  }

  const runAction = async (label: string, action: () => Promise<any>) => {
    setPreviewMessage('')
    try {
      await action()
      notify(`${label}成功`, true)
    } catch (error: any) {
      notify(error?.message || `${label}失败`, false)
    }
  }

  /** 记忆长耗时操作：执行期间显示进行中文案并禁用按钮，避免点了没反应。 */
  const runMemoryAction = async (label: string, name: string) => {
    if (memBusy) return
    setMemBusy(label)
    try {
      await runAction(label, () => Rest.memoryAction(name))
    } finally {
      setMemBusy('')
    }
  }

  const previewArtifact = async (item: any) => {
    setPreviewMessage('')
    if (preview && preview.path === item.path) {
      // 再次点击同一产物：收起预览
      setPreview(null)
      return
    }
    try {
      setPreview(await Rest.artifactPreview(item.path))
    } catch (error: any) {
      setPreview(null)
      setPreviewMessage(error?.message || '预览失败')
    }
  }

  const load = async (target: Tab) => {
    setTab(target)
    setMessage('')
    setData(null)
    setFileMessage('')
    setFilePreview(null)
    setRecallResult(null)
    if (target === '产物') {
      setPreview(null)
      setPreviewMessage('')
      return
    }
    setLoading(true)
    try {
      if (target === '记忆') {
        const [stats, entries] = await Promise.all([
          Rest.memoryStats().catch(() => null),
          Rest.memoryEntries(50).catch(() => ({ entries: [] })),
        ])
        setData({ stats, entries: Array.isArray(entries?.entries) ? entries.entries : [] })
      } else if (target === 'Bug') {
        const [stats, list] = await Promise.all([
          Rest.bugStats().catch(() => null),
          Rest.bugList(50).catch(() => ({ items: [] })),
        ])
        setData({ stats, list: Array.isArray(list?.items) ? list.items : [] })
      } else if (target === '文件') {
        setData(await Rest.projectTree('', 3))
      } else if (target === 'Token') {
        setData(tokens || (currentId ? await Rest.tokens(currentId) : null))
      } else if (target === '项目') {
        setData(await Rest.projectRoot())
      }
    } catch (error: any) {
      setMessage(error?.message || '加载失败')
      setData(null)
    } finally {
      setLoading(false)
    }
  }

  const loadChildren = async (node: any): Promise<any[]> => {
    const path = String(node?.path || '')
    if (!path) return []
    const result = await Rest.projectTree(path, 1)
    return Array.isArray(result?.tree?.children) ? result.tree.children : []
  }

  const openFile = async (path: string) => {
    if (!path) return
    setFileMessage('')
    try {
      setFilePreview(await Rest.projectFile(path))
    } catch (error: any) {
      setFilePreview(null)
      setFileMessage(error?.message || '读取失败')
    }
  }

  const runRecall = async (kind: 'memory' | 'bug') => {
    const query = recallQuery.trim()
    if (!query) return
    setRecallResult(null)
    try {
      const result =
        kind === 'memory' ? await Rest.memoryRecall(query) : await Rest.bugRecall(query)
      setRecallResult(result)
    } catch (error: any) {
      setMessage(error?.message || '召回失败')
    }
  }

  const deleteArtifact = async (path: string) => {
    if (!currentId || !path) return
    await removeArtifact(path)
    if (preview?.path === path) setPreview(null)
    notify('已移除产物记录', true)
  }

  const clearAllArtifacts = async () => {
    if (!currentId || artifacts.length === 0) return
    await clearArtifacts()
    setPreview(null)
    setPreviewMessage('')
    notify('已清空产物记录', true)
  }

  const rootPath = String(data?.tree?.path || '')

  const openCopyMenu = (event: ReactMouseEvent, items: CopyMenuItem[]) => {
    event.preventDefault()
    event.stopPropagation()
    setCopyMenu({ x: event.clientX, y: event.clientY, items })
  }

  const copyItems = (name: string, fullPath: string, nameLabel = '文件名'): CopyMenuItem[] => {
    const baseName = name || fullPath.split(/[\\/]/).pop() || ''
    const items: CopyMenuItem[] = [{ label: nameLabel, value: baseName }]
    const root = rootPath.replace(/\/+$/, '')
    if (root && fullPath.toLowerCase().startsWith(`${root.toLowerCase()}/`)) {
      items.push({ label: '相对路径', value: fullPath.slice(root.length + 1) })
    }
    items.push({ label: '完整路径', value: fullPath })
    return items
  }

  return (
    <div className="workbench" style={width ? { width } : undefined} data-pane="workbench">
      <div className="workbench-head">工作台</div>
      <div className="tabs">
        {TABS.map((item) => (
          <div
            key={item}
            className={`tab ${tab === item ? 'active' : ''}`}
            title={TAB_HINT[item]}
            onClick={() => load(item)}
          >
            {item}
          </div>
        ))}
        <button
          className="tab-refresh"
          title="刷新当前页签数据"
          onClick={() => load(tab)}
          disabled={loading}
        >
          <RefreshCw size={12} className={loading ? 'spin' : ''} />
        </button>
      </div>
      <div className="panel-body">
        <div className="panel-hint">{TAB_HINT[tab]}</div>
        {message && (
          <div className={`badge ${messageOk ? 'ok' : 'err'}`} style={{ marginBottom: 8, display: 'inline-block' }}>
            {message}
          </div>
        )}

        {tab === 'Todo' && (
          <div>
            <div className="panel-block">
              <h4>任务计划（{todos.length}）</h4>
              {todos.length === 0 && (
                <div className="info-line">暂无任务项。AI 执行多步任务时会在这里实时更新进度</div>
              )}
              {todos.map((item, idx) => (
                <div key={idx} className="todo-row">
                  <span className={`todo-dot ${String(item.status || '')}`} />
                  <span className="todo-text">
                    {item.content || item.title || JSON.stringify(item)}
                  </span>
                  <span className="todo-status">
                    {STATUS_LABEL[String(item.status)] || String(item.status || '')}
                  </span>
                </div>
              ))}
            </div>
            {loading && <div className="info-line">加载中…</div>}
          </div>
        )}

        {tab === '产物' && (
          <div>
            <div className="panel-block">
              <div className="artifact-list-head">
                <h4>产物（{artifacts.length}）</h4>
                {artifacts.length > 0 && (
                  <button
                    className="artifact-clear"
                    title="清空产物列表记录（不删除磁盘文件）"
                    onClick={() => void clearAllArtifacts()}
                  >
                    <Trash2 size={12} />
                    全部删除
                  </button>
                )}
              </div>
              {artifacts.length === 0 && (
                <div className="info-line">暂无产物，生成图片/视频/文件后会显示在这里，可预览和下载</div>
              )}
              {artifacts.map((item, idx) => (
                <div
                  key={idx}
                  className={`artifact-row clickable ${preview?.path === item.path ? 'active' : ''}`}
                  onClick={() => previewArtifact(item)}
                  onContextMenu={(event) =>
                    openCopyMenu(event, copyItems(String(item.name || ''), String(item.path || '')))
                  }
                  title="点击预览，右键可复制文件名或路径"
                >
                  <span className={`artifact-icon artifact-icon-${item.kind || 'text'}`}>
                    {item.kind === 'video' ? (
                      <Film size={15} />
                    ) : item.kind === 'image' ? (
                      <ImageIcon size={15} />
                    ) : (
                      <FileText size={15} />
                    )}
                  </span>
                  <div className="artifact-info">
                    <span className="artifact-name" title={item.path}>
                      {item.name || item.path}
                    </span>
                    <span className="artifact-path" title={item.path}>
                      {item.path}
                    </span>
                  </div>
                  <div className="artifact-actions" onClick={(e) => e.stopPropagation()}>
                    <button
                      title="用系统默认程序打开"
                      onClick={() => runAction('打开', () => Rest.artifactOpen(item.path))}
                    >
                      <ExternalLink size={13} />
                      打开
                    </button>
                    <button
                      title="在资源管理器中定位"
                      onClick={() => runAction('定位', () => Rest.artifactReveal(item.path))}
                    >
                      <FolderOpen size={13} />
                    </button>
                    <a
                      className="artifact-download"
                      href={Rest.artifactDownloadUrl(item.path)}
                      target="_blank"
                      rel="noreferrer"
                      title="下载"
                    >
                      <Download size={13} />
                    </a>
                    <button
                      className="artifact-del"
                      title="从产物列表移除（不删除磁盘文件）"
                      onClick={() => void deleteArtifact(String(item.path || ''))}
                    >
                      <Trash2 size={13} />
                    </button>
                  </div>
                </div>
              ))}
            </div>
            {previewMessage && <div className="badge err">{previewMessage}</div>}
            {preview && (
              <div className="panel-block artifact-preview" ref={previewRef}>
                <div className="artifact-preview-head">
                  <h4>预览：{preview.name}</h4>
                  <div className="artifact-actions">
                    <button
                      title="用系统默认程序打开"
                      onClick={() => runAction('打开', () => Rest.artifactOpen(preview.path))}
                    >
                      <ExternalLink size={13} />
                      打开
                    </button>
                    <button
                      title="在资源管理器中定位"
                      onClick={() => runAction('定位', () => Rest.artifactReveal(preview.path))}
                    >
                      <FolderOpen size={13} />
                      文件夹
                    </button>
                    <a
                      className="artifact-download"
                      href={Rest.artifactDownloadUrl(preview.path)}
                      target="_blank"
                      rel="noreferrer"
                      title="下载"
                    >
                      <Download size={13} />
                    </a>
                  </div>
                </div>
                <div
                  className="artifact-preview-path"
                  title="右键复制文件名或路径"
                  onContextMenu={(event) =>
                    openCopyMenu(
                      event,
                      copyItems(String(preview.name || ''), String(preview.path || '')),
                    )
                  }
                >
                  {preview.path}
                </div>
                {preview.kind === 'image' && (
                  <img className="artifact-image" src={Rest.artifactDownloadUrl(preview.path)} alt={preview.name} />
                )}
                {preview.kind === 'video' && (
                  <video
                    className="artifact-video"
                    src={Rest.artifactDownloadUrl(preview.path)}
                    controls
                    autoPlay
                    muted
                    playsInline
                  />
                )}
                {preview.kind !== 'image' && preview.kind !== 'video' && (
                  <pre className="artifact-text">
                    {preview.content ? String(preview.content) : '该类型暂不支持预览，请下载查看'}
                  </pre>
                )}
              </div>
            )}
          </div>
        )}

        {tab === '文件' && (
          <div>
            <div className="panel-block">
              <h4>项目目录</h4>
              {loading && <div className="info-line">加载中…</div>}
              {!loading && data?.tree ? (
                <div className="tree">
                  <TreeNode
                    node={data.tree}
                    depth={0}
                    onOpen={openFile}
                    onLoadChildren={loadChildren}
                    onMenu={(event, node) =>
                      openCopyMenu(
                        event,
                        copyItems(
                          String(node?.name || ''),
                          String(node?.path || ''),
                          node?.type === 'dir' ? '名称' : '文件名',
                        ),
                      )
                    }
                    activePath={filePreview?.path}
                  />
                </div>
              ) : (
                !loading && <div className="info-line">点击「刷新」加载项目目录</div>
              )}
            </div>
            {fileMessage && <div className="badge err">{fileMessage}</div>}
            {filePreview && (
              <div className="panel-block artifact-preview">
                <div className="artifact-preview-head">
                  <h4>{filePreview.name || filePreview.path}</h4>
                  <div className="artifact-actions">
                    <button
                      title="用系统默认程序打开"
                      onClick={() => runAction('打开', () => Rest.artifactOpen(filePreview.path))}
                    >
                      <ExternalLink size={13} />
                      打开
                    </button>
                  </div>
                </div>
                <div
                  className="artifact-preview-path"
                  title="右键复制文件名或路径"
                  onContextMenu={(event) =>
                    openCopyMenu(
                      event,
                      copyItems(String(filePreview.name || ''), String(filePreview.path || '')),
                    )
                  }
                >
                  {filePreview.path}
                </div>
                {filePreview.kind === 'image' && (
                  <img
                    className="artifact-image"
                    src={Rest.artifactDownloadUrl(filePreview.path)}
                    alt={filePreview.name || 'image'}
                  />
                )}
                {filePreview.kind !== 'image' && (
                  <pre className="artifact-text">
                    {filePreview.content
                      ? String(filePreview.content)
                      : '该文件不支持文本预览，可点击「打开」查看'}
                  </pre>
                )}
              </div>
            )}
          </div>
        )}

        {tab === '记忆' && (
          <div>
            <div className="panel-actions">
              <button onClick={() => load('记忆')} disabled={loading || Boolean(memBusy)}>
                刷新
              </button>
              <button
                onClick={() => void runMemoryAction('提取', 'extract')}
                disabled={Boolean(memBusy)}
              >
                提取
              </button>
              <button
                onClick={() => void runMemoryAction('整理', 'compaction')}
                disabled={Boolean(memBusy)}
              >
                整理
              </button>
              <button
                onClick={() => void runMemoryAction('进化', 'evolution')}
                disabled={Boolean(memBusy)}
              >
                进化
              </button>
            </div>
            {memBusy && (
              <div className="info-line">
                正在{memBusy}记忆… 后端执行中，请稍候（整理一次通常需要 20 秒以上）
              </div>
            )}
            <div className="panel-block">
              <h4>记忆概览</h4>
              {loading && <div className="info-line">加载中…</div>}
              {!loading && <StatsView stats={data?.stats} />}
            </div>
            <div className="panel-block">
              <h4>记忆条目（{data?.entries?.length ?? 0}）</h4>
              {(data?.entries || []).length === 0 && !loading && (
                <div className="info-line">暂无记忆条目，点击「提取」从会话日志生成</div>
              )}
              {(data?.entries || []).map((item: any, idx: number) => (
                <div className="list-row" key={idx} title={JSON.stringify(item)}>
                  <span className="list-row-text">
                    {item.content || item.text || item.summary || JSON.stringify(item)}
                  </span>
                  {item.layer !== undefined && <span className="list-row-meta">L{item.layer}</span>}
                </div>
              ))}
            </div>
            <div className="panel-block">
              <h4>召回测试</h4>
              <div className="recall-row">
                <input
                  value={recallQuery}
                  placeholder="输入查询词，测试记忆召回"
                  onChange={(event) => setRecallQuery(event.target.value)}
                  onKeyDown={(event) => {
                    if (event.key === 'Enter') void runRecall('memory')
                  }}
                />
                <button onClick={() => runRecall('memory')}>召回</button>
              </div>
              {recallResult && <pre className="artifact-text">{JSON.stringify(recallResult, null, 2)}</pre>}
            </div>
          </div>
        )}

        {tab === 'Bug' && (
          <div>
            <div className="panel-actions">
              <button onClick={() => load('Bug')} disabled={loading}>
                刷新
              </button>
              <button onClick={() => runAction('提取', () => Rest.bugAction('ext'))}>提取</button>
            </div>
            <div className="panel-block">
              <h4>Bug 统计</h4>
              {loading && <div className="info-line">加载中…</div>}
              {!loading && <StatsView stats={data?.stats} />}
            </div>
            <div className="panel-block">
              <h4>Bug 记录（{data?.list?.length ?? 0}）</h4>
              {(data?.list || []).length === 0 && !loading && (
                <div className="info-line">暂无 Bug 记录，点击「提取」从会话日志中提取</div>
              )}
              {(data?.list || []).map((item: any, idx: number) => (
                <div className="list-row" key={idx} title={JSON.stringify(item)}>
                  <span className="list-row-text">
                    {item.title || item.summary || item.content || JSON.stringify(item)}
                  </span>
                  {item.module && <span className="list-row-meta">{item.module}</span>}
                </div>
              ))}
            </div>
            <div className="panel-block">
              <h4>召回测试</h4>
              <div className="recall-row">
                <input
                  value={recallQuery}
                  placeholder="输入查询词，测试 Bug 召回"
                  onChange={(event) => setRecallQuery(event.target.value)}
                  onKeyDown={(event) => {
                    if (event.key === 'Enter') void runRecall('bug')
                  }}
                />
                <button onClick={() => runRecall('bug')}>召回</button>
              </div>
              {recallResult && <pre className="artifact-text">{JSON.stringify(recallResult, null, 2)}</pre>}
            </div>
          </div>
        )}

        {tab === 'Token' && (
          <div className="panel-block">
            <h4>Token 统计</h4>
            {data ? (
              <div>
                {data.accumulated && (
                  <>
                    <div className="kv">
                      <span>累计输入</span>
                      <span>{fmtNum(data.accumulated.prompt)}</span>
                    </div>
                    <div className="kv">
                      <span>累计输出</span>
                      <span>{fmtNum(data.accumulated.completion)}</span>
                    </div>
                    <div className="kv">
                      <span>累计合计</span>
                      <span>{fmtNum(data.accumulated.total)}</span>
                    </div>
                  </>
                )}
                {data.live && (
                  <>
                    <div className="kv">
                      <span>命中缓存</span>
                      <span>{fmtNum(data.live.prompt_cache_hit)}</span>
                    </div>
                    <div className="kv">
                      <span>未命中缓存</span>
                      <span>{fmtNum(data.live.prompt_cache_miss)}</span>
                    </div>
                    <div className="kv">
                      <span>输出</span>
                      <span>{fmtNum(data.live.completion)}</span>
                    </div>
                  </>
                )}
                {!data.accumulated && !data.live && <div className="info-line">暂无数据</div>}
              </div>
            ) : (
              <div className="info-line">暂无数据</div>
            )}
          </div>
        )}

        {tab === '项目' && (
          <div className="panel-block">
            <h4>项目根</h4>
            <div className="artifact-preview-path">
              {data?.project_root || '点击标签加载'}
            </div>
          </div>
        )}
      </div>
      <CopyMenu
        menu={copyMenu}
        onClose={() => setCopyMenu(null)}
        onCopied={(label, okCopy) =>
          notify(okCopy ? `已复制${label}` : `${label}复制失败`, okCopy)
        }
      />
    </div>
  )
}
