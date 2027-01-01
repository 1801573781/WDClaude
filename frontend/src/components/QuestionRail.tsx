import {
  useEffect,
  useRef,
  useState,
  type MouseEvent as ReactMouseEvent,
  type PointerEvent as ReactPointerEvent,
} from 'react'

export interface RailAnchor {
  id: string
  text: string
}

interface RailMetrics {
  top: number
  scrollHeight: number
  clientHeight: number
  trackHeight: number
}

function clamp(value: number, min: number, max: number): number {
  return Math.max(min, Math.min(max, value))
}

export default function QuestionRail({
  anchors,
  activeId,
  onJump,
}: {
  anchors: RailAnchor[]
  activeId: string
  onJump: (id: string) => void
}) {
  const [open, setOpen] = useState(false)
  const [dragging, setDragging] = useState(false)
  const [tip, setTip] = useState<{ text: string; top: number; left: number } | null>(null)
  const [metrics, setMetrics] = useState<RailMetrics>({
    top: 0,
    scrollHeight: 0,
    clientHeight: 0,
    trackHeight: 0,
  })

  const closeTimer = useRef<number | null>(null)
  const zoneRef = useRef<HTMLDivElement>(null)
  const panelRef = useRef<HTMLElement>(null)
  const scrollRef = useRef<HTMLDivElement>(null)
  const trackRef = useRef<HTMLDivElement>(null)
  const draggingRef = useRef(false)
  const cleanupDragRef = useRef<(() => void) | null>(null)

  const cancelClose = () => {
    if (closeTimer.current) {
      window.clearTimeout(closeTimer.current)
      closeTimer.current = null
    }
  }

  const measure = () => {
    const el = scrollRef.current
    if (!el) return
    const track = trackRef.current
    setMetrics({
      top: el.scrollTop,
      scrollHeight: el.scrollHeight,
      clientHeight: el.clientHeight,
      trackHeight: track ? track.clientHeight : 0,
    })
  }

  useEffect(() => {
    return () => {
      if (closeTimer.current) window.clearTimeout(closeTimer.current)
      cleanupDragRef.current?.()
    }
  }, [])

  useEffect(() => {
    if (!open) return
    const raf = window.requestAnimationFrame(measure)
    const onResize = () => measure()
    window.addEventListener('resize', onResize)
    return () => {
      window.cancelAnimationFrame(raf)
      window.removeEventListener('resize', onResize)
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open, anchors.length])

  const scheduleClose = () => {
    cancelClose()
    closeTimer.current = window.setTimeout(() => {
      closeTimer.current = null
      if (draggingRef.current) return
      setOpen(false)
      setTip(null)
    }, 320)
  }

  const maxScroll = Math.max(0, metrics.scrollHeight - metrics.clientHeight)
  const scrollable = maxScroll > 1 && metrics.trackHeight > 0
  const thumbHeight = scrollable
    ? Math.min(
        metrics.trackHeight,
        Math.max(
          32,
          (metrics.clientHeight / Math.max(1, metrics.scrollHeight)) * metrics.trackHeight,
        ),
      )
    : 0
  const thumbTop = scrollable
    ? (metrics.top / maxScroll) * Math.max(0, metrics.trackHeight - thumbHeight)
    : 0

  const startDrag = (event: ReactPointerEvent<HTMLElement>, jumpToY?: number) => {
    const scrollEl = scrollRef.current
    const track = trackRef.current
    if (!scrollEl || !track) return
    const trackRect = track.getBoundingClientRect()
    const innerMax = scrollEl.scrollHeight - scrollEl.clientHeight
    if (innerMax <= 0) return

    const usable = Math.max(1, trackRect.height - thumbHeight)
    if (jumpToY !== undefined) {
      const ratio = clamp((jumpToY - trackRect.top - thumbHeight / 2) / usable, 0, 1)
      scrollEl.scrollTop = ratio * innerMax
    }

    cancelClose()
    draggingRef.current = true
    setDragging(true)
    const startY = event.clientY
    const startTop = scrollEl.scrollTop

    const onMove = (ev: PointerEvent) => {
      const dy = ev.clientY - startY
      scrollEl.scrollTop = clamp(startTop + (dy / usable) * innerMax, 0, innerMax)
    }

    const cleanup = () => {
      window.removeEventListener('pointermove', onMove)
      window.removeEventListener('pointerup', onEnd)
      window.removeEventListener('pointercancel', onEnd)
      cleanupDragRef.current = null
    }

    const onEnd = (ev: PointerEvent) => {
      cleanup()
      draggingRef.current = false
      setDragging(false)
      const inRect = (rect?: DOMRect) =>
        Boolean(
          rect &&
            ev.clientX >= rect.left &&
            ev.clientX <= rect.right &&
            ev.clientY >= rect.top &&
            ev.clientY <= rect.bottom,
        )
      if (
        !inRect(zoneRef.current?.getBoundingClientRect()) &&
        !inRect(panelRef.current?.getBoundingClientRect())
      ) {
        scheduleClose()
      }
    }

    cleanupDragRef.current = cleanup
    window.addEventListener('pointermove', onMove)
    window.addEventListener('pointerup', onEnd)
    window.addEventListener('pointercancel', onEnd)
  }

  const onTrackPointerDown = (event: ReactPointerEvent<HTMLDivElement>) => {
    if (event.target !== event.currentTarget) return
    event.preventDefault()
    event.stopPropagation()
    event.currentTarget.setPointerCapture?.(event.pointerId)
    startDrag(event, event.clientY)
  }

  const onThumbPointerDown = (event: ReactPointerEvent<HTMLDivElement>) => {
    event.preventDefault()
    event.stopPropagation()
    event.currentTarget.setPointerCapture?.(event.pointerId)
    startDrag(event)
  }

  const showTip = (event: ReactMouseEvent<HTMLButtonElement>, text: string) => {
    const rect = event.currentTarget.getBoundingClientRect()
    const panelRect = panelRef.current?.getBoundingClientRect()
    const left = (panelRect ? panelRect.left : rect.left) - 12
    const centerY = rect.top + rect.height / 2
    const top = clamp(centerY, 60, window.innerHeight - 60)
    setTip({ text, top, left })
  }

  const renderRow = (anchor: RailAnchor) => {
    const preview = anchor.text.length > 48 ? `${anchor.text.slice(0, 48)}…` : anchor.text
    const tipText = anchor.text.length > 180 ? `${anchor.text.slice(0, 180)}…` : anchor.text
    const isActive = activeId === anchor.id
    return (
      <button
        key={anchor.id}
        type="button"
        className={`chat-rail-row${isActive ? ' active' : ''}`}
        onClick={() => onJump(anchor.id)}
        onMouseEnter={(event) => showTip(event, tipText)}
        onMouseLeave={() => setTip(null)}
      >
        <span className="chat-rail-text">{preview}</span>
        <span className="chat-rail-dash" />
      </button>
    )
  }

  return (
    <>
      <div
        ref={zoneRef}
        className={`chat-rail-zone${open ? ' open' : ''}`}
        onMouseEnter={() => {
          cancelClose()
          setOpen(true)
        }}
        onMouseLeave={() => {
          setTip(null)
          if (!draggingRef.current) scheduleClose()
        }}
      >
        {open ? (
          <nav
            ref={panelRef}
            className="chat-rail-panel"
            aria-label="问题导航"
            onMouseLeave={() => setTip(null)}
          >
            <div
              ref={scrollRef}
              className="chat-rail-scroll"
              onMouseLeave={() => setTip(null)}
              onScroll={() => {
                measure()
                setTip(null)
              }}
            >
              {anchors.map(renderRow)}
            </div>
            <div
              ref={trackRef}
              className={`chat-rail-track${scrollable ? '' : ' hidden'}${
                dragging ? ' dragging' : ''
              }`}
              onPointerDown={onTrackPointerDown}
              onWheel={(event) => {
                const el = scrollRef.current
                if (el) el.scrollTop += event.deltaY
              }}
            >
              <div
                className="chat-rail-thumb"
                style={{
                  height: `${thumbHeight}px`,
                  transform: `translateY(${thumbTop}px)`,
                }}
                onPointerDown={onThumbPointerDown}
              />
            </div>
          </nav>
        ) : (
          <nav className="chat-rail" aria-label="问题锚点">
            {anchors.map((anchor) => (
              <button
                key={anchor.id}
                type="button"
                className={`chat-rail-item${activeId === anchor.id ? ' active' : ''}`}
                aria-label="跳转到该问题"
                onClick={() => onJump(anchor.id)}
              >
                <span className="chat-rail-dash" />
              </button>
            ))}
          </nav>
        )}
      </div>
      {open && tip && (
        <div className="chat-rail-tip" style={{ top: tip.top, left: tip.left }}>
          {tip.text}
        </div>
      )}
    </>
  )
}
