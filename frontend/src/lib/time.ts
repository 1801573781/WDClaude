/** 前端共用的时间格式化工具。 */

function pad2(value: number, width = 2): string {
  return String(value).padStart(width, '0')
}

/** 把 ISO 时间格式化为本地 YYYY-MM-DD HH:MM:SS.mmm。 */
export function formatClock(iso?: string): string {
  if (!iso) return ''
  const date = new Date(iso)
  if (Number.isNaN(date.getTime())) return ''
  return `${date.getFullYear()}-${pad2(date.getMonth() + 1)}-${pad2(date.getDate())} ${pad2(
    date.getHours(),
  )}:${pad2(date.getMinutes())}:${pad2(date.getSeconds())}.${pad2(date.getMilliseconds(), 3)}`
}

/** 把毫秒数格式化为自适应耗时：按需显示 小时/分/秒/毫秒，不显示高位零单位。 */
export function formatDuration(ms: number): string {
  if (!Number.isFinite(ms) || ms < 0) return ''
  const total = Math.round(ms)
  const hours = Math.floor(total / 3600000)
  const minutes = Math.floor((total % 3600000) / 60000)
  const seconds = Math.floor((total % 60000) / 1000)
  const millis = total % 1000
  const parts: string[] = []
  if (hours > 0) parts.push(`${hours}小时`)
  if (hours > 0 || minutes > 0) parts.push(`${minutes}分`)
  if (hours > 0 || minutes > 0 || seconds > 0) parts.push(`${seconds}秒`)
  parts.push(`${millis}毫秒`)
  return parts.join('')
}

/** 会话列表的完整时间：统一显示本地 YYYY-MM-DD HH:MM。 */
export function formatSessionTime(iso?: string): string {
  if (!iso) return ''
  const date = new Date(iso)
  if (Number.isNaN(date.getTime())) return ''
  return `${date.getFullYear()}-${pad2(date.getMonth() + 1)}-${pad2(date.getDate())} ${pad2(
    date.getHours(),
  )}:${pad2(date.getMinutes())}`
}
