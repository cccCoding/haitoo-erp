<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, ref, watch } from 'vue'
import type { AxiosInstance } from 'axios'
import { dialogFocus as vDialogFocus } from './dialog-focus'
import ExportFields from './ExportFields.vue'
import { categorySiteLabel } from './category-sites'
import TemplateSelect from './TemplateSelect.vue'
import { loadExportOptions } from './exportOptions'
import { shippingInsuranceError } from './tiktok-export'
import { defaults, exportName, reconcile, strategyForm, type Strategy, type Platform } from './randomExport'

const props=defineProps<{
  api:AxiosInstance, headers:{Authorization:string},
  templates:{id:number,name:string}[], initialTemplate:number|null, tiktokCatalogs:any[], shopeeCatalogs:any[]
}>()
const emit=defineEmits<{close:[],unauthorized:[],revoked:[]}>()
const reasons:Record<string,string>={
  template_mismatch:'模板规格或物流配置已变更',unprepared:'图片或 SKU 尚未准备完整',
  invalid_title:'商品标题不符合平台要求',invalid_product:'商品描述、图片或变体不符合平台要求',
  missing_chart:'所选类目要求提供尺码图',invalid_logistics:'模板物流信息不完整'
}
type Summary={total:number,available:number,excluded:Record<string,number>}
const base='/tk-collection/random-export/'
const platform=ref<Platform>('tiktok'), templateId=ref(props.initialTemplate)
const tk=computed(()=>platform.value==='tiktok')
const catalogs=computed(()=>tk.value?props.tiktokCatalogs:props.shopeeCatalogs)
const form=ref(defaults(null)), options=ref<any>(null), summary=ref<Summary>()
const restoring=ref(false), counting=ref(false), busy=ref(false)
const notice=ref(''), error=ref(''), warning=ref('')
const loadError=ref(''), countError=ref('')
const path=base+'strategies'
const rows=ref<Strategy[]>([]), editing=ref(false), editId=ref<number|null>(null), name=ref('')
const generating=ref<number|null>(null), filter=ref<Platform>('tiktok'), templateFilter=ref<number|null>(null)
const platformOf=(row:Strategy)=>row.settings.category!==undefined?'tiktok':'shopee'
const templateOf=(row:Strategy)=>props.templates.find(t=>t.id===row.settings.template_id)
const catalogOf=(row:Strategy)=>(platformOf(row)==='tiktok'?props.tiktokCatalogs:props.shopeeCatalogs)
  .find(c=>c.id===row.settings.category_catalog_id)
const visible=computed(()=>rows.value.filter(row=>platformOf(row)===filter.value
  && (!templateFilter.value||templateFilter.value===row.settings.template_id)))
const nameInput=ref<HTMLInputElement>()
const canGenerate=computed(()=>!!summary.value && form.value.count<=summary.value.available)
watch([filter,templateFilter],()=>{notice.value=''}, {flush:'sync'})
function resetFilters(){
  filter.value='tiktok'
  templateFilter.value=null
}
let revision=0, countRevision=0
let retryOptions=()=>loadOptions(false)
onBeforeUnmount(()=>{revision++;countRevision++})

async function load(){
  busy.value=true
  error.value=''
  try{
    rows.value=(await props.api.get<Strategy[]>(path,{headers:props.headers})).data
    if(!rows.value.length)edit()
  }
  catch(e){error.value=message(e)}
  finally{busy.value=false}
}
void load()

async function remove(row:Strategy){
  if(!confirm('删除随机导出策略“'+row.name+'”？'))return
  busy.value=true
  error.value=notice.value=''
  try{
    await props.api.delete(path+'/'+row.id,{headers:props.headers})
    rows.value=rows.value.filter(r=>r.id!==row.id)
  }catch(e){error.value=message(e)}
  finally{busy.value=false}
}

function message(e:any){
  if(e.response?.status===401)emit('unauthorized')
  if(e.response?.status===403)emit('revoked')
  const detail=e.response?.data?.detail
  return typeof detail==='string'?detail:'请求失败，请重试'
}
function selection(){
  const f=form.value
  return {template_id:templateId.value,category_catalog_id:f.categoryCatalogId,
    ...(tk.value?{category:f.category||undefined}:{category_id:f.category||undefined})}
}
async function refreshCount(){
  const current=++countRevision
  counting.value=true
  countError.value=''
  summary.value=undefined
  try{
    const {data}=await props.api.post<Summary>(base+'summary',{...selection(),platform:platform.value},{headers:props.headers})
    if(current!==countRevision)return
    summary.value=data
  }catch(e){if(current===countRevision)countError.value=message(e)}
  finally{if(current===countRevision)counting.value=false}
}

async function loadOptions(saved:boolean){
  retryOptions=()=>loadOptions(saved)
  const current=++revision
  countRevision++
  counting.value=false
  countError.value=loadError.value=notice.value=error.value=''
  restoring.value=true
  summary.value=undefined
  options.value=null
  const f=form.value
  try{
    if(f.categoryCatalogId){
      const data=await loadExportOptions(props.api,props.headers,f.categoryCatalogId)
      if(current!==revision)return
      options.value=data
      if(reconcile(f,platform.value,data,saved)){
        warning.value='部分已保存的选项已失效，请重新确认导出参数。'
      }
    }
  }catch(e:any){
    if(current!==revision)return
    if(e.response?.status===404){
      Object.assign(f,defaults(null),{count:f.count,defaultPrice:f.defaultPrice,defaultQuantity:f.defaultQuantity})
      warning.value='已保存的类目库已失效，请重新选择。'
    }else{
      loadError.value=message(e)
      return
    }
  }finally{if(current===revision)restoring.value=false}
  await refreshCount()
}

function changePlatform(next:Platform){
  if(next===platform.value)return
  const {count,defaultPrice,defaultQuantity}=form.value
  select(templateId.value,next)
  Object.assign(form.value,{count,defaultPrice,defaultQuantity})
}
function select(id:number|null, next:Platform, row?:Strategy){
  revision++
  countRevision++
  templateId.value=id
  platform.value=next
  warning.value=notice.value=error.value=countError.value=loadError.value=''
  summary.value=options.value=undefined
  restoring.value=counting.value=false
  form.value=row?strategyForm(row.settings):defaults(catalogs.value[0]?.id??null)
  if(row && !catalogOf(row)){
    form.value.categoryCatalogId=null
    warning.value='类目库已失效，请重新选择。'
  }
  if(id)void loadOptions(!!row)
}
function changeTemplate(id:number|null){
  templateId.value=id
  error.value=''
  if(id)void loadOptions(true)
}
function edit(row?:Strategy, copy=false){
  editing.value=true
  name.value=row?(copy?row.name.slice(0,97)+' 副本':row.name):''
  editId.value=copy?null:row?.id??null
  select(row?templateOf(row)?.id??null:templateFilter.value??props.initialTemplate,
    row?platformOf(row):filter.value,row)
  void nextTick(()=>nameInput.value?.focus())
  if(row&&!templateId.value)error.value='产品模板已失效，请重新选择。'
}
function back(){
  revision++
  countRevision++
  editing.value=false
  error.value=notice.value=''
}
function changeCatalog(){
  const f=form.value
  f.category=''
  f.attributes={}
  f.shippingChannels=[]
  f.shippingInsurance=null
  warning.value=''
  void loadOptions(false)
}
function changeCategory(){
  form.value.attributes={}
  error.value=notice.value=''
  void refreshCount()
}
const disabled=computed(()=>!name.value.trim() || !templateId.value || restoring.value || busy.value ||
  !options.value || !Number.isInteger(form.value.count) || form.value.count<1 || form.value.count>100)
function validate(){
  const f=form.value
  if(!f.category)return '请选择商品类目'
  if(f.defaultPrice===null || !Number.isFinite(f.defaultPrice) || f.defaultPrice<(tk.value?0.01:0.1) || f.defaultPrice>(tk.value?999999:1000000000))
    return tk.value?'默认售价须为 0.01–999999':'默认售价须为 0.10–1000000000'
  if(!Number.isInteger(f.defaultQuantity)||f.defaultQuantity<0||f.defaultQuantity>(tk.value?999999:10000000))
    return tk.value?'默认库存须为 0–999999 的整数':'默认库存须为 0–10000000 的整数'
  if(!tk.value)return f.shippingChannels.length?'':'请至少选择一个物流渠道'
  return shippingInsuranceError(f.shippingInsurance,options.value)
}
async function save(download=false){
  if(disabled.value)return
  notice.value=''
  error.value=validate()
  if(error.value)return
  const f=form.value
  const params={...selection(),count:f.count,default_price:f.defaultPrice,default_quantity:f.defaultQuantity,
    ...(tk.value?{
      cod:options.value.capabilities?.supports_cod===false?undefined:f.cod,
      shipping_insurance:f.shippingInsurance??undefined,
      attributes:Object.fromEntries(Object.entries(f.attributes).filter(([,v])=>v.trim()))
    }:{shipping_channels:f.shippingChannels})}
  busy.value=true
  try{
    const body={name:name.value.trim(),settings:params}
    const config={headers:props.headers}
    const {data}=editId.value?await props.api.put<Strategy>(path+'/'+editId.value,body,config)
      :await props.api.post<Strategy>(path,body,config)
    rows.value=[data,...rows.value.filter(r=>r.id!==data.id)]
    filter.value=platformOf(data)
    if(!visible.value.some(row=>row.id===data.id))templateFilter.value=null
    back()
    notice.value='策略已保存。'
    if(download){
      busy.value=false
      await generate(data,true)
    }
  }catch(e){error.value=message(e)}
  finally{busy.value=false}
}

async function generate(row:Strategy, saved=false){
  if(busy.value)return
  busy.value=true
  generating.value=row.id
  notice.value=error.value=''
  const current=revision
  try{
    const {data}=await props.api.post(path+'/'+row.id+'/generate',null,{headers:props.headers,responseType:'blob'})
    if(current!==revision)return
    const link=document.createElement('a')
    const url=URL.createObjectURL(data)
    link.href=url
    link.download=exportName(platformOf(row),row.name,row.settings.count)
    document.body.appendChild(link)
    link.click()
    link.remove()
    setTimeout(()=>URL.revokeObjectURL(url),1000)
    notice.value=row.name+' 已导出 '+row.settings.count+' 条商品。'
  }catch(e:any){
    if(e.response?.data instanceof Blob){
      try{e.response.data=JSON.parse(await e.response.data.text())}catch{/* 保留通用错误 */}
    }
    if(current!==revision)return
    error.value=(saved?'策略已保存，导出失败。':'')+message(e)
  }finally{busy.value=false;generating.value=null}
}
</script>

<template>
  <div class="modal-backdrop" @click.self="!busy && emit('close')">
    <section class="modal-card tiktok-export-dialog random" v-dialog-focus="{close:()=>emit('close'),busy:busy}" role="dialog" aria-modal="true" aria-label="随机导出商品">
      <button class="modal-close" aria-label="关闭" :disabled="busy" @click="emit('close')">×</button>
      <h2>{{editing?(editId?'编辑策略':'新建随机导出策略'):'随机导出策略'}}</h2>
      <p class="intro">从模板下全部可用商品中随机抽取，不受商品列表筛选影响。同批不重复，跨批可重复。</p>
      <div v-if="!editing" class="body">
        <div v-if="rows.length" class="filters">
          <div class="switch" role="group" aria-label="筛选平台">
            <button v-for="p in (['tiktok','shopee'] as const)" :key="p" :aria-pressed="filter===p"
              @click="filter=p">{{p==='tiktok'?'TikTok':'Shopee'}}</button>
          </div>
          <TemplateSelect v-model="templateFilter" :templates="templates" all-label="全部模板" aria-label="筛选产品模板"/>
          <button class="secondary" :disabled="busy" @click="edit()">＋ 新增策略</button>
        </div>
        <div v-if="!rows.length && !error" class="empty">
          <span v-if="busy" role="status">正在加载策略…</span>
          <button v-else class="primary" @click="edit()">新建策略</button>
        </div>
        <div v-else-if="rows.length && !visible.length" class="empty">
          没有符合条件的策略
          <button class="ghost" @click="resetFilters">清除筛选</button>
        </div>
        <article v-for="row in visible" :key="row.id">
          <div class="info">
            <strong>{{row.name}}</strong>
            <p>{{platformOf(row)==='tiktok'?'TikTok':'Shopee'}} · {{templateOf(row)?.name || '模板已失效'}} · {{catalogOf(row)?.name || '类目库已失效'}}<template v-if="catalogOf(row)?.site"> · {{categorySiteLabel(catalogOf(row).site)}}</template></p>
            <small>{{row.settings.category ?? row.settings.category_id}} · 售价 {{row.settings.default_price}} · 库存 {{row.settings.default_quantity}}</small>
          </div>
          <div class="buttons">
            <button class="primary" :disabled="busy || !templateOf(row) || !catalogOf(row)" @click="generate(row)">{{generating===row.id?'生成中…':'导出 '+row.settings.count+' 条'}}</button>
            <button class="secondary" :disabled="busy" @click="edit(row)">编辑</button>
            <button class="secondary" :disabled="busy" @click="edit(row,true)">复制</button>
            <button class="ghost error" :disabled="busy" @click="remove(row)">删除</button>
          </div>
        </article>
      </div>
      <div v-else class="body">
        <div class="fields">
          <label>策略名称 <b class="required">*</b>
            <input ref="nameInput" v-model="name" :disabled="busy" required maxlength="100" placeholder="例如 马来女装日常铺货"/>
          </label>
          <div>导出平台
            <div class="switch" role="group" aria-label="导出平台">
              <button v-for="p in (['tiktok','shopee'] as const)" :key="p"
                :aria-pressed="platform===p" :disabled="busy" @click="changePlatform(p)">{{p==='tiktok'?'TikTok':'Shopee'}}</button>
            </div>
          </div>
        </div>
        <div class="fields">
          <div>产品模板 <b class="required">*</b>
            <TemplateSelect :model-value="templateId" :templates="templates" :disabled="busy" @change="changeTemplate"/>
          </div>
          <div>每批抽取数量
            <div class="counts">
              <input v-model.number="form.count" :disabled="busy" aria-label="每批抽取数量" type="number" min="1" max="100"/>
              <button v-for="n in [20,50,100]" :key="n" :disabled="busy" :aria-pressed="form.count===n"
                @click="form.count=n">{{n}}</button>
            </div>
          </div>
        </div>
        <p v-if="!Number.isInteger(form.count) || form.count<1 || form.count>100" class="error">抽取数量须为 1–100 的整数。</p>
        <p v-if="!templateId" class="hint">{{templates.length?'选择产品模板后，可查看可用商品数量并设置导出参数。':'暂无可用的产品模板，请先创建模板。'}}</p>
        <template v-if="templateId">
          <div v-if="summary" class="stats">
            <span>可抽取 <strong>{{summary.available}}</strong> / {{summary.total}} 条</span>
            <details v-if="summary.total>summary.available">
              <summary>{{summary.total-summary.available}} 条不可用</summary>
              <template v-for="(n,key) in summary.excluded" :key="key">
                <p v-if="n">{{reasons[key]}} · {{n}} 条</p>
              </template>
            </details>
          </div>
          <p v-if="summary && form.count>summary.available" class="hint">可用商品不足，可减少抽取数量或先保存策略。</p>
          <p v-if="restoring || counting" role="status">{{restoring?'正在读取导出参数…':'正在统计可用商品…'}}</p>
          <p v-if="countError || loadError" class="error">{{countError||loadError}}
            <button class="ghost" @click="loadError?retryOptions():refreshCount()">重试</button>
          </p>
          <fieldset :disabled="busy || restoring || !!loadError">
            <div class="heading"><strong>导出参数</strong></div>
            <p v-if="warning" role="status">{{warning}}</p>
            <p v-if="catalogs.length && !form.categoryCatalogId">请选择类目库。</p>
            <p v-if="!catalogs.length">请先由管理员新增对应平台的类目库。</p>
            <ExportFields v-if="!restoring" :key="platform" :platform="platform" :catalogs="catalogs" :options="options"
              v-model:catalog-id="form.categoryCatalogId" v-model:category="form.category"
              v-model:price="form.defaultPrice" v-model:quantity="form.defaultQuantity"
              v-model:cod="form.cod" v-model:insurance="form.shippingInsurance"
              v-model:attributes="form.attributes" v-model:channels="form.shippingChannels"
              @catalog="changeCatalog" @category="changeCategory"/>
          </fieldset>
        </template>
      </div>
      <p v-if="error" role="alert" class="error">{{error}}</p>
      <p v-if="notice" role="status" class="success">{{notice}}</p>
      <div v-if="editing || error" class="modal-actions">
        <template v-if="editing">
          <button class="ghost" :disabled="busy" @click="rows.length?back():emit('close')">取消</button>
          <button class="secondary" :disabled="disabled" @click="save()">{{busy?'保存中…':'保存策略'}}</button>
          <button class="primary" :disabled="disabled || !canGenerate" @click="save(true)">保存并导出</button>
        </template>
        <template v-else>
          <button v-if="error" class="secondary" :disabled="busy" @click="load">刷新列表</button>
          <button class="ghost" :disabled="busy" @click="emit('close')">关闭</button>
        </template>
      </div>
    </section>
  </div>
</template>

<style scoped>
.random{position:relative;display:flex;flex-direction:column;overflow:hidden;width:min(780px,calc(100vw - 24px))}
.random h2{font-size:20px;margin:0 36px 6px 0}
.random p{margin:0;line-height:1.6}
.random .intro{margin-bottom:16px}
.body{overflow:auto;padding:4px;min-height:0;font-size:13px}
.body:has(.template-select.is-open){min-height:min(420px,45vh)}
.fields{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:14px;margin-bottom:14px;font-weight:700;color:var(--erp-text-secondary)}
.fields label{margin:0;font-weight:inherit}
.fields input{display:block;width:100%;height:38px;border:1px solid var(--erp-control-border);border-radius:8px;padding:0 11px;background:white;font:inherit;font-weight:400}
.switch,.counts{display:flex;align-items:center;gap:4px}
.fields .switch,.counts{margin-top:7px}
.switch{background:var(--erp-surface-subtle);border:1px solid var(--erp-border);padding:3px;border-radius:9px}
.switch button,.counts button{flex:1;padding:0 12px;height:30px;border-radius:6px;color:var(--erp-text-secondary);white-space:nowrap;font-weight:600;font-size:13px}
.switch button[aria-pressed=true]{color:var(--erp-primary);background:white;box-shadow:0 1px 4px #15275426}
.counts input{width:25%;min-width:66px;margin-right:4px}
.counts button{height:38px;padding:0 6px;border:1px solid var(--erp-border)}
.counts button[aria-pressed=true],.counts button:hover{background:var(--erp-primary-soft);border-color:var(--erp-primary-border);color:var(--erp-primary)}
.stats,.hint{display:flex;align-items:baseline;justify-content:space-between;flex-wrap:wrap;background:var(--erp-primary-soft);padding:10px 14px;border-radius:9px;color:var(--erp-text-secondary)}
.stats strong{font-size:16px;color:var(--erp-primary)}
.stats summary{color:var(--erp-primary)}
summary{cursor:pointer}
fieldset{border:0;padding:0;margin:0;min-width:0}
.heading{margin-top:18px;font-size:16px}
p,small{color:var(--erp-muted);font-size:13px}
.random .error,.required{color:#b42318}
.random .success{color:#067647}
.modal-actions{flex-shrink:0;border-top:1px solid var(--erp-control-border);padding-top:14px;margin-top:14px}
.filters,article,.buttons{display:flex;align-items:center;gap:8px;flex-wrap:wrap}
.filters{margin-bottom:14px}
.filters .template-select{margin:0;flex:1;min-width:150px}
.filters .secondary{height:38px;padding:0 14px;font-size:13px}
.info{flex:1;min-width:200px}
.random .modal-actions button{padding:9px 14px;font-size:13px}
article{padding:16px 0;border-top:1px solid var(--erp-control-border)}
.info{overflow-wrap:anywhere}
.random .info p{margin:6px 0}
.buttons button{padding:8px 10px;font-size:13px}
.empty{text-align:center;padding:28px 0;color:var(--erp-muted)}
@media(min-width:701px) and (max-height:820px){
  .random{padding:18px 24px;max-height:95vh}
  .random .intro,.fields{margin-bottom:10px}
  .heading{margin-top:12px}
  .random :deep(.tiktok-export-grid){margin:10px 0 0;gap:10px 14px}
  .random :deep(.tiktok-export-grid input),.random :deep(.tiktok-export-grid select){height:38px;padding:6px 10px}
}
@media(max-width:700px){
  .random{padding:18px 14px}
  .fields{grid-template-columns:1fr}
  .filters .switch{width:100%}
  .random .modal-actions button{padding:9px}
  .buttons{gap:4px}
  .buttons button{padding:8px}
}
</style>
