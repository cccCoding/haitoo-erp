export type OpportunitySku = {shop:number; code:string|null; id:string|null; sales:number}

// 只去掉末尾的尺码，保留款号内部的连字符和颜色编码。
export function styleCode(code:string) {
  const value = code.trim()
  return value.replace(/\s*-\s*(?:satu\s*saiz|one[ -]*size|free[ -]*size|均码|x*[sl]|m|\d+xs|\d+xl)$/i,'') || value
}

export function skuSalesByStyle(skus:OpportunitySku[]) {
  const groups = new Map<string, {shop:number; code:string; ids:Set<string>; sales:number}>()
  for (const sku of skus) {
    const code = styleCode(sku.code ?? '')
    const key = JSON.stringify([sku.shop,code,code ? null : sku.id])
    let group = groups.get(key)
    if (!group) {
      group = {shop:sku.shop, code, ids:new Set(), sales:0}
      groups.set(key,group)
    }
    group.sales += sku.sales
    if (sku.id) group.ids.add(sku.id)
  }
  return [...groups.values()].sort((a,b)=>b.sales-a.sales)
}
