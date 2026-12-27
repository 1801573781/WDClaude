import { useEffect, useLayoutEffect, useRef, useState } from 'react'

export interface CopyMenuItem {
  label: string
  value: string
}

export interface CopyMenuState {
  x: number
  y: number
  items: CopyMenuItem[]
}

function legacyCopy(text: string): boolean {
  try {
    const area = document.createElement('textarea')
    area.value = text
    area.style.position = 'fixed'
    area.style.top = '-1000px'
    area.style.opacity = '0'
    document.body.appendChild(area)
    area.focus()
    area.select()
    const ok = document.execCommand('copy')
    document.body.removeChild(area)
    return ok
  } catch {
    return false
  }
}

export async function copyToClipboard(text: string): Promise<boolean> {
  if (navigator.clipboard && window.isSecureContext) {
    try {
      await navigator.clipboard.writeText(text)
      return true
    } catch {
      return legacyCopy(text)
    }
  }
  return legacyCopy(text)
}

/**
 * 右键 / 按钮触发的复制菜单：列出「文件名 / 相对路径 / 绝对路径」，点击即复制。
 * 由调用方把 openCopyMenu 挂到行、文件树的 onContextMenu 或复制按钮上。
 */
export default function CopyMenu({
  menu,
  onClose,
  onCopied,
}: {
  menu: CopyMenuState | null
  onClose: () => void
  onCopied: (label: string, ok: boolean) => void
}) {
  const ref = useRef<HTMLDivElement>(null)
  const [pos, setPos] = useState({ x: 0, y: 0 })

  useLayoutEffect(() => {
    if (!menu) return
    const rect = ref.current?.getBoundingClientRect()
    const width = rect?.width || 240
    const height = rect?.height || 160
    setPos({
      x: Math.max(8, Math.min(menu.x, window.innerWidth - width - 8)),
      y: Math.max(8, Math.min(menu.y, window.innerHeight - height - 8)),
    })
  }, [menu])

  useEffect(() => {
    if (!menu) return
    const close = () => onClose()
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') onClose()
    }
    window.addEventListener('mousedown', close)
    window.addEventListener('wheel', close, { passive: true })
    window.addEventListener('resize', close)
    window.addEventListener('keydown', onKeyDown)
    return () => {
      window.removeEventListener('mousedown', close)
      window.removeEventListener('wheel', close)
      window.removeEventListener('resize', close)
      window.removeEventListener('keydown', onKeyDown)
    }
  }, [menu, onClose])

  if (!menu) return null

  const handlePick = async (item: CopyMenuItem) => {
    const ok = await copyToClipboard(item.value)
    onCopied(item.label, ok)
    onClose()
  }

  return (
    <div
      ref={ref}
      className="copy-menu"
      style={{ left: pos.x, top: pos.y }}
      onMouseDown={(event) => event.stopPropagation()}
      onContextMenu={(event) => event.preventDefault()}
    >
      <div className="copy-menu-title">复制</div>
      {menu.items.map((item, idx) => (
        <button
          key={idx}
          className="copy-menu-item"
          title={`点击复制：${item.value}`}
          onClick={() => void handlePick(item)}
        >
          <span className="copy-menu-label">{item.label}</span>
          <span className="copy-menu-value">{item.value}</span>
        </button>
      ))}
    </div>
  )
}
