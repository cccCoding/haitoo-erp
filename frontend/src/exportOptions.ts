import type { AxiosInstance } from 'axios'

export async function loadExportOptions(api: AxiosInstance, headers: { Authorization: string }, catalogId: number) {
  return (await api.get('/category-export/options', { headers, params: { category_catalog_id: catalogId } })).data
}

export function tiktokAttributeMode(field:any) {
  const mode = ['single', 'multiple'].includes(field.input_mode) ? 'select' : field.input_mode || (!field.options?.length ? 'text' : field.allow_custom ? 'select_or_text' : 'select')
  return ({ text: '手动填写', select: '选择', select_or_text: '选择或手动填写' } as Record<string,string>)[mode] || '手动填写'
}
export function tiktokAttributePlaceholder(field:any) {
  if (field.input_type === 'url') return '请输入 http:// 或 https:// 开头的 URL'
  const mode = ['single', 'multiple'].includes(field.input_mode) ? 'select' : field.input_mode || (!field.options?.length ? 'text' : field.allow_custom ? 'select_or_text' : 'select')
  if (mode === 'select') return '输入模板支持的属性值；'
  if (mode === 'select_or_text') return '输入支持的属性值，或手动填写其他值'
  return '请输入属性值'
}
export function tiktokCatalogTypeLabel(type: string) { return type === 'shopee_basic' ? 'Shopee' : type === 'tiktok_cross_border' ? 'tk跨境店' : 'tk本土店' }
