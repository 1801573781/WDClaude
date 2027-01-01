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
  PanelRightClose,
  RefreshCw,
  Sparkles,
  Trash2,
} from 'lucide-react'
import { Rest } from '../api/client'
import { useSessionStore } from '../stores/sessionStore'
import CopyMenu, { type CopyMenuItem, type CopyMenuState } from './CopyMenu'

const TABS = ['工作区', '编码项目', '多媒体分析', '技能', '记忆', 'Token'] as const
type Tab = (typeof TABS)[number]

const TAB_HINT: Record<Tab, string> = {
  工作区: '本次会话生成的文件（图片/视频/文档），可切换「文件列表」或「目录结构」查看，点击文件即可预览内容',
  编码项目: '编码项目目录树，点击文件即可预览内容',
  多媒体分析: '音视频处理中间文件（音轨、分句、转写、关键帧、变化事件、对齐信息）',
  技能: '当前已安装的所有技能，点击技能即可查看完整说明；支持打开或定位技能文件',
  记忆: '跨会话的长期记忆概览与条目',
  Token: '本会话的 Token 消耗统计',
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

type ViewMode = 'list' | 'tree'

/** 一条产物 = 文件；按路径分段折叠成目录树节点（目录在前、文件在后，同级按名称排序）。 */
function buildArtifactTree(items: any[]): any[] {
  const root: any = { name: '', path: '', type: 'dir', children: [] }
  for (const item of items) {
    const raw = String(item?.path || '').replace(/\\/g, '/')
    if (!raw) continue
    const segs = raw.split('/').filter(Boolean)
    if (segs.length === 0) continue
    let node = root
    let acc = ''
    segs.forEach((seg, idx) => {
      acc = acc ? `${acc}/${seg}` : seg
      const isFile = idx === segs.length - 1
      let child = (node.children as any[]).find(
        (c: any) => (c.type === 'dir') === !isFile && c.name === seg,
      )
      if (!child) {
        child = isFile
          ? { ...item, name: seg, path: acc, type: 'file' }
          : { name: seg, path: acc, type: 'dir', children: [] }
        node.children.push(child)
      }
      if (isFile && child.type === 'file') {
        // 同名同路径只保留最后一条记录
        Object.assign(child, item, { name: seg, path: acc, type: 'file' })
      }
      node = child
    })
  }
  const sortNode = (dir: any) => {
    if (!Array.isArray(dir.children)) return
    dir.children.sort((a: any, b: any) => {
      if (a.type !== b.type) return a.type === 'dir' ? -1 : 1
      return String(a.name || '').localeCompare(String(b.name || ''), 'zh-CN')
    })
    dir.children.forEach((c: any) => sortNode(c))
  }
  sortNode(root)
  return root.children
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
  onOpenExternal,
  onReveal,
  activePath,
}: {
  node: any
  depth: number
  onOpen: (path: string) => void
  onMenu?: (event: ReactMouseEvent, node: any) => void
  onLoadChildren?: (node: any) => Promise<any[]>
  onOpenExternal?: (path: string) => void
  onReveal?: (path: string) => void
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
        {(onOpenExternal || onReveal) && (
          <span className="tree-actions" onClick={(e) => e.stopPropagation()}>
            {!isDir && onOpenExternal && (
              <button
                className="tree-action"
                title="打开"
                onClick={() => onOpenExternal(String(node?.path || ''))}
              >
                <ExternalLink size={13} />
              </button>
            )}
            {onReveal && (
              <button
                className="tree-action"
                title="在资源管理器中定位"
                onClick={() => onReveal(String(node?.path || ''))}
              >
                <FolderOpen size={13} />
              </button>
            )}
          </span>
        )}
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
            onOpenExternal={onOpenExternal}
            onReveal={onReveal}
            activePath={activePath}
          />
        ))}
    </div>
  )
}

/** 产物目录树：按文件夹层级展示产物，点击文件行预览，右键复制路径。 */
function ArtifactTreeNode({
  node,
  depth,
  collapsed,
  onToggleDir,
  onPick,
  onOpenExternal,
  onReveal,
  onMenu,
  activePath,
}: {
  node: any
  depth: number
  collapsed: Record<string, boolean>
  onToggleDir: (path: string) => void
  onPick: (item: any) => void
  onOpenExternal?: (path: string) => void
  onReveal?: (path: string) => void
  onMenu: (event: ReactMouseEvent, item: any, isDir: boolean) => void
  activePath?: string
}) {
  const isDir = node?.type === 'dir'
  const path = String(node?.path || '')
  const isCollapsed = Boolean(collapsed[path])
  const children: any[] = Array.isArray(node?.children) ? node.children : []

  if (!isDir) {
    return (
      <div
        className={`tree-row artifact-tree-row ${path === activePath ? 'active' : ''}`}
        style={{ paddingLeft: depth * 14 + 4 }}
        onClick={() => onPick(node)}
        onContextMenu={(event) => onMenu(event, node, false)}
        title={path}
      >
        <span className="tree-spacer" />
        <span className={`artifact-tree-icon artifact-icon-${node.kind || 'text'}`}>
          {node.kind === 'video' ? (
            <Film size={13} />
          ) : node.kind === 'image' ? (
            <ImageIcon size={13} />
          ) : (
            <FileText size={13} />
          )}
        </span>
        <span className="tree-name">{node?.name || path}</span>
        <span className="tree-actions" onClick={(e) => e.stopPropagation()}>
          {onOpenExternal && (
            <button className="tree-action" title="打开" onClick={() => onOpenExternal(path)}>
              <ExternalLink size={13} />
            </button>
          )}
          {onReveal && (
            <button
              className="tree-action"
              title="在资源管理器中定位"
              onClick={() => onReveal(path)}
            >
              <FolderOpen size={13} />
            </button>
          )}
        </span>
      </div>
    )
  }

  return (
    <div className="tree-node">
      <div
        className="tree-row"
        style={{ paddingLeft: depth * 14 + 4 }}
        onClick={() => onToggleDir(path)}
        onContextMenu={(event) => onMenu(event, node, true)}
        title={path}
      >
        {isCollapsed ? <ChevronRight size={12} /> : <ChevronDown size={12} />}
        {isCollapsed ? <Folder size={13} /> : <FolderOpen size={13} />}
        <span className="tree-name">{node?.name || path}</span>
        {onReveal && (
          <span className="tree-actions" onClick={(e) => e.stopPropagation()}>
            <button
              className="tree-action"
              title="在资源管理器中定位"
              onClick={() => onReveal(path)}
            >
              <FolderOpen size={13} />
            </button>
          </span>
        )}
      </div>
      {!isCollapsed &&
        children.map((child: any) => (
          <ArtifactTreeNode
            key={child?.path || child?.name}
            node={child}
            depth={depth + 1}
            collapsed={collapsed}
            onToggleDir={onToggleDir}
            onPick={onPick}
            onOpenExternal={onOpenExternal}
            onReveal={onReveal}
            onMenu={onMenu}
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
  onCollapse?: () => void
}

export default function Workbench({ artifacts, currentId, tokens, width, onCollapse }: Props) {
  const [tab, setTab] = useState<Tab>('工作区')
  // 查看方式：文件列表 / 目录结构（二者只能选一）
  const [viewMode, setViewMode] = useState<ViewMode>('list')
  // 目录结构模式下折叠的目录 path 集合（默认全部展开）
  const [collapsedDirs, setCollapsedDirs] = useState<Record<string, boolean>>({})
  const [data, setData] = useState<any>(null)
  const [message, setMessage] = useState('')
  const [preview, setPreview] = useState<any>(null)
  const [previewMessage, setPreviewMessage] = useState('')
  const [messageOk, setMessageOk] = useState(false)
  const [loading, setLoading] = useState(false)
  const [filePreview, setFilePreview] = useState<any>(null)
  const [fileMessage, setFileMessage] = useState('')
  const [videoSessions, setVideoSessions] = useState<any[]>([])
  const [videoRoot, setVideoRoot] = useState('')
  const [videoTaskKey, setVideoTaskKey] = useState('')
  const [videoTree, setVideoTree] = useState<any>(null)
  const [skills, setSkills] = useState<any[]>([])
  const [skillPreview, setSkillPreview] = useState<any>(null)
  const [skillMessage, setSkillMessage] = useState('')
  const [showAllSessions, setShowAllSessions] = useState(false)
  const [recallQuery, setRecallQuery] = useState('')
  const [recallResult, setRecallResult] = useState<any>(null)
  // 记忆长耗时操作（提取/整理/进化，整理一次要 20 秒以上）的执行中状态
  const [memBusy, setMemBusy] = useState('')
  const [copyMenu, setCopyMenu] = useState<CopyMenuState | null>(null)
  const previewRef = useRef<HTMLDivElement>(null)
  // 上下分割：列表/目录树与预览区之间的可拖动把手
  const vsplitRef = useRef<HTMLDivElement>(null)
  const splitTopRef = useRef<HTMLDivElement>(null)
  const splitDrag = useRef<{ startY: number; startHeight: number } | null>(null)
  const [vDragging, setVDragging] = useState(false)
  const [splitTop, setSplitTop] = useState<number | null>(null)
  // 视频分析页签的两级上下分割（任务列表 / 中间文件 / 预览）
  const videoSplitRef = useRef<HTMLDivElement>(null)
  const videoTopRef = useRef<HTMLDivElement>(null)
  const videoBottomRef = useRef<HTMLDivElement>(null)
  const videoTreeRef = useRef<HTMLDivElement>(null)
  const videoDrag = useRef<{
    kind: 'videoTop' | 'videoTree'
    startY: number
    startHeight: number
  } | null>(null)
  const [vDragKind, setVDragKind] = useState<'' | 'videoTop' | 'videoTree'>('')
  const [videoTopH, setVideoTopH] = useState<number | null>(null)
  const [videoTreeH, setVideoTreeH] = useState<number | null>(null)
  // 产物记录移除（store 动作：调用后端接口并同步本会话产物列表）
  const removeArtifact = useSessionStore((s) => s.removeArtifact)
  const clearArtifacts = useSessionStore((s) => s.clearArtifacts)

  useEffect(() => {
    if (preview) {
      previewRef.current?.scrollIntoView({ block: 'nearest' })
    }
  }, [preview])

  const beginSplitDrag = (event: ReactMouseEvent) => {
    event.preventDefault()
    const topEl = splitTopRef.current
    if (!topEl) return
    splitDrag.current = {
      startY: event.clientY,
      startHeight: topEl.getBoundingClientRect().height,
    }
    setVDragging(true)
  }

  useEffect(() => {
    const endDrag = () => {
      if (!splitDrag.current && !vDragging) return
      splitDrag.current = null
      setVDragging(false)
    }
    const onMove = (event: MouseEvent) => {
      const state = splitDrag.current
      if (!state) return
      if (event.buttons === 0) {
        endDrag()
        return
      }
      const box = vsplitRef.current?.getBoundingClientRect()
      const upperLimit = box ? Math.max(100, box.height - 120) : Number.POSITIVE_INFINITY
      const next = Math.min(
        Math.max(state.startHeight + (event.clientY - state.startY), 80),
        upperLimit,
      )
      setSplitTop(next)
    }
    window.addEventListener('mousemove', onMove)
    window.addEventListener('mouseup', endDrag)
    window.addEventListener('pointerup', endDrag)
    window.addEventListener('pointercancel', endDrag)
    window.addEventListener('blur', endDrag)
    return () => {
      window.removeEventListener('mousemove', onMove)
      window.removeEventListener('mouseup', endDrag)
      window.removeEventListener('pointerup', endDrag)
      window.removeEventListener('pointercancel', endDrag)
      window.removeEventListener('blur', endDrag)
    }
  }, [vDragging])

  const startVideoDrag = (event: ReactMouseEvent, kind: 'videoTop' | 'videoTree') => {
    event.preventDefault()
    const el = kind === 'videoTop' ? videoTopRef.current : videoTreeRef.current
    if (!el) return
    videoDrag.current = {
      kind,
      startY: event.clientY,
      startHeight: el.getBoundingClientRect().height,
    }
    setVDragKind(kind)
  }

  useEffect(() => {
    if (!vDragKind) return
    const endDrag = () => {
      videoDrag.current = null
      setVDragKind('')
    }
    const onMove = (event: MouseEvent) => {
      const state = videoDrag.current
      if (!state) return
      if (event.buttons === 0) {
        endDrag()
        return
      }
      const dy = event.clientY - state.startY
      if (state.kind === 'videoTop') {
        const box = videoSplitRef.current?.getBoundingClientRect()
        const upperLimit = box ? Math.max(100, box.height - 120) : Number.POSITIVE_INFINITY
        setVideoTopH(Math.min(Math.max(state.startHeight + dy, 80), upperLimit))
      } else {
        const box = videoBottomRef.current?.getBoundingClientRect()
        const upperLimit = box ? Math.max(100, box.height - 120) : Number.POSITIVE_INFINITY
        setVideoTreeH(Math.min(Math.max(state.startHeight + dy, 80), upperLimit))
      }
    }
    window.addEventListener('mousemove', onMove)
    window.addEventListener('mouseup', endDrag)
    window.addEventListener('pointerup', endDrag)
    window.addEventListener('pointercancel', endDrag)
    window.addEventListener('blur', endDrag)
    return () => {
      window.removeEventListener('mousemove', onMove)
      window.removeEventListener('mouseup', endDrag)
      window.removeEventListener('pointerup', endDrag)
      window.removeEventListener('pointercancel', endDrag)
      window.removeEventListener('blur', endDrag)
    }
  }, [vDragKind])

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
    setVideoTaskKey('')
    setVideoTree(null)
    if (target === '工作区') {
      setPreview(null)
      setPreviewMessage('')
      return
    }
    if (target === '技能') {
      setSkillPreview(null)
      setSkillMessage('')
    }
    setLoading(true)
    try {
      if (target === '记忆') {
        const [stats, entries] = await Promise.all([
          Rest.memoryStats().catch(() => null),
          Rest.memoryEntries(50).catch(() => ({ entries: [] })),
        ])
        setData({ stats, entries: Array.isArray(entries?.entries) ? entries.entries : [] })
      } else if (target === '编码项目') {
        setData(await Rest.projectTree('', 3))
      } else if (target === '多媒体分析') {
        const res = await Rest.videoAnalysisSessions()
        setVideoRoot(String(res?.root || ''))
        setVideoSessions(Array.isArray(res?.sessions) ? res.sessions : [])
        setData({ ok: true })
      } else if (target === '技能') {
        const res = await Rest.skills()
        setSkills(Array.isArray(res?.skills) ? res.skills : [])
        setData({ total: Number(res?.total || 0) })
      } else if (target === 'Token') {
        setData(tokens || (currentId ? await Rest.tokens(currentId) : null))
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

  const openSkill = async (name: string, file: string) => {
    if (!file) return
    setSkillMessage('')
    if (skillPreview && skillPreview.name === name) {
      setSkillPreview(null)
      return
    }
    try {
      const data = await Rest.artifactPreview(file)
      setSkillPreview({ name, ...data })
    } catch (error: any) {
      setSkillPreview(null)
      setSkillMessage(error?.message || '读取失败')
    }
  }

  const deleteSkill = async (name: string) => {
    if (!name) return
    if (!window.confirm(`删除技能「${name}」及其整个技能目录？该操作会从磁盘移除技能文件，不可恢复。`)) return
    try {
      await Rest.deleteSkill(name)
      if (skillPreview?.name === name) setSkillPreview(null)
      const res = await Rest.skills()
      setSkills(Array.isArray(res?.skills) ? res.skills : [])
      setData({ total: Number(res?.total || 0) })
      notify('已删除技能', true)
    } catch (error: any) {
      notify(error?.message || '删除失败', false)
    }
  }

  const openVideoTask = async (convId: string, task: string) => {
    const key = `${convId}/${task}`
    if (videoTaskKey === key) {
      setVideoTaskKey('')
      setVideoTree(null)
      return
    }
    setVideoTaskKey(key)
    setVideoTree(null)
    setFilePreview(null)
    setFileMessage('')
    setVideoTreeH(null)
    try {
      const res = await Rest.videoAnalysisFiles(convId, task)
      setVideoTree(res?.tree || null)
    } catch (error: any) {
      setFileMessage(error?.message || '加载失败')
    }
  }

  const deleteVideoTask = async (convId: string, task: string, video: string) => {
    if (!window.confirm(`删除多媒体任务「${video || task}」的中间文件？`)) return
    try {
      await Rest.videoAnalysisDelete(convId, task)
      if (videoTaskKey === `${convId}/${task}`) {
        setVideoTaskKey('')
        setVideoTree(null)
        setFilePreview(null)
      }
      const res = await Rest.videoAnalysisSessions()
      setVideoRoot(String(res?.root || ''))
      setVideoSessions(Array.isArray(res?.sessions) ? res.sessions : [])
      notify('已删除多媒体任务', true)
    } catch (error: any) {
      notify(error?.message || '删除失败', false)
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

  const toggleDir = (path: string) => {
    setCollapsedDirs((prev) => ({ ...prev, [path]: !prev[path] }))
  }

  const artifactTree = buildArtifactTree(artifacts)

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
      <div className="workbench-head">
        {onCollapse && (
          <button
            className="ghost workbench-collapse"
            title="收起工作台"
            onClick={onCollapse}
          >
            <PanelRightClose size={15} />
          </button>
        )}
        <span>工作台</span>
      </div>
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
      <div
        className={`panel-body${
          tab === '工作区' || tab === '编码项目' || tab === '多媒体分析' || tab === '技能' ? ' panel-body-split' : ''
        }`}
      >
        {message && (
          <div className={`panel-toast badge ${messageOk ? 'ok' : 'err'}`}>{message}</div>
        )}
        {TAB_HINT[tab] && <div className="panel-hint">{TAB_HINT[tab]}</div>}



        {tab === '工作区' && (
          <div className="vsplit" ref={vsplitRef}>
            <div
              className={`vsplit-top${preview && splitTop !== null ? ' pinned' : ''}`}
              ref={splitTopRef}
              style={preview && splitTop !== null ? { height: splitTop } : undefined}
            >
            <div className="panel-block">
              <div className="artifact-list-head">
                <div className="artifact-list-title">
                  <h4>文件数：{artifacts.length}</h4>
                </div>
                <div className="artifact-view-switch" role="tablist" aria-label="查看方式">
                  <button
                    className={`${viewMode === 'list' ? 'active' : ''}`}
                    onClick={() => setViewMode('list')}
                  >
                    文件列表
                  </button>
                  <button
                    className={`${viewMode === 'tree' ? 'active' : ''}`}
                    onClick={() => setViewMode('tree')}
                  >
                    目录结构
                  </button>
                </div>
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
                <div className="info-line">暂无文件，生成图片/视频/文档后会显示在这里，可预览和下载</div>
              )}
              {viewMode === 'tree' && artifacts.length > 0 && (
                <div className="tree artifact-tree">
                  {artifactTree.map((node: any) => (
                    <ArtifactTreeNode
                      key={node?.path || node?.name}
                      node={node}
                      depth={0}
                      collapsed={collapsedDirs}
                      onToggleDir={toggleDir}
                      onPick={(item) => previewArtifact(item)}
                      onOpenExternal={(p) => runAction('打开', () => Rest.artifactOpen(p))}
                      onReveal={(p) => runAction('定位', () => Rest.artifactReveal(p))}
                      onMenu={(event, item, isDir) =>
                        openCopyMenu(
                          event,
                          copyItems(
                            String(item?.name || ''),
                            String(item?.path || ''),
                            isDir ? '目录名' : '文件名',
                          ),
                        )
                      }
                      activePath={preview?.path}
                    />
                  ))}
                </div>
              )}
              {viewMode === 'list' &&
                artifacts.map((item, idx) => (
                <div
                  key={`${item?.path || idx}-${idx}`}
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
                      title="打开"
                      onClick={() => runAction('打开', () => Rest.artifactOpen(item.path))}
                    >
                      <ExternalLink size={13} />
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
            </div>
            {preview && (
              <div
                className={`vsplit-handle${vDragging ? ' active' : ''}`}
                title="拖动调整列表与预览区的高度"
                onMouseDown={beginSplitDrag}
              />
            )}
            {(preview || previewMessage) && (
            <div className="vsplit-bottom">
            {previewMessage && <div className="badge err">{previewMessage}</div>}
            {preview && (
              <div className="panel-block artifact-preview" ref={previewRef}>
                <div className="artifact-preview-head">
                  <h4>预览：{preview.name}</h4>
                  <div className="artifact-actions">
                    <button
                      title="打开"
                      onClick={() => runAction('打开', () => Rest.artifactOpen(preview.path))}
                    >
                      <ExternalLink size={13} />
                    </button>
                    <button
                      title="在资源管理器中定位"
                      onClick={() => runAction('定位', () => Rest.artifactReveal(preview.path))}
                    >
                      <FolderOpen size={13} />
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
          </div>
        )}

        {tab === '编码项目' && (
          <div className="vsplit" ref={vsplitRef}>
            <div
              className={`vsplit-top${filePreview && splitTop !== null ? ' pinned' : ''}`}
              ref={splitTopRef}
              style={filePreview && splitTop !== null ? { height: splitTop } : undefined}
            >
            <div className="panel-block">
              <h4>编码项目目录</h4>
              {loading && <div className="info-line">加载中…</div>}
              {!loading && data?.tree ? (
                <div className="tree">
                  <TreeNode
                    node={data.tree}
                    depth={0}
                    onOpen={openFile}
                    onLoadChildren={loadChildren}
                    onOpenExternal={(path) => runAction('打开', () => Rest.artifactOpen(path))}
                    onReveal={(path) => runAction('定位', () => Rest.artifactReveal(path))}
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
            </div>
            {filePreview && (
              <div
                className={`vsplit-handle${vDragging ? ' active' : ''}`}
                title="拖动调整列表与预览区的高度"
                onMouseDown={beginSplitDrag}
              />
            )}
            {(filePreview || fileMessage) && (
            <div className="vsplit-bottom">
            {fileMessage && <div className="badge err">{fileMessage}</div>}
            {filePreview && (
              <div className="panel-block artifact-preview">
                <div className="artifact-preview-head">
                  <h4>{filePreview.name || filePreview.path}</h4>
                  <div className="artifact-actions">
                    <button
                      title="打开"
                      onClick={() => runAction('打开', () => Rest.artifactOpen(filePreview.path))}
                    >
                      <ExternalLink size={13} />
                    </button>
                    <button
                      title="在资源管理器中定位"
                      onClick={() => runAction('定位', () => Rest.artifactReveal(filePreview.path))}
                    >
                      <FolderOpen size={13} />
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
          </div>
        )}

        {tab === '多媒体分析' && (
          <div className="vsplit" ref={videoSplitRef}>
            <div
              className={`vsplit-top video-split-top${
                (videoTree || filePreview) && videoTopH !== null ? ' pinned' : ''
              }`}
              ref={videoTopRef}
              style={
                (videoTree || filePreview) && videoTopH !== null
                  ? { height: videoTopH }
                  : undefined
              }
            >
              <div className="panel-block">
                <div className="artifact-list-head">
                  <h4>多媒体任务</h4>
                  <button
                    className="artifact-clear"
                    title={videoRoot ? `目录：${videoRoot}` : '切换会话范围'}
                    onClick={() => setShowAllSessions((v) => !v)}
                  >
                    {showAllSessions ? '只看本次会话' : '全部会话'}
                  </button>
                </div>
                {loading && <div className="info-line">加载中…</div>}
                {!loading && videoSessions.length === 0 && (
                  <div className="info-line">暂无多媒体分析记录，处理视频/录屏/音频后会显示在这里</div>
                )}
                {videoSessions
                  .filter((s: any) => showAllSessions || s.id === currentId)
                  .map((s: any) => (
                    <div className="video-task-group" key={s.id}>
                      <div className="video-task-session" title={s.id}>
                        {s.title || s.id}
                      </div>
                      {(s.tasks || []).length === 0 && (
                        <div className="info-line">暂无多媒体任务</div>
                      )}
                      {(s.tasks || []).map((t: any) => (
                        <div
                          key={t.task}
                          className={`video-task-item${
                            videoTaskKey === `${s.id}/${t.task}` ? ' active' : ''
                          }`}
                          title={t.source_path || t.task}
                          onClick={() => void openVideoTask(String(s.id), String(t.task))}
                        >
                          <div className="video-task-line">
                            <span className="video-task-name">
                              第 {t.seq || '?'} 次 · {t.video || t.task}
                            </span>
                            <span className="badge">{t.media_kind === 'audio' ? '音频' : '视频'}</span>
                            <span
                              className={`badge ${
                                t.status === 'ok'
                                  ? 'ok'
                                  : t.status === 'running'
                                    ? ''
                                    : 'err'
                              }`}
                            >
                              {t.status === 'ok'
                                ? '完成'
                                : t.status === 'partial'
                                  ? '部分完成'
                                  : t.status === 'running'
                                    ? '处理中'
                                    : String(t.status || '异常')}
                            </span>
                          </div>
                          <div
                            className="artifact-actions video-task-actions"
                            onClick={(e) => e.stopPropagation()}
                          >
                            <button
                              title="打开原视频"
                              onClick={() =>
                                runAction('打开', () =>
                                  Rest.artifactOpen(String(t.source_path || t.path || '')),
                                )
                              }
                            >
                              <ExternalLink size={13} />
                            </button>
                            <button
                              title="在资源管理器中定位"
                              onClick={() =>
                                runAction('定位', () =>
                                  Rest.artifactReveal(String(t.source_path || t.path || '')),
                                )
                              }
                            >
                              <FolderOpen size={13} />
                            </button>
                            <button
                              className="artifact-del"
                              title="删除该任务的中间文件"
                              onClick={() =>
                                void deleteVideoTask(
                                  String(s.id),
                                  String(t.task),
                                  String(t.video || ''),
                                )
                              }
                            >
                              <Trash2 size={13} />
                            </button>
                          </div>
                          <div className="video-task-meta">
                            {(t.started_at || '').replace('T', ' ').replace('Z', '')}
                            {t.summary ? ` · ${t.summary}` : ''}
                          </div>
                          {t.status !== 'ok' && t.status !== 'running' && (t.asr_error || t.error) && (
                            <div className="video-task-meta err">
                              {String(t.asr_error || t.error).slice(0, 60)}
                            </div>
                          )}
                        </div>
                      ))}
                    </div>
                  ))}
              </div>
            </div>
            {(videoTree || filePreview) && (
              <div
                className={`vsplit-handle${vDragKind === 'videoTop' ? ' active' : ''}`}
                title="拖动调整任务列表与中间文件区的高度"
                onMouseDown={(event) => startVideoDrag(event, 'videoTop')}
              />
            )}
            {(videoTree || filePreview || fileMessage) && (
              <div className="vsplit-bottom video-split-bottom" ref={videoBottomRef}>
                {fileMessage && <div className="badge err">{fileMessage}</div>}
                {videoTree && (
                  <div
                    className="panel-block"
                    ref={videoTreeRef}
                    style={
                      filePreview && videoTreeH !== null
                        ? { flex: '0 0 auto', height: videoTreeH }
                        : undefined
                    }
                  >
                    <h4>中间文件</h4>
                    <div className="tree">
                      <TreeNode
                        node={videoTree}
                        depth={0}
                        onOpen={openFile}
                        onLoadChildren={loadChildren}
                        onOpenExternal={(path) => runAction('打开', () => Rest.artifactOpen(path))}
                        onReveal={(path) => runAction('定位', () => Rest.artifactReveal(path))}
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
                  </div>
                )}
                {videoTree && filePreview && (
                  <div
                    className={`vsplit-handle${vDragKind === 'videoTree' ? ' active' : ''}`}
                    title="拖动调整中间文件与预览区的高度"
                    onMouseDown={(event) => startVideoDrag(event, 'videoTree')}
                  />
                )}
                {filePreview && (
                  <div className="panel-block artifact-preview">
                    <div className="artifact-preview-head">
                      <h4>{filePreview.name || filePreview.path}</h4>
                      <div className="artifact-actions">
                        <button
                          title="打开"
                          onClick={() => runAction('打开', () => Rest.artifactOpen(filePreview.path))}
                        >
                          <ExternalLink size={13} />
                        </button>
                        <button
                          title="在资源管理器中定位"
                          onClick={() => runAction('定位', () => Rest.artifactReveal(filePreview.path))}
                        >
                          <FolderOpen size={13} />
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
          </div>
        )}

        {tab === '技能' && (
          <div className="vsplit" ref={vsplitRef}>
            <div
              className={`vsplit-top${skillPreview && splitTop !== null ? ' pinned' : ''}`}
              ref={splitTopRef}
              style={skillPreview && splitTop !== null ? { height: splitTop } : undefined}
            >
              <div className="panel-block">
                <div className="artifact-list-head">
                  <div className="artifact-list-title">
                    <h4>技能数：{skills.length}</h4>
                  </div>
                </div>
                {loading && <div className="info-line">加载中…</div>}
                {!loading && skills.length === 0 && (
                  <div className="info-line">暂无技能，可在 .wdclaude/skills 或包内 skills 目录添加</div>
                )}
                {!loading &&
                  skills.map((item: any, idx: number) => {
                    const name = String(item?.name || '')
                    const dir = String(item?.path || '')
                    const folder = dir.split(/[\\/]/).filter(Boolean).pop() || name
                    return (
                      <div
                        key={`${name}-${idx}`}
                        className={`artifact-row clickable ${
                          skillPreview?.name === name ? 'active' : ''
                        }`}
                        onClick={() => void openSkill(name, String(item?.file || ''))}
                        onContextMenu={(event) =>
                          openCopyMenu(
                            event,
                            copyItems(folder, dir, '技能目录名'),
                          )
                        }
                        title={String(item?.description || name)}
                      >
                        <span className="artifact-icon">
                          <Sparkles size={15} />
                        </span>
                        <div className="artifact-info">
                          <span className="artifact-name">{name}</span>
                          <span className="artifact-path">
                            {String(item?.summary || item?.description || '')}
                          </span>
                        </div>
                        <div className="artifact-actions" onClick={(e) => e.stopPropagation()}>
                          <button
                            title="打开"
                            onClick={() =>
                              runAction('打开', () => Rest.artifactOpen(String(item?.file || '')))
                            }
                          >
                            <ExternalLink size={13} />
                          </button>
                          <button
                            title="在资源管理器中定位"
                            onClick={() =>
                              runAction('定位', () => Rest.artifactReveal(String(item?.file || '')))
                            }
                          >
                            <FolderOpen size={13} />
                          </button>
                          <button
                            className="artifact-del"
                            title="删除技能目录（从磁盘移除，不可恢复）"
                            onClick={() => void deleteSkill(name)}
                          >
                            <Trash2 size={13} />
                          </button>
                        </div>
                      </div>
                    )
                  })}
              </div>
            </div>
            {skillPreview && (
              <div
                className={`vsplit-handle${vDragging ? ' active' : ''}`}
                title="拖动调整列表与预览区的高度"
                onMouseDown={beginSplitDrag}
              />
            )}
            {(skillPreview || skillMessage) && (
              <div className="vsplit-bottom">
                {skillMessage && <div className="badge err">{skillMessage}</div>}
                {skillPreview && (
                  <div className="panel-block artifact-preview" ref={previewRef}>
                    <div className="artifact-preview-head">
                      <h4>技能：{skillPreview.name}</h4>
                      <div className="artifact-actions">
                        <button
                          title="打开"
                          onClick={() =>
                            runAction('打开', () => Rest.artifactOpen(String(skillPreview.path || '')))
                          }
                        >
                          <ExternalLink size={13} />
                        </button>
                        <button
                          title="在资源管理器中定位"
                          onClick={() =>
                            runAction('定位', () => Rest.artifactReveal(String(skillPreview.path || '')))
                          }
                        >
                          <FolderOpen size={13} />
                        </button>
                      </div>
                    </div>
                    <div className="artifact-preview-path">{skillPreview.path}</div>
                    <pre className="artifact-text">
                      {skillPreview.content ? String(skillPreview.content) : '暂无内容'}
                    </pre>
                  </div>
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
