import { shippingInsuranceSelection, type ShippingInsurance } from './tiktok-export.ts'

export type Platform = 'tiktok' | 'shopee'
export type Settings = {
  count:number, categoryCatalogId:number|null, category:string, defaultPrice:number|null, defaultQuantity:number,
  cod:'Y'|'N', shippingInsurance:ShippingInsurance|null, attributes:Record<string,string>, shippingChannels:string[]
}

export type Strategy = {
  id:number, name:string, settings:{
    template_id:number, category_catalog_id:number, count:number, default_price:number, default_quantity:number,
    category?:string, category_id?:string, cod?:'Y'|'N', shipping_insurance?:ShippingInsurance|null,
    attributes?:Record<string,string|string[]>, shipping_channels?:string[]
  }
}

export function strategyForm(data:Strategy['settings']):Settings {
  return {
    count:data.count, categoryCatalogId:data.category_catalog_id, category:data.category ?? data.category_id ?? '',
    defaultPrice:data.default_price, defaultQuantity:data.default_quantity, cod:data.cod ?? 'Y',
    shippingInsurance:data.shipping_insurance ?? null, shippingChannels:[...(data.shipping_channels ?? [])],
    attributes:Object.fromEntries(Object.entries(data.attributes ?? {}).map(([key,value])=>
      [key,Array.isArray(value)?value.join(', '):value]))
  }
}

export function defaults(catalogId:number|null):Settings {
  return {count:50, categoryCatalogId:catalogId, category:'', defaultPrice:null, defaultQuantity:999,
    cod:'Y', shippingInsurance:null, attributes:{}, shippingChannels:[]}
}

export function reconcile(form:Settings, platform:Platform, options:any, saved:boolean) {
  const before=JSON.stringify(form)
  const tk=platform==='tiktok'
  if (!options.categories.some((c:any)=>(tk?c.name:c.id)===form.category)) form.category=''
  if (tk) {
    if (options.capabilities?.supports_cod===false) form.cod='Y'
    form.shippingInsurance=shippingInsuranceSelection(options, form.shippingInsurance)
    const attrs:Record<string,string>={}
    for (const f of options.attributes_by_category?.[form.category] || []) {
      const value=form.attributes[f.field]
      if (typeof value!=='string' || value.length>500) continue
      if (f.input_type==='url' && value && !/^https?:\/\//i.test(value.trim())) continue
      const mode=f.input_mode || (f.allow_custom?'select_or_text':'select')
      if (['single','multiple','select'].includes(mode) && f.options?.length) {
        const parts=value.split(/[,，]/).map(v=>v.trim())
        const valid=parts.filter(v=>f.options.includes(v))
        if (valid.length) attrs[f.field]=valid.length===parts.length?value:valid.join(',')
      } else attrs[f.field]=value
    }
    form.attributes=attrs
  } else {
    const fields=(options.shipping_channels||[]).map((c:any)=>c.field)
    form.shippingChannels=saved?form.shippingChannels.filter(v=>fields.includes(v)):fields.slice(0,1)
  }
  return saved && before!==JSON.stringify(form)
}

// 仅保存当前秒的计数，避免快速连续下载时文件名相同。
let lastSecond = ''
let sequence = 0
export function exportName(platform:Platform, template:string, count:number, now=new Date()) {
  const name=Array.from(template.replace(/[\\/:*?"<>|\x00-\x1f]/g,'_').trim()).slice(0,50).join('') || '商品'
  const pad=(n:number)=>String(n).padStart(2,'0')
  const date=now.getFullYear()+pad(now.getMonth()+1)+pad(now.getDate())
  const time=[now.getHours(),now.getMinutes(),now.getSeconds()].map(pad).join('')
  const second=date+'_'+time
  sequence=lastSecond===second?sequence+1:1
  lastSecond=second
  return `${platform==='tiktok'?'TikTok':'Shopee'}_${name}_${count}条_${second}${sequence>1?"_"+sequence:""}.xlsx`
}
