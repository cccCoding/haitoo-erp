type Picture = {id:number,url:string}
export type Product = {id:number,version:number,product_id:string,title:string,gallery:Picture[],sku:Picture[]}

export const batchLimit=200
export function batchLimitError(count:number){
  return count>batchLimit?'批量修改一次最多 200 件，当前已选 '+count+' 件，请减少选择':''
}

export function createDraft(item:Product){
  return {title:item.title,gallery:item.gallery.slice(),sku:item.sku.slice()}
}

export type EditResult=ReturnType<typeof editResult>
export function editResult(item:Product,{title,gallery,sku}:ReturnType<typeof createDraft>){
  title=title.trim()
  const differs=(a:Picture[],b:Picture[])=>a.length!==b.length||a.some((p,i)=>p.id!==b[i].id)
  const changed=title!==item.title||differs(gallery,item.gallery)||differs(sku,item.sku)
  const error=!title||Array.from(title).length>5000?'标题须为 1–5000 个字符':
    !gallery.length?'请至少保留一张轮播图':!sku.length?'请至少保留一张 SKU 图':''
  const body={version:item.version,title,gallery:gallery.map(p=>p.id),sku:sku.map(p=>p.id)}
  return {item,title,gallery,sku,changed,error,body}
}

export type Field='title'|'gallery'|'sku'
export function selectedEdit(item:Product,draft:ReturnType<typeof createDraft>,field:Field){
  return editResult(item,{
    title:field==='title'?draft.title:item.title,
    gallery:field==='gallery'?draft.gallery:item.gallery,
    sku:field==='sku'?draft.sku:item.sku
  })
}

export type DragSource={id:number,key:'gallery'|'sku',index:number}
export function movePicture(draft:ReturnType<typeof createDraft>,source:DragSource,target:DragSource){
  if(source.id!==target.id||source.key!==target.key)return
  const pics=draft[source.key]
  if(!pics[source.index]||!pics[target.index])return
  const [pic]=pics.splice(source.index,1)
  pics.splice(target.index,0,pic)
}
