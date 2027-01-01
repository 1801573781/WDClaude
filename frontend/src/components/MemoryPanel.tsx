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

  const runPending = async (label: string, action: string) => {
    if (pendingBusy) return
    setPendingBusy(action)
    try {
      await Rest.memoryAction(action)
      notify(`${label}已完成`, true)
      await loadStats()
      await loadEntries(0, query, tagFilter, false)
    } catch (error: any) {
      notify(error?.message || `${label}失败`, false)
    } finally {
      setPendingBusy('')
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
              <div className="mem-log-row" key={`${item?.name || idx}-${idx}`}>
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
        <button className="mem-entry-card" onClick={goCompactions}>
          <span className="mem-entry-card-title">合并精简历史 {fmtNum(compactionCount)} 次</span>
          <span className="mem-entry-card-desc">看每次合并前后 →</span>
        </button>
        <button className="mem-entry-card" onClick={goEvolutions}>
          <span className="mem-entry-card-title">进化历史 {fmtNum(evolutionCount)} 次</span>
          <span className="mem-entry-card-desc">看来源与结论 →</span>
        </button>
        <button className="mem-entry-card" onClick={goLogs}>
          <span className="mem-entry-card-title">会话日志 {fmtNum(logCount)} 个</span>
          <span className="mem-entry-card-desc">看原文 / 定位磁盘 →</span>
        </button>
      </div>

      <div className="mem-todo">
        <div className="mem-todo-title">待处理事项</div>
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
              <span className="mem-todo-name">记忆待合并精简</span>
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
