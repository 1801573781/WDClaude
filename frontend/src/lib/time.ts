/** 前端共用的时间格式化工具。 */

function pad2(value: number, width = 2): string {
  return String(value).padStart(width, '0')
}

/** 把 ISO 时间格式化为本地 HH:MM:SS.mmm。 */
export function formatClock(iso?: string): string {
  if (!iso) return ''
  const date = new Date(iso)
  if (Number.isNaN(date.getTime())) return ''
  return `${pad2(date.getHours())}:${pad2(date.getMinutes())}:${pad2(date.getSeconds())}.${pad2(
    date.getMilliseconds(),
    3,
  )}`
}
