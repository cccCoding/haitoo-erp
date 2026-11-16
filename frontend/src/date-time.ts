// 筛选时间统一使用香港时间（UTC+8），与浏览器所在时区无关。
export function hongKongDateTime(now = new Date()): string {
  return new Date(now.getTime() + 8 * 3600000).toISOString().slice(0, 16)
}
export function dateTimeInstant(value: string): string {
  if (!/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}$/.test(value)) throw new Error('请选择有效的日期和时分')
  const date = new Date(`${value}:00+08:00`)
  if (!Number.isFinite(date.getTime()) || hongKongDateTime(date) !== value) throw new Error('请选择有效的日期和时分')
  return date.toISOString()
}
export function expiredActivityRange(now = new Date()) {
  return { start: hongKongDateTime(new Date(now.getTime() - 72 * 3600000)), end: hongKongDateTime(now) }
}
