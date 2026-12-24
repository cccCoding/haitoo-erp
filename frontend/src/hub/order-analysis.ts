type Metrics = {orders:number; effective:number; sales:number|null; valid_sales:number|null; missing_items:number}
export type AnalysisShop = {
  id:number; name:string; environment:string; code:string; covered_through:string|null
  templates:{name:string|null; effective:number; total:number}[]
  daily:Record<string, Metrics>
}
export type AnalysisData = {dates:string[]; shops:AnalysisShop[]}

function totals() {
  return {orders:null as number|null, effective:null as number|null, sales:null as number|null,
    valid_sales:null as number|null, missing_items:0, known:0}
}
function add(target:ReturnType<typeof totals>, value:Metrics) {
  target.known++
  target.missing_items += value.missing_items
  for (const key of ['orders','effective','sales','valid_sales'] as const) {
    if (value[key] !== null) target[key] = (target[key] ?? 0) + value[key]
  }
}

export function analyzeOrders(data:AnalysisData, selected:Set<number>|null) {
  const shops = data.shops.filter(shop => !selected || selected.has(shop.id))
  const summary = totals()
  const daily = data.dates.map(date => ({date, salesKnown:0, ...totals()}))
  const zero = {orders:0, effective:0, sales:0, valid_sales:0, missing_items:0}
  const rows = shops.map(shop => {
    const row = totals()
    const counts:(number|null)[] = []
    for (const day of daily) {
      const value = shop.daily[day.date] ?? (shop.covered_through && day.date <= shop.covered_through ? zero : null)
      counts.push(value?.effective ?? null)
      if (!value) continue
      add(row, value)
      if (value.sales !== null) day.salesKnown++
      add(day, value)
      add(summary, value)
    }
    return {shop, ...row, counts, peak:Math.max(1,...counts.map(n=>n ?? 0))}
  }).sort((a,b) => (b.effective ?? -1) - (a.effective ?? -1))
  // 模板编号仅在本店有意义。跨店按名称合并，保留独立的未归类行。
  const grouped = new Map<string|null, {id:string|null; name:string; effective:number; total:number}>()
  for (const shop of shops) {
    for (const {name, effective, total} of shop.templates ?? []) {
      const row = grouped.get(name) ?? {id:name, name:name ?? '未归类', effective:0, total:0}
      row.effective += effective
      row.total += total
      grouped.set(name, row)
    }
  }
  const templates = [...grouped.values()].sort((a,b) => b.total - a.total || a.name.localeCompare(b.name, 'zh-CN'))
  return {rows, summary, daily, templates}
}

export type ShopSort = 'effective'|'orders'|'valid_sales'|'sales'|'rate'|'share'

export function shopPerformance(report:ReturnType<typeof analyzeOrders>, search:string, sort:ShopSort) {
  const term = search.trim().toLowerCase()
  return report.rows.filter(({shop})=>!term || [shop.name,shop.code,shop.environment]
    .some(value=>value.toLowerCase().includes(term)))
    .map(row=>({
      ...row,
      rate:row.orders && row.effective!==null ? row.effective/row.orders : null,
      share:report.summary.effective && row.effective!==null ? row.effective/report.summary.effective : null,
    }))
    .sort((a,b)=>(b[sort] ?? -1)-(a[sort] ?? -1))
}
