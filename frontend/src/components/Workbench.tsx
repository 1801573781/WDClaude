import { useState } from 'react'
import { Rest } from '../api/client'

const TABS = ['Todo', '产物', '文件', '记忆', 'Bug', 'Token', '项目'] as const
type Tab = (typeof TABS)[number]

interface Props {
  todos: any[]
  artifacts: any[]
  currentId: string | null
  tokens: any
}

export default function Workbench({ todos, artifacts, currentId, tokens }: Props) {
  const [tab, setTab] = useState<Tab>('Todo')
  const [data, setData] = useState<any>(null)
  const [message, setMessage] = useState('')

  const load = async (target: Tab) => {
    setTab(target)
    setMessage('')
    try {
      if (target === '记忆') {
        setData(await Rest.memoryStats())
      } else if (target === 'Bug') {
        setData(await Rest.bugStats())
      } else if (target === '文件') {
        setData(await Rest.projectTree('', 2))
      } else if (target === 'Token') {
        setData(tokens || (currentId ? await Rest.tokens(currentId) : null))
      } else if (target === '项目') {
        setData(await Rest.projectRoot())
      }
    } catch (error: any) {
      setMessage(error?.message || '加载失败')
      setData(null)
    }
  }

  return (
    <div className="workbench">
      <div className="workbench-head">工作台</div>
      <div className="tabs">
        {TABS.map((item) => (
          <div
            key={item}
            className={`tab ${tab === item ? 'active' : ''}`}
            onClick={() => load(item)}
          >
            {item}
          </div>
        ))}
      </div>
      <div className="panel-body">
        {message && <div className="badge err">{message}</div>}

        {tab === 'Todo' && (
          <div className="panel-block">
            <h4>任务计划</h4>
            {todos.length === 0 && <div className="info-line">暂无任务项</div>}
            {todos.map((item, idx) => (
              <div key={idx} className="kv">
                <span>{item.content || item.title || JSON.stringify(item)}</span>
                <span>{item.status}</span>
              </div>
            ))}
          </div>
        )}

        {tab === '产物' && (
          <div className="panel-block">
            <h4>产物（{artifacts.length}）</h4>
            {artifacts.length === 0 && <div className="info-line">暂无产物</div>}
            {artifacts.map((item, idx) => (
              <div key={idx} className="kv">
                <span>{item.name || item.path}</span>
                <span>{item.kind}</span>
              </div>
            ))}
          </div>
        )}

        {tab === '文件' && (
          <div className="panel-block">
            <h4>项目目录</h4>
            <pre style={{ fontSize: 11, whiteSpace: 'pre-wrap' }}>
              {data ? JSON.stringify(data, null, 2) : '点击标签加载'}
            </pre>
          </div>
        )}

        {tab === '记忆' && (
          <div>
            <div className="panel-actions">
              <button onClick={() => load('记忆')}>刷新</button>
              <button onClick={() => Rest.memoryAction('extract')}>提取</button>
              <button onClick={() => Rest.memoryAction('compaction')}>整理</button>
              <button onClick={() => Rest.memoryAction('evolution')}>进化</button>
            </div>
            <div className="panel-block">
              <h4>记忆概览</h4>
              <pre style={{ fontSize: 11, whiteSpace: 'pre-wrap' }}>
                {data ? JSON.stringify(data, null, 2) : '点击标签加载'}
              </pre>
            </div>
          </div>
        )}

        {tab === 'Bug' && (
          <div>
            <div className="panel-actions">
              <button onClick={() => load('Bug')}>刷新</button>
              <button onClick={() => Rest.bugAction('ext')}>提取</button>
            </div>
            <div className="panel-block">
              <h4>Bug 统计</h4>
              <pre style={{ fontSize: 11, whiteSpace: 'pre-wrap' }}>
                {data ? JSON.stringify(data, null, 2) : '点击标签加载'}
              </pre>
            </div>
          </div>
        )}

        {tab === 'Token' && (
          <div className="panel-block">
            <h4>Token 统计</h4>
            <pre style={{ fontSize: 11, whiteSpace: 'pre-wrap' }}>
              {data ? JSON.stringify(data, null, 2) : '暂无数据'}
            </pre>
          </div>
        )}

        {tab === '项目' && (
          <div className="panel-block">
            <h4>项目根</h4>
            <pre style={{ fontSize: 11, whiteSpace: 'pre-wrap' }}>
              {data ? JSON.stringify(data, null, 2) : '点击标签加载'}
            </pre>
          </div>
        )}
      </div>
    </div>
  )
}
