export const metrics={cost:'广告费用',revenue:'广告成交金额',orders:'SKU 订单量',cpo:'平均订单成本',roi:'综合 ROI'} as const
export type Metric=keyof typeof metrics
export type Values=Record<Metric,number|null> & {covered:number}
export type AdShop={id:number;name:string;code:string;group:string;shop_type:string|null;currency:string|null}
export type ShopRow=AdShop & Values & {updated_at:string|null;balance:number|null;share:number|null}
export type Point=Values & {start:string;end:string;expected:number;lines:Record<number,Values>}
export type AdReport={
  options:AdShop[];currencies:string[];rows:ShopRow[];points:Point[];days:number
  previous_start:string;previous_end:string
  summary:Values & {active:number|null};previous:Values & {active:number|null}
}
export type Indicator=Metric|'active'
export const unit=(key:Indicator,currency:string)=>key==='orders'?'单':key==='active'?'家':key==='roi'?'':currency
export function formatMetric(key:Indicator,n:number|null,currency:string){
  if(n==null)return '—'
  const digits=key==='orders'||key==='active'?0:2
  return n.toLocaleString('zh-CN',{minimumFractionDigits:digits,maximumFractionDigits:digits})+(unit(key,currency)?' '+unit(key,currency):'')
}
export function change(report:AdReport,key:Indicator){
  const {summary,previous,days,rows}=report
  if(!rows.length||summary.covered!==rows.length*days||previous.covered!==rows.length*days)return '数据不全'
  const now=summary[key],before=previous[key]
  if(now==null||!before)return '—'
  return (now>before?'+':'')+((now-before)/before*100).toFixed(1)+'%'
}
export function sortRows(rows:ShopRow[],key:keyof ShopRow,asc:boolean){
  return [...rows].sort((a,b)=>{
    const x=a[key],y=b[key]
    if(x==null||y==null)return Number(x==null)-Number(y==null)
    return (asc?1:-1)*(typeof x==='number'?x-Number(y):x.localeCompare(String(y),'zh-CN',{numeric:true}))
  })
}
