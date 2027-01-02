import { useEffect, useMemo, useRef, useState } from 'react'
import { Eye, ExternalLink, FolderOpen } from 'lucide-react'
import { Rest } from '../api/client'

// 技术信息：每个字段都用中文名 + 一句话解释，不把 backend / layer1_lines 这类内部键名直接抛给用户
const TECH_LABEL: Record<string, { label: string; hint: string }> = {
  backend: {
    label: '存储方式',
    hint: '记忆保存在哪个存储后端。memory_ex 表示本项目的记忆库（索引文件 + 元数据）。',
  },
  layer1_lines: {
    label: '记忆索引文件行数',
    hint: '保存全部记忆的索引文件（MEMORY.md）当前有多少行。',
  },
  layer1_tokens: {
    label: '记忆索引估算词元',
    hint: '这些记忆文本估算占用的模型词元数，用来判断是否需要合并精简。',
  },
  metadata_entries: {
    label: '内部元数据条目数',
    hint: '每条记忆的记账信息（创建时间、是否已被消费等）共有多少条。',
  },
  md_extracted: {
    label: '已提取的会话日志',
    hint: '已经转换成记忆的会话日志数量。',
  },
  md_pending: {
    label: '待提取的会话日志',
    hint: '还没有转换成记忆的会话日志数量。',
  },
}

const TECH_KEYS = ['backend', 'layer1_lines', 'layer1_tokens', 'metadata_entries', 'md_extracted', 'md_pending']

const EVO_TYPE_LABEL: Record<string, string> = {
  PATTERN: '模式识别',
  GENERALIZED: '归纳通用规律',
  RESOLVED: '冲突消解',
  TREND: '趋势预测',
}

// 悬停说明：这条记忆是由哪种「进化方式」产出的
const EVO_TYPE_HINT: Record<string, string> = {
  PATTERN: '进化方式「模式识别」：从多条记忆里发现反复出现的共同做法或偏好，归纳成一条可复用的模式。',
  GENERALIZED: '进化方式「归纳通用规律」：把若干具体案例抽象成一条可复用的通用规则。',
  RESOLVED: '进化方式「冲突消解」：多条记忆互相矛盾时，仲裁出唯一的统一结论。',
  TREND: '进化方式「趋势预测」：从时间线上的变化看出项目演进方向，并给出预测建议。',
}

const MERGE_REASON_LABEL: Record<string, string> = {
  llm_assisted: '模型辅助合并',
  same_tags: '同标签合并',
}

// 原始英文标签转成中文，避免 EVOLVED / PATTERN 这类看不懂的标签直接暴露给用户
const TAG_LABEL: Record<string, string> = EVO_TYPE_LABEL

// EVOLVED 与徽标重复，直接隐藏
const HIDDEN_TAGS = new Set(['EVOLVED'])

/** 是否为「进化记忆」：由多条记忆归纳得到的新结论，不是原始记录。 */
function isEvoProduct(item: any): boolean {
  const tags: string[] = Array.isArray(item?.tags) ? item.tags : []
  if (tags.includes('EVOLVED')) return true
  return String(item?.id || '').startsWith('evo_')
}

function fmtNum(value: any): string {
  const n = Number(value)
  if (!Number.isFinite(n)) return '0'
  return n.toLocaleString('zh-CN')
}

function fmtTime(value: any): string {
  const s = String(value || '')
  if (!s) return '—'
  return s.replace('T', ' ').replace('Z', '').slice(0, 19)
}

const JOB_LABEL: Record<string, string> = {
  extract: '提取记忆',
  compaction: '合并精简',
  evolution: '进化记忆',
}

function fmtSeconds(sec: number): string {
  const s = Math.max(0, Math.round(sec))
  if (s < 60) return `${s} 秒`
  const m = Math.floor(s / 60)
  const r = s % 60
  return r ? `${m} 分 ${r} 秒` : `${m} 分`
}

type MemView = 'main' | 'compactions' | 'evolutions' | 'logs'

interface Props {
  currentId: string | null
  onOpen?: (path: string) => void
  onReveal?: (path: string) => void
}

export default function MemoryPanel({ onOpen, onReveal }: Props) {
  const [view, setView] = useState<MemView>('main')
  const [stats, setStats] = useState<any>(null)
  const [message, setMessage] = useState('')
  const [okMsg, setOkMsg] = useState(false)

  // 条目
  const [entries, setEntries] = useState<any[]>([])
  const [entryTotal, setEntryTotal] = useState(0)
  const [entryOffset, setEntryOffset] = useState(0)
  const [query, setQuery] = useState('')
  const [tagFilter, setTagFilter] = useState('')
  const [entryLoading, setEntryLoading] = useState(false)
  // 从结果卡片点「处理的日志」跳过来时，给目标日志行加高亮，避免过来后不知道是哪一条
  const [highlightLog, setHighlightLog] = useState('')
  const highlightLogRef = useRef<HTMLDivElement | null>(null)

  // 整理 / 进化
  const [compactions, setCompactions] = useState<any[]>([])
  const [compactionTotal, setCompactionTotal] = useState(0)
  const [openCompaction, setOpenCompaction] = useState('')
  const [evolutions, setEvolutions] = useState<any[]>([])
  const [evolutionTotal, setEvolutionTotal] = useState(0)
  const [openEvolution, setOpenEvolution] = useState('')

  // 会话日志
  const [logs, setLogs] = useState<any[]>([])
  const [logTotal, setLogTotal] = useState(0)
  const [logOffset, setLogOffset] = useState(0)
  const [logPreview, setLogPreview] = useState<any>(null)
  const [logLoading, setLogLoading] = useState(false)

  // 召回
  const [recallQuery, setRecallQuery] = useState('')
  const [recallResult, setRecallResult] = useState<any>(null)

  // 待处理事项的三个操作（提取 / 合并精简 / 进化）都是长耗时操作，执行中禁用按钮
  const [pendingBusy, setPendingBusy] = useState('')
  // 当前长耗时操作的实时进度（来自 /api/memory/progress 轮询）
  const [jobProgress, setJobProgress] = useState<any>(null)
  // 最近一次长耗时操作的结果总结（提取 / 合并精简 / 进化做完后留在面板上）
  const [lastJob, setLastJob] = useState<{
    label: string
    text: string
    ok: boolean
    logs?: string[]
    entries?: string[]
    mergeDetails?: any[]
    compactionId?: string
    evolutions?: any[]
  } | null>(null)
  const progressTimer = useRef<number | undefined>(undefined)

  const reqSeq = useRef(0)
  const debounceRef = useRef<number | undefined>(undefined)

  const notify = (text: string, ok: boolean) => {
    setMessage(text)
    setOkMsg(ok)
    window.setTimeout(() => setMessage((v) => (v === text ? '' : v)), 2200)
  }

  const loadStats = async () => {
    try {
      const res = await Rest.memoryStats()
      setStats(res || null)
      return res
    } catch (error: any) {
      notify(error?.message || '加载记忆概览失败', false)
      return null
    }
  }

  const loadEntries = async (offset: number, q: string, tag: string, append = false) => {
    const seq = ++reqSeq.current
    setEntryLoading(true)
    try {
      const res: any = await Rest.memoryEntries(50, offset, q, tag)
      if (seq !== reqSeq.current) return
      const list = Array.isArray(res?.entries) ? res.entries : []
      setEntryTotal(Number(res?.total ?? (append ? entryTotal + list.length : list.length)))
      setEntries((prev) => (append ? [...prev, ...list] : list))
      setEntryOffset(list.length ? offset + list.length : offset)
    } catch (error: any) {
      if (seq === reqSeq.current) notify(error?.message || '加载记忆条目失败', false)
    } finally {
      if (seq === reqSeq.current) setEntryLoading(false)
    }
  }

  const loadCompactions = async () => {
    try {
      const res: any = await Rest.memoryCompactions(20)
      setCompactions(Array.isArray(res?.items) ? res.items : [])
      setCompactionTotal(Number(res?.total ?? 0))
    } catch (error: any) {
      notify(error?.message || '加载合并精简历史失败', false)
    }
  }

  const loadEvolutions = async () => {
    try {
      const res: any = await Rest.memoryEvolutions(20)
      setEvolutions(Array.isArray(res?.items) ? res.items : [])
      setEvolutionTotal(Number(res?.total ?? 0))
    } catch (error: any) {
      notify(error?.message || '加载进化历史失败', false)
    }
  }

  const loadLogs = async (offset: number, append = false) => {
    setLogLoading(true)
    try {
      const res: any = await Rest.memorySessionLogs(50, offset)
      const list = Array.isArray(res?.items) ? res.items : []
      setLogTotal(Number(res?.total ?? list.length))
      setLogs((prev) => (append ? [...prev, ...list] : list))
      setLogOffset(list.length ? offset + list.length : offset)
    } catch (error: any) {
      notify(error?.message || '加载会话日志失败', false)
    } finally {
      setLogLoading(false)
    }
  }

  useEffect(() => {
    void loadStats()
    void loadEntries(0, '', '', false)
  }, [])

  useEffect(() => {
    if (debounceRef.current) window.clearTimeout(debounceRef.current)
    debounceRef.current = window.setTimeout(() => {
      void loadEntries(0, query, tagFilter, false)
    }, 300)
    return () => {
      if (debounceRef.current) window.clearTimeout(debounceRef.current)
    }
  }, [query, tagFilter])

  // 高亮目标日志出现后滚动到可见位置
  useEffect(() => {
    if (!highlightLog) return
    const timer = window.setTimeout(() => {
      highlightLogRef.current?.scrollIntoView({ block: 'center', behavior: 'smooth' })
    }, 120)
    return () => window.clearTimeout(timer)
  }, [highlightLog, logs, view])

  const runRecall = async () => {
    const q = recallQuery.trim()
    if (!q) return
    setRecallResult(null)
    try {
      const res = await Rest.memoryRecall(q)
      setRecallResult(res)
    } catch (error: any) {
      notify(error?.message || '召回失败', false)
    }
  }

  const openLog = async (name: string) => {
    try {
      const res = await Rest.memorySessionLog(name)
      setLogPreview(res)
    } catch (error: any) {
      notify(error?.message || '读取日志失败', false)
    }
  }

  const goCompactions = () => {
    setView('compactions')
    void loadCompactions()
  }

  const goEvolutions = () => {
    setView('evolutions')
    void loadEvolutions()
  }

  const goLogs = () => {
    setView('logs')
    setLogPreview(null)
    void loadLogs(0, false)
  }

  const stopProgressPolling = () => {
    if (progressTimer.current) {
      window.clearInterval(progressTimer.current)
      progressTimer.current = undefined
    }
  }

  const pollProgress = async () => {
    try {
      const res = await Rest.memoryProgress()
      setJobProgress(res)
    } catch {
      /* 轮询失败不影响主流程 */
    }
  }

  useEffect(() => () => stopProgressPolling(), [])

  const runPending = async (label: string, action: string) => {
    if (pendingBusy) return
    setPendingBusy(action)
    setJobProgress(null)
    stopProgressPolling()
    void pollProgress()
    progressTimer.current = window.setInterval(() => void pollProgress(), 1000)
    try {
      const res: any = await Rest.memoryAction(action)
      // 用后端返回的结果首行做提示：跳过时能直接看到「跳过：所有会话日志已提取」
      // 这类原因，而不是一律显示「已完成」却看不到任何数字变化
      const fullText = String(res?.text || '').trim()
      const firstLine = fullText.split('\n')[0].trim()
      // 完整结果留在「待处理事项」下方：这次处理了多少、产出多少、跳过原因是什么
      const data = res?.data || {}
      const logs: string[] = Array.isArray(data?.processed_logs) ? data.processed_logs : []
      const entries: string[] = Array.isArray(data?.extracted_ids) ? data.extracted_ids : []
      const mergeDetails: any[] = Array.isArray(data?.merge_details) ? data.merge_details : []
      const evolutions: any[] = Array.isArray(data?.evolutions) ? data.evolutions : []
      setLastJob({
        label,
        text: fullText || `${label}已完成`,
        ok: res?.ok !== false,
        logs,
        entries,
        mergeDetails,
        evolutions,
        compactionId: String(data?.compaction_id || ''),
      })
      notify(firstLine || `${label}已完成`, true)
      await loadStats()
      await loadEntries(0, query, tagFilter, false)
    } catch (error: any) {
      notify(error?.message || `${label}失败`, false)
    } finally {
      stopProgressPolling()
      setPendingBusy('')
      setJobProgress(null)
    }
  }

  const mdPending = Number(stats?.md_pending ?? 0)
  const unconsumedCount = Number(stats?.unconsumed ?? 0)
  const unevolvedCount = Number(stats?.unevolved ?? 0)
  const totalEntries = Number(stats?.layer1_entries ?? entryTotal)
  const compactionCount = Number(stats?.compaction_logs ?? 0)
  const evolutionCount = Number(stats?.evolution_logs ?? 0)
  const logCount = Number(stats?.md_total ?? 0)

  const techRows = useMemo(
    () => TECH_KEYS.filter((k) => stats && stats[k] !== undefined && k !== 'unconsumed'),
    [stats],
  )

  if (view === 'compactions') {
    return (
      <div className="mem-panel">
        {message && <div className={`panel-toast badge ${okMsg ? 'ok' : 'err'}`}>{message}</div>}
        <div className="mem-subview">
          <div className="mem-subview-head">
            <button className="mem-back" onClick={() => setView('main')}>
              ← 返回记忆
            </button>
            <div className="mem-head-title">合并精简历史 {compactionTotal || compactionCount} 次</div>
            <div className="mem-subview-desc">
              合并精简会把相近、重复的记忆合并成一条，并淘汰低价值条目。
              按时间倒序，点任意一条展开，可看到每一组「合并了哪几条 → 合并成什么」。
            </div>
          </div>
          {compactions.length === 0 && <div className="info-line">暂无合并精简记录</div>}
          {compactions.map((item) => {
            const id = String(item?.compaction_id || '')
            const open = openCompaction === id
            const details: any[] = Array.isArray(item?.merge_details) ? item.merge_details : []
            return (
              <div className={`mem-compaction${open ? ' open' : ''}`} key={id || Math.random()}>
                <div
                  className="mem-compaction-head"
                  onClick={() => setOpenCompaction(open ? '' : id)}
                >
                  <span className="mem-caret">{open ? '▾' : '▸'}</span>
                  <span className="mem-compaction-time">{fmtTime(id.replace('compact_', '').replace(/_/g, ' '))}</span>
                  <span className="mem-chip">{item?.trigger === 'manual' ? '手动' : '自动'}</span>
                  <span className="mem-compaction-count">
                    {fmtNum(item?.layer1_before)} 条 → {fmtNum(item?.layer1_after)} 条
                  </span>
                </div>
                <div className="mem-compaction-meta">
                  合并 {fmtNum(item?.merged_groups ?? item?.merged ?? 0)} 组 · 淘汰{' '}
                  {fmtNum(item?.evicted ?? 0)} 条 · 耗时{' '}
                  {(Number(item?.duration_ms || 0) / 1000).toFixed(1)} 秒
                </div>
                {open && (
                  <div className="mem-compaction-detail">
                    {details.length === 0 && <div className="info-line">本次合并精简没有合并明细</div>}
                    {details.map((group, gi) => {
                      const reasons: string[] = Array.isArray(group?.reason) ? group.reason : []
                      const from: any[] = Array.isArray(group?.merged_from) ? group.merged_from : []
                      return (
                        <div className="mem-merge-group" key={gi}>
                          <div className="mem-merge-reason">
                            <span>合并原因</span>
                            {reasons.map((r) => (
                              <span className="mem-chip" key={r}>
                                {MERGE_REASON_LABEL[r] || r}
                              </span>
                            ))}
                          </div>
                          {from.map((src, si) => (
                            <div className="mem-merge-src" key={src?.id || si}>
                              <div className="mem-merge-src-label">原条目 {si + 1}</div>
                              <div className="mem-merge-src-text">{src?.content || ''}</div>
                            </div>
                          ))}
                          <div className="mem-merge-down">↓ 合并为</div>
                          <div className="mem-merge-dst">{group?.merged_into || ''}</div>
                        </div>
                      )
                    })}
                  </div>
                )}
              </div>
            )
          })}
        </div>
      </div>
    )
  }

  if (view === 'evolutions') {
    return (
      <div className="mem-panel">
        {message && <div className={`panel-toast badge ${okMsg ? 'ok' : 'err'}`}>{message}</div>}
        <div className="mem-subview">
          <div className="mem-subview-head">
            <button className="mem-back" onClick={() => setView('main')}>
              ← 返回记忆
            </button>
            <div className="mem-head-title">进化历史 {evolutionTotal || evolutionCount} 次</div>
            <div className="mem-subview-desc">按时间倒序。展开可看每条进化结论及其来源条目。</div>
          </div>
          {evolutions.length === 0 && <div className="info-line">暂无进化记录</div>}
          {evolutions.map((item) => {
            const id = String(item?.evolution_id || '')
            const open = openEvolution === id
            const types: string[] = Array.isArray(item?.types_executed) ? item.types_executed : []
            const evos: any[] = Array.isArray(item?.evolutions) ? item.evolutions : []
            return (
              <div className={`mem-compaction${open ? ' open' : ''}`} key={id || Math.random()}>
                <div className="mem-compaction-head" onClick={() => setOpenEvolution(open ? '' : id)}>
                  <span className="mem-caret">{open ? '▾' : '▸'}</span>
                  <span className="mem-compaction-time">{fmtTime(item?.timestamp)}</span>
                  <span className="mem-compaction-count">{evos.length} 条结论</span>
                </div>
                <div className="mem-compaction-meta">
                  {types.map((t) => (
                    <span className="mem-chip" key={t} style={{ marginRight: 6 }}>
                      {EVO_TYPE_LABEL[t] || t}
                    </span>
                  ))}
                  来源条目 {fmtNum(item?.stats?.layer0_consumed ?? 0)} 条
                </div>
                {open && (
                  <div className="mem-compaction-detail">
                    {evos.length === 0 && <div className="info-line">本次进化没有产出</div>}
                    {evos.map((evo, ei) => {
                      const src: string[] = Array.isArray(evo?.sources) ? evo.sources : []
                      return (
                        <div className="mem-evo-item" key={evo?.id || ei}>
                          <div style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
                            <span className="mem-chip mem-chip-ok">
                              {EVO_TYPE_LABEL[evo?.type] || evo?.type || '结论'}
                            </span>
                            {evo?.confidence !== undefined && (
                              <span className="mem-chip">
                                置信度 {Math.round(Number(evo.confidence) * 100)}%
                              </span>
                            )}
                          </div>
                          <div className="mem-evo-text">{evo?.conclusion || ''}</div>
                          {src.length > 0 && (
                            <div className="mem-evo-sources">
                              <span>来源：</span>
                              {src.map((sid) => (
                                <button
                                  key={sid}
                                  className="mem-link"
                                  onClick={() => {
                                    setView('main')
                                    setQuery(sid)
                                  }}
                                >
                                  {sid}
                                </button>
                              ))}
                            </div>
                          )}
                        </div>
                      )
                    })}
                  </div>
                )}
              </div>
            )
          })}
        </div>
      </div>
    )
  }

  if (view === 'logs') {
    return (
      <div className="mem-panel">
        {message && <div className={`panel-toast badge ${okMsg ? 'ok' : 'err'}`}>{message}</div>}
        <div className="mem-subview">
          <div className="mem-subview-head">
            <button className="mem-back" onClick={() => setView('main')}>
              ← 返回记忆
            </button>
            <div className="mem-head-title">会话日志 {logTotal || logCount} 个</div>
            <div className="mem-subview-desc">
              点一行查看原文；日志可正查产出条目，条目可反查来源日志。
            </div>
          </div>
          {logLoading && logs.length === 0 && <div className="info-line">加载中…</div>}
          {!logLoading && logs.length === 0 && <div className="info-line">暂无会话日志</div>}
          <div>
            {logs.map((item, idx) => (
              <div
                className={`mem-log-row${item?.name && item.name === highlightLog ? ' mem-log-row-highlight' : ''}`}
                key={`${item?.name || idx}-${idx}`}
                ref={item?.name && item.name === highlightLog ? highlightLogRef : undefined}
              >
                <div className="mem-log-main" onClick={() => void openLog(String(item?.name || ''))}>
                  <div className="mem-log-name" title={item?.path}>
                    {item?.name}
                  </div>
                  <div className="mem-log-meta">
                    {Math.max(1, Math.round(Number(item?.size || 0) / 1024))} KB · {item?.mtime || '—'} · 产出{' '}
                    {fmtNum(item?.entry_count ?? 0)} 条记忆
                  </div>
                </div>
                {(() => {
                  const extracted = Number(item?.entry_count ?? 0) > 0
                  return (
                    <div className="mem-log-actions">
                      <span
                        className={`mem-chip ${
                          item?.status === 'extracted'
                            ? 'mem-chip-ok'
                            : item?.status === 'pending'
                              ? 'mem-chip-warn'
                              : ''
                        }`}
                      >
                        {item?.status === 'extracted'
                          ? '已提取'
                          : item?.status === 'partial'
                            ? '部分提取'
                            : item?.status === 'pending'
                              ? '未提取'
                              : '空文件'}
                      </span>
                      <button
                        className="mem-icon-btn"
                        title="打开"
                        onClick={() => onOpen?.(String(item?.path || ''))}
                      >
                        <ExternalLink size={13} />
                      </button>
                      <button
                        className="mem-icon-btn"
                        title="在资源管理器中定位"
                        onClick={() => onReveal?.(String(item?.path || ''))}
                      >
                        <FolderOpen size={13} />
                      </button>
                      <button
                        className="mem-icon-btn"
                        title="查看已提取的记忆"
                        disabled={!extracted}
                        onClick={() => {
                          setView('main')
                          setQuery(String(item?.name || ''))
                        }}
                      >
                        <Eye size={13} />
                      </button>
                    </div>
                  )
                })()}
              </div>
            ))}
          </div>
          {logs.length < logTotal && (
            <button
              className="mem-load-more"
              disabled={logLoading}
              onClick={() => void loadLogs(logOffset, true)}
            >
              加载更多（剩余 {logTotal - logs.length} 个）
            </button>
          )}
          {logPreview && (
            <div className="mem-log-preview">
              <div className="mem-log-preview-head">
                <span>{logPreview.name}</span>
                <button className="mem-link" onClick={() => setLogPreview(null)}>
                  收起预览
                </button>
              </div>
              <div className="mem-log-meta">
                只读预览{logPreview.truncated ? ' · 已截断' : ''}
              </div>
              <pre>{logPreview.content || ''}</pre>
            </div>
          )}
        </div>
      </div>
    )
  }

  return (
    <div className="mem-panel mem-panel-fill">
      {message && <div className={`panel-toast badge ${okMsg ? 'ok' : 'err'}`}>{message}</div>}

      <div className="mem-entry-cards">
        <button className="mem-entry-card" onClick={goLogs}>
          <span className="mem-entry-card-title">会话日志 {fmtNum(logCount)} 个</span>
          <span className="mem-entry-card-desc">看原文 / 定位磁盘 →</span>
        </button>
        <button className="mem-entry-card" onClick={goCompactions}>
          <span className="mem-entry-card-title">合并精简历史 {fmtNum(compactionCount)} 次</span>
          <span className="mem-entry-card-desc">看每次合并前后 →</span>
        </button>
        <button className="mem-entry-card" onClick={goEvolutions}>
          <span className="mem-entry-card-title">进化历史 {fmtNum(evolutionCount)} 次</span>
          <span className="mem-entry-card-desc">看来源与结论 →</span>
        </button>
      </div>

      <div className="mem-todo">
        <div className="mem-todo-title">待处理事项</div>
        {pendingBusy && (
          <div className="mem-job">
            <div className="mem-job-line">
              <span className="mem-job-title">
                {JOB_LABEL[pendingBusy] || pendingBusy}
                {jobProgress?.running ? '进行中' : '处理中…'}
              </span>
              <span className="mem-job-count">
                {jobProgress?.running
                  ? jobProgress?.indeterminate
                    ? `共 ${fmtNum(jobProgress?.total ?? 0)}${jobProgress?.unit ? ` ${jobProgress.unit}` : ''}`
                    : `已处理 ${fmtNum(jobProgress?.processed ?? 0)} / 共 ${fmtNum(jobProgress?.total ?? 0)}${jobProgress?.unit ? ` ${jobProgress.unit}` : ''}`
                  : '准备中…'}
              </span>
              <span className="mem-job-eta">
                {jobProgress?.eta_seconds !== null && jobProgress?.eta_seconds !== undefined
                  ? `预计还需 ${fmtSeconds(Number(jobProgress.eta_seconds))}`
                  : `已用时 ${fmtSeconds(Number(jobProgress?.elapsed_ms || 0) / 1000)}`}
              </span>
            </div>
            <div className={`mem-job-bar${jobProgress?.indeterminate ? ' is-indeterminate' : ''}`}>
              <span style={{ width: `${Math.round(Number(jobProgress?.percent || 0) * 100)}%` }} />
            </div>
            <div className="mem-job-stage">
              {jobProgress?.stage || '准备中…'}
              {!jobProgress?.indeterminate && jobProgress?.estimate_seconds
                ? ` · 本次预计约 ${fmtSeconds(Number(jobProgress.estimate_seconds))}`
                : ''}
            </div>
          </div>
        )}
        <div className="mem-todo-grid">
          <div className="mem-todo-cell">
            <div className="mem-todo-line">
              <span className="mem-todo-num">{fmtNum(mdPending)}</span>
              <span className="mem-todo-name">会话日志待提取</span>
            </div>
            <button
              className="mem-todo-btn"
              disabled={Boolean(pendingBusy)}
              onClick={() => void runPending('提取记忆', 'extract')}
            >
              {pendingBusy === 'extract' ? '提取中…' : '提取'}
            </button>
          </div>
          <div className="mem-todo-cell">
            <div className="mem-todo-line">
              <span className="mem-todo-num">{fmtNum(unconsumedCount)}</span>
              <span
                className="mem-todo-name"
                title="这里只统计上次整理之后新增的记忆条数。点「合并精简」会拿全部记忆做一次比对，找出与这些新增记忆重复或同主题的已有记忆并合并；已经整理过的旧记忆之间不会再互相合并，所以合并数量不会超过新增数量太多。"
              >
                新增记忆待合并
              </span>
            </div>
            <button
              className="mem-todo-btn"
              disabled={Boolean(pendingBusy)}
              onClick={() => void runPending('合并精简', 'compaction')}
            >
              {pendingBusy === 'compaction' ? '处理中…' : '合并精简'}
            </button>
          </div>
          <div className="mem-todo-cell">
            <div className="mem-todo-line">
              <span className="mem-todo-num">{fmtNum(unevolvedCount)}</span>
              <span className="mem-todo-name">记忆待进化</span>
            </div>
            <button
              className="mem-todo-btn"
              disabled={Boolean(pendingBusy)}
              onClick={() => void runPending('进化记忆', 'evolution')}
            >
              {pendingBusy === 'evolution' ? '处理中…' : '进化'}
            </button>
          </div>
        </div>
        {lastJob && (
          <div className={`mem-result${lastJob.ok ? '' : ' err'}`}>
            <div className="mem-result-head">
              <span className="mem-result-title">{lastJob.label}结果</span>
              <button className="mem-link" onClick={() => setLastJob(null)}>
                关闭
              </button>
            </div>
            <div className="mem-result-text" style={{ maxHeight: 260, overflowY: 'auto' }}>
              {lastJob.text}
            </div>
            {(lastJob.mergeDetails?.length ?? 0) > 0 && (
              <details className="mem-result-merge" open>
                <summary>
                  查看合并明细：{lastJob.mergeDetails!.length} 组，哪几条合并成了哪一条
                </summary>
                {lastJob.mergeDetails!.map((group, gi) => {
                  const reasons: string[] = Array.isArray(group?.reason) ? group.reason : []
                  const from: any[] = Array.isArray(group?.merged_from) ? group.merged_from : []
                  return (
                    <div className="mem-merge-group" key={gi}>
                      <div className="mem-merge-reason">
                        <span>第 {gi + 1} 组 · 合并原因</span>
                        {reasons.map((r) => (
                          <span className="mem-chip" key={r}>
                            {MERGE_REASON_LABEL[r] || r}
                          </span>
                        ))}
                      </div>
                      {from.map((src, si) => (
                        <div className="mem-merge-src" key={src?.id || si}>
                          <div className="mem-merge-src-label">
                            原条目 {si + 1}
                            {src?.id ? `（${src.id}）` : ''}
                          </div>
                          <div className="mem-merge-src-text">{src?.content || ''}</div>
                        </div>
                      ))}
                      <div className="mem-merge-down">↓ 合并为</div>
                      <div className="mem-merge-dst">{group?.merged_into || ''}</div>
                    </div>
                  )
                })}
                <button
                  className="mem-link"
                  onClick={() => {
                    const target = lastJob.compactionId || ''
                    setView('compactions')
                    setOpenCompaction(target)
                    void loadCompactions()
                  }}
                >
                  在合并精简历史中查看这条记录 →
                </button>
              </details>
            )}
            {(lastJob.evolutions?.length ?? 0) > 0 && (
              <details className="mem-result-merge" open>
                <summary>
                  查看 {lastJob.evolutions!.length} 条进化结论：点任意一条可在记忆库中定位这条新记忆
                </summary>
                {lastJob.evolutions!.map((evo, ei) => {
                  const conclusion = String(evo?.conclusion || '')
                  const typeLabel = EVO_TYPE_LABEL[String(evo?.type || '')] || String(evo?.type || '')
                  const sources: string[] = Array.isArray(evo?.sources) ? evo.sources : []
                  return (
                    <div className="mem-merge-group" key={evo?.id || ei}>
                      <div className="mem-merge-reason">
                        <span>第 {ei + 1} 条</span>
                        <span className="mem-chip mem-chip-ok">{typeLabel}</span>
                        {evo?.confidence !== undefined && (
                          <span className="mem-chip">
                            置信度 {Math.round(Number(evo.confidence) * 100)}%
                          </span>
                        )}
                      </div>
                      <button
                        className="mem-link"
                        style={{ textAlign: 'left', whiteSpace: 'normal' }}
                        title="在记忆库中定位这条新结论"
                        onClick={() => setQuery(conclusion.slice(0, 24))}
                      >
                        {conclusion}
                      </button>
                      <div className="mem-merge-src-label">
                        {sources.length > 0
                          ? `来源条目：${sources.join('、')}`
                          : '来源条目：本次模型未给出（可在进化历史里按结论定位）'}
                      </div>
                    </div>
                  )
                })}
                <button
                  className="mem-link"
                  onClick={() => {
                    setView('evolutions')
                    void loadEvolutions()
                  }}
                >
                  在进化历史中查看这次记录 →
                </button>
              </details>
            )}
            {(lastJob.logs?.length ?? 0) + (lastJob.entries?.length ?? 0) > 0 && (
              <div className="mem-result-links">
                {lastJob.logs && lastJob.logs.length > 0 && (
                  <span className="mem-result-link-row">
                    <span>处理的日志：</span>
                    {lastJob.logs.map((name) => (
                      <button
                        className="mem-link"
                        key={name}
                        title={name}
                        onClick={() => {
                          setView('logs')
                          setLogPreview(null)
                          setHighlightLog(name)
                          void loadLogs(0, false)
                          void openLog(name)
                        }}
                      >
                        {name}
                      </button>
                    ))}
                  </span>
                )}
                {lastJob.entries && lastJob.entries.length > 0 && (
                  <span className="mem-result-link-row">
                    <span>提取的记忆：</span>
                    {lastJob.entries.map((id) => (
                      <button
                        className="mem-link"
                        key={id}
                        title={`在记忆库中查看 ${id}`}
                        onClick={() => setQuery(id)}
                      >
                        {id}
                      </button>
                    ))}
                  </span>
                )}
              </div>
            )}
          </div>
        )}
      </div>

      <div className="panel-block mem-entries-block">
        <div className="mem-entries-head">
          <h4 className="mem-entries-title" style={{ margin: 0 }}>记忆库 {fmtNum(totalEntries)} 条记忆</h4>
          <span className="mem-entries-meta">
            共 {fmtNum(entryTotal)} 条匹配 · 每页 50
          </span>
        </div>
        <div className="mem-search-row">
          <div className="mem-search-field">
            <input
              value={query}
              placeholder="搜索内容 / 标签 / 来源会话"
              onChange={(event) => setQuery(event.target.value)}
            />
            {query && (
              <button
                className="mem-search-clear"
                title="清空已输入的过滤条件"
                onClick={() => setQuery('')}
              >
                ×
              </button>
            )}
          </div>
          {tagFilter && (
            <button
              className="mem-tag-clear"
              title="清除标签过滤条件"
              onClick={() => setTagFilter('')}
            >
              {tagFilter} ×
            </button>
          )}
        </div>
        {entryLoading && entries.length === 0 && <div className="info-line">加载中…</div>}
        {!entryLoading && entries.length === 0 && (
          <div className="info-line">
            {query || tagFilter ? '没有匹配的记忆条目' : '暂无记忆条目'}
          </div>
        )}
        <div className="mem-list-scroll">
        {entries.map((item, idx) => (
          <div className="mem-item" key={`${item?.id || idx}-${idx}`}>
            <div className="mem-entry-text">
              {item?.content}
            </div>
            <div className="mem-entry-meta">
              {(() => {
                const allTags: string[] = Array.isArray(item?.tags) ? item.tags : []
                const evoType = allTags.find((t: string) => Boolean(TAG_LABEL[t]))
                const evoTypeLabel = evoType ? TAG_LABEL[evoType] : ''
                const plainTags = allTags.filter(
                  (t: string) => !HIDDEN_TAGS.has(t) && !TAG_LABEL[t],
                )
                return (
                  <>
                    {plainTags.map((tag: string) => (
                      <button
                        key={tag}
                        className="mem-tag-btn"
                        onClick={() => setTagFilter(tag)}
                        title={`点击后只看带「${tag}」标签的记忆`}
                      >
                        {tag}
                      </button>
                    ))}
                    {item?.kind === 'merged' && (
                      <span className="mem-chip mem-chip-merged">已合并</span>
                    )}
                    {isEvoProduct(item) ? (
                      <span
                        className="mem-chip mem-chip-merged"
                        title={
                          '进化记忆：由多条记忆归纳出来的新结论，不是原始记录' +
                          (evoType && EVO_TYPE_HINT[evoType] ? `\n${EVO_TYPE_HINT[evoType]}` : '')
                        }
                      >
                        进化记忆{evoTypeLabel ? ` · ${evoTypeLabel}` : ''}
                      </span>
                    ) : (
                      item?.kind === 'evolved' && (
                        <span
                          className="mem-chip mem-chip-origin"
                          title="原始记忆：已被进化流程读取并归纳过，本身仍是原始记录；归纳出的新结论见标记「进化记忆」的条目"
                        >
                          原始记忆 · 已参与进化
                        </span>
                      )
                    )}
                  </>
                )
              })()}
              {item?.session && (
                <button
                  className="mem-link"
                  onClick={() => {
                    void openLog(String(item.session))
                    setView('logs')
                    void loadLogs(0, false)
                  }}
                  title="查看来源会话日志"
                >
                  来源：{item.session}
                </button>
              )}
              {item?.id && <span className="mem-copy">{item.id}</span>}
              {item?.created_at && <span className="mem-entry-time">{fmtTime(item.created_at)}</span>}
            </div>
          </div>
        ))}
        {entries.length < entryTotal && (
          <button
            className="mem-load-more"
            disabled={entryLoading}
            onClick={() => void loadEntries(entryOffset, query, tagFilter, true)}
          >
            加载更多（剩余 {entryTotal - entries.length} 条）
          </button>
        )}
        </div>
      </div>

      <details className="mem-tech">
        <summary>技术信息：存储方式 · 索引文件行数 · 估算词元 · 元数据条目数（默认收起）</summary>
        <div style={{ marginTop: 6 }}>
          {techRows.length === 0 && <div className="info-line">暂无技术信息</div>}
          {techRows.map((key) => (
            <div className="mem-tech-row" key={key}>
              <div className="mem-tech-label" title={TECH_LABEL[key]?.hint || ''}>
                {TECH_LABEL[key]?.label || key}
              </div>
              <div className="mem-tech-value">{String(stats?.[key] ?? '')}</div>
              {TECH_LABEL[key]?.hint && (
                <div className="mem-tech-hint">{TECH_LABEL[key].hint}</div>
              )}
            </div>
          ))}
        </div>
      </details>

      <details className="mem-debug">
        <summary>召回测试（调试，默认收起）</summary>
        <div className="recall-row" style={{ marginTop: 8 }}>
          <input
            value={recallQuery}
            placeholder="输入查询词，测试记忆召回"
            onChange={(event) => setRecallQuery(event.target.value)}
            onKeyDown={(event) => {
              if (event.key === 'Enter') void runRecall()
            }}
          />
          <button onClick={() => void runRecall()}>召回</button>
        </div>
        {recallResult && (
          <div className="mem-recall-result">
            {(recallResult?.final_items || []).length === 0 && (
              <div className="info-line">没有命中记忆</div>
            )}
            {(recallResult?.final_items || []).map((item: any, idx: number) => (
              <div className="mem-recall-item" key={`${item?.id || idx}-${idx}`}>
                <span className="mem-recall-score">
                  {item?.score !== undefined ? Number(item.score).toFixed(4) : 'N/A'}
                </span>
                <span className="mem-recall-text">{item?.content || item?.text || ''}</span>
                {item?.id && <span className="mem-recall-id">{item.id}</span>}
                {item?.session && <span className="mem-recall-session">{item.session}</span>}
              </div>
            ))}
            {Array.isArray(recallResult?.stages) && recallResult.stages.length > 0 && (
              <details className="mem-tech">
                <summary>查看各阶段（{recallResult.stages.length}）</summary>
                <pre style={{ whiteSpace: 'pre-wrap', fontSize: 11 }}>
                  {recallResult.stages
                    .map(
                      (s: any, i: number) =>
                        `[${i + 1}] ${s?.stage_name || '阶段'} (${s?.count ?? 0} 条)`,
                    )
                    .join('\n')}
                </pre>
              </details>
            )}
          </div>
        )}
      </details>
    </div>
  )
}
