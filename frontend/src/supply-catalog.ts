import type { ShippingInsurance } from './tiktok-export'
import type { TitleSite } from './title-markets'

export type PersonalTitleDialogMode = 'list' | 'manual' | 'import'

export interface SupplyUsageTask {
  job_id: number; user_id: number; user_name: string | null; agent_name: string | null;
  link_count: number; completed_at: number | null;
}
// 请求取消与序号校验同时使用，已完成但尚未处理的旧响应也不能回写。
export function createSupplyRequestScope() {
  let version = 0
  let controller: AbortController | undefined
  function invalidate() { version++; controller?.abort(); controller = undefined }
  return {
    invalidate,
    start() {
      invalidate()
      const current = version
      controller = new AbortController()
      return { signal: controller.signal, isCurrent: () => current === version }
    },
  }
}
export const supplyJobLabels: Record<string, string> = {
  queued: '排队中', running: '运行中', retry_wait: '等待重试', completed: '已完成', failed: '失败', cancelled: '已取消',
}
export const supplyJobSourceLabels: Record<string, string> = {
  manual: '手动生成', tk_matrix: 'TK 矩阵', unknown: '来源未记录',
}
export const supplyStageLabels: Record<string, string> = {
  queued: '等待处理', allocating: '组织商品草稿', drafts: '组织商品草稿', titles: '生成标题',
  excel: '生成 Excel', exporting: '生成 Excel',
  upload: '上传 Excel', uploading: '上传 Excel', completed: '已完成', cancelled: '已取消', failed: '失败',
}
export function unfinishedSupplyJob(job: { state: string }): boolean {
  return ['queued', 'running', 'retry_wait'].includes(job.state)
}
export function supplyTitleDiagnostics(link: { title?: string; title_source?: string; title_origin?: string; title_warnings?: unknown }) {
  const warnings = [...new Set(Array.isArray(link.title_warnings)
    ? link.title_warnings.filter((value): value is string => typeof value === 'string' && !!value.trim()) : [])]
  const failurePrefix = 'AI 标题生成失败：'
  const reasons = warnings.filter(value => value.startsWith(failurePrefix))
    .map(value => value.slice(failurePrefix.length).trim()).filter(Boolean)
  const isFallback = link.title_source === 'fallback' || warnings.some(value => value.startsWith('已使用') && value.includes('兜底标题'))
  return {
    isFallback,
    sourceLabel: isFallback ? '兜底标题' : link.title_source === 'ai' ? 'AI 生成' :
      link.title_source === 'my_titles' ? (link.title_origin === 'template' ? '模板标题' : '个人标题') : link.title ? '标题来源未记录' : '等待生成',
    error: reasons.join('；') || (isFallback ? '历史记录未保存具体失败原因' : ''),
    warnings: warnings.filter(value => !value.startsWith(failurePrefix)),
  }
}
export function supplyTime(value: string | number | null | undefined): string {
  if (value === null || value === undefined || value === '') return '—'
  const date = new Date(typeof value === 'string' && !/[zZ]|[+-]\d\d:\d\d$/.test(value) && value.includes('T') ? `${value}Z` : value)
  return Number.isNaN(date.getTime()) ? '—' : date.toLocaleString('zh-CN', { timeZone: 'Asia/Hong_Kong' })
}
export function supplyExpiryInput(value: string | number | null | undefined): string {
  if (value === null || value === undefined || value === '') return ''
  const date = new Date(value)
  if (!Number.isFinite(date.getTime())) return ''
  const parts = Object.fromEntries(new Intl.DateTimeFormat('en-CA', {
    timeZone: 'Asia/Hong_Kong', year: 'numeric', month: '2-digit', day: '2-digit',
    hour: '2-digit', minute: '2-digit', second: '2-digit', hourCycle: 'h23',
  }).formatToParts(date).map(part => [part.type, part.value]))
  return `${parts.year.padStart(4, '0')}-${parts.month}-${parts.day}T${parts.hour}:${parts.minute}:${parts.second}`
}
export function supplyExpiryPayload(value: string): string | null {
  if (!/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(:\d{2})?$/.test(value) || value.startsWith('0000')) return null
  const normalized = value.length === 16 ? `${value}:00` : value
  const date = new Date(`${normalized}+08:00`)
  if (!Number.isFinite(date.getTime()) || supplyExpiryInput(date.getTime()) !== normalized) return null
  return date.toISOString()
}
export function supplyFileStatus(job: { state: string; file_expired?: boolean; output_expires_at?: string | number | null }, now = Date.now()): string {
  if (job.file_expired) return '文件已过期'
  if (job.output_expires_at) {
    const parsed = new Date(job.output_expires_at).getTime()
    if (Number.isFinite(parsed) && parsed <= now) return '文件已过期'
  }
  return job.state === 'completed' ? '可下载' : ''
}
export interface SupplyStrategyForm {
  title_site: TitleSite;
  title_mode: 'word_library' | 'my_titles';
  infringement_filter: 'exclude' | 'include' | 'only';
  name: string; category_catalog_id: number | null; category_name: string; template_id: number | null;
  price: string | number; stock: number; cod: string; shipping_insurance: ShippingInsurance | null; attributes: Record<string, string>; sku_count: number;
  link_count: number;
}
export function emptySupplyStrategy(): SupplyStrategyForm {
  return { title_site: 'MY', title_mode: 'word_library', infringement_filter: 'exclude', name: '', category_catalog_id: null, category_name: '', template_id: null, price: '', stock: 999,
    cod: 'Y', shipping_insurance: null, attributes: {}, sku_count: 5, link_count: 10 }
}
export function supplyStrategyPayload(form: SupplyStrategyForm): SupplyStrategyForm {
  return {
    title_site: form.title_site ?? 'MY',
    title_mode: form.title_mode ?? 'word_library',
    infringement_filter: form.infringement_filter ?? 'include',
    name: form.name.trim(), category_catalog_id: form.category_catalog_id, category_name: form.category_name,
    template_id: form.template_id, price: String(form.price), stock: form.stock, cod: form.cod, shipping_insurance: form.shipping_insurance ?? null,
    attributes: { ...form.attributes }, sku_count: form.sku_count, link_count: form.link_count,
  }
}
export function validateSupplyStrategy(form: SupplyStrategyForm, sizeCount: number, attributes: { field: string; label?: string; required?: boolean }[] = []): string {
  if (!['MY', 'ID'].includes(form.title_site ?? 'MY')) return '请选择有效的标题词库站点'
  if (!['exclude', 'include', 'only'].includes(form.infringement_filter)) return '请选择有效的侵权筛选条件'
  if (!form.name.trim()) return '请填写策略名称'
  if (!form.category_catalog_id || !form.category_name) return '请选择类目库和商品类目'
  if (!form.template_id) return '请选择公开产品模板'
  if (!Number.isFinite(Number(form.price)) || Number(form.price) <= 0) return '售价必须大于零'
  if (!Number.isInteger(form.stock) || form.stock < 0) return '库存必须为非负整数'
  if (!Number.isInteger(form.sku_count) || form.sku_count < 5 || form.sku_count > 9) return '每个链接须使用 5–9 个素材 SKU'
  if (!Number.isInteger(form.link_count) || form.link_count < 10 || form.link_count > 50) return '链接数量须为 10–50 个'
  if (Math.max(1, sizeCount) * form.sku_count * form.link_count > 4994) return '预计数据行数超过 4,994 行，请减少链接数量或每个链接的 SKU 数量'
  const missing = attributes.find(field => field.required && !form.attributes[field.field]?.trim())
  return missing ? `请填写必填属性：${missing.label || missing.field}` : ''
}
// A retry of an uncertain submission must reuse the same key; changing strategy means a new intent.
export function createSupplySubmissionKeys(createKey: () => string) {
  let pending: { strategyId: number; key: string } | null = null
  return {
    forStrategy(strategyId: number): string {
      if (!pending || pending.strategyId !== strategyId) pending = { strategyId, key: createKey() }
      return pending.key
    },
    complete() { pending = null },
  }
}
