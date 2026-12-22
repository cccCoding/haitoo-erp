export type FlashRow = {
  id:number
  shop:number
  name:string
  external:string
  status:string
  start:string|null
  end:string
  renewal:string
  eligible:boolean
  stage:string|null
  successor:string|null
  error:string|null
  run_id:number|null
  item_id:number|null
}

export const renewalLabels:Record<string,string> = {
  '':'全部续期状态', eligible:'仅可续期', none:'无续期记录', running:'执行中',
  published:'已续期', attention:'待处理', failed:'失败', skipped:'已跳过', cancelled:'已取消'
}

export function exclusion(row:FlashRow){
  if(row.eligible)return ''
  if(row.status==='unknown')return '状态待核对'
  return row.renewal==='none'?'任务占用或暂不可续期':renewalLabels[row.renewal]||'需人工核对'
}

// 只接受明确选择过且重新查询后仍属于原店铺的记录。
export function reviewSelection(selected:FlashRow[],current:FlashRow[]){
  const fresh=new Map(current.map(a=>[a.id,a]))
  const accepted:FlashRow[]=[]
  const rejected:{row:FlashRow;reason:string}[]=[]
  for(const row of selected){
    const next=fresh.get(row.id)
    if(!next||next.shop!==row.shop||next.external!==row.external){
      rejected.push({row,reason:'已变化、失效或不可访问'})
    }else if(next.eligible){
      accepted.push(next)
    }else{
      rejected.push({row:next,reason:exclusion(next)})
    }
  }
  return {accepted,rejected}
}

export type ShopGroup = {shop:number; ids:number[]; eligible_ids:number[]}

export function selectionState(ids:number[], selected:Set<number>){
  let count=0
  for(const id of ids)if(selected.has(id))count++
  return {count,checked:count>0&&count===ids.length,partial:count>0&&count<ids.length}
}

export function groupActivities(groups:ShopGroup[], rows:FlashRow[], selected:Set<number>, emptyShops=new Set<number>()){
  const index=new Map(rows.map(a=>[a.id,a]))
  return groups.map(group=>({
    ...group,
    rows:group.ids.flatMap(id=>index.get(id)??[]),
    selection:group.ids.length?selectionState(group.ids,selected):{checked:emptyShops.has(group.shop),partial:false,count:0}
  }))
}

export function syncAge(observed:string|null, now:number){
  const elapsed=observed?now-Date.parse(observed):NaN
  if(!Number.isFinite(elapsed))return {text:'—',tone:'muted'}
  const hours=elapsed/3600000
  const text=hours<1?'不到 1 小时前':hours<=48?Math.floor(hours)+' 小时前':Math.floor(hours/24)+' 天前'
  return {text,tone:hours<=48?'ok':'yellow'}
}
