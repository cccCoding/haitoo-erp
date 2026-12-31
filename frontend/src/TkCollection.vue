<script setup lang="ts">
import {inject, computed, onMounted, onUnmounted, reactive, ref} from 'vue'
import {routerKey} from 'vue-router'
import axios from 'axios'
import TkBatchEditor from './TkBatchEditor.vue'
import TkTitleInput from './TkTitleInput.vue'
import {batchLimitError,type EditResult} from './tkBatchEdit'
import {forEachLimit,TK_PRODUCT_CONCURRENCY,transferImages} from './tkTransfer'
import CreativeResourcePagination from './CreativeResourcePagination.vue'
import TkCapture from './TkCapture.vue'
import TemplateSelect from './TemplateSelect.vue'
import DateTimePicker from './DateTimePicker.vue'

type Photo = {stored:boolean,sku?:string,id:number,url:string,label:string}
type Item = {prepared:boolean,temporary_skus:boolean,description?:string,size_chart_url?:string,sku_specifications?:{size?:{options?:string[]}},
  package_weight?:number,package_width?:number,package_height?:number,package_length?:number,
  id:number,version:number,title:string,original_title:string,product_id:string,url:string,
  owner:string,created_at:string,draft_id:number|null,template_id:number|null,gallery:Photo[],sku:Photo[]}
const props=defineProps<{token:string,templates:{id:number,name:string,is_platform?:boolean}[],admin:boolean}>()
const emit=defineEmits<{'random-export':[templateId:number|null],preview:[url:string,label:string],export:[platform:string,rows:Item[]],draft:[id:number],changed:[],revoked:[],unauthorized:[]}>()
const api=new URL(import.meta.env.VITE_API_URL || 'http://localhost:8000', location.origin).href.replace(/\/$/,'')
const client=axios.create({baseURL:api+'/tk-collection',headers:{Authorization:'Bearer '+props.token}})
const filters=reactive({linked:'',q:'',owner_id:null as number|null,start:'',end:''})
const owners=ref<{id:number,name:string}[]>([])
const duplicateNames=computed(()=>{
  const names=new Set<string>(), duplicates=new Set<string>()
  for(const {name} of owners.value) {
    if(names.has(name)) duplicates.add(name)
    names.add(name)
  }
  return duplicates
})
const tabs=[['all','全部'],['pending','待设置模板'],['ready','已设置模板']]
const counts=ref<Record<string,number>>({})
const broken=reactive(new Set<string>())
function statusText(it:Item){
  return it.template_id?'已设置模板':'待设置模板'
}
const pageSize=ref(20)
const pageCount=computed(()=>Math.max(1,Math.ceil(total.value/pageSize.value)))
type Operation='template'|'convert'|'delete'|'tiktok'|'shopee'
const operation=ref<Operation>('template')
const labels={tiktok:'导出 TikTok',shopee:'导出 Shopee',template:'设置产品模板',convert:'移入商品草稿',delete:'删除采集项'}
const groups=['gallery','sku'] as const
function photoTitle(key:typeof groups[number],pic:Photo,index:number){
  return key==='sku' ? pic.sku || 'SKU 图 '+(index+1) : pic.label || '展示图 '+(index+1)
}
const filterTemplateId=ref<number|null>(null)
const status=ref('pending'), page=ref(1), total=ref(0), items=ref<Item[]>([])
const selected=ref<number[]>([]), detail=ref<Item>(), batch=ref<Item[]>([]), templateId=ref<number|null>(null)
const capture=ref<'new'|'history'>()
const busy=ref(false), error=ref(''), notice=ref(''), pairing=ref('')
const checked=computed(()=>items.value.filter(i=>selected.value.includes(i.id)))
const editing=ref(false)
function startEdit(){
  error.value=batchLimitError(checked.value.length)
  if(error.value)return
  notice.value=''
  editing.value=true
}
const hasDraft=computed(()=>checked.value.some(i=>i.draft_id))
const canUse=computed(()=>checked.value.length>0 && checked.value.every(i=>i.template_id))
const sizes=computed(()=>detail.value?.sku_specifications?.size?.options?.map(s=>String(s).trim()).filter(Boolean) || [])
const variations=computed(()=>detail.value?.sku.flatMap((p,i)=>(sizes.value.length?sizes.value:['Default']).map(size=>({
  color:i+1,size,sku:size==='Default'?p.sku:p.sku+'-'+size
}))) || [])
const companyTemplates=computed(()=>props.templates.filter(t=>!t.is_platform))
const templateName=(id:number|null)=>props.templates.find(t=>t.id===id)?.name || '#'+id
async function run(action:()=>Promise<void>){
  if(busy.value)return
  busy.value=true
  error.value=notice.value=''
  try{await action()}catch(e:any){
    if(e.response?.status===403)emit('revoked')
    if(e.response?.status===401)emit('unauthorized')
    const msg=e.response?.data?.detail
    error.value=typeof msg==='string'?msg:'请求失败，请刷新后重试'
  }finally{busy.value=false}
}
let revision=0
async function load(n=1,tab=status.value,size=pageSize.value):Promise<void>{
  const request=++revision
  if(filters.start && filters.end && filters.start>filters.end){
    error.value='采集开始日期不能晚于结束日期'
    return
  }
  const from=filters.start?new Date(filters.start+'T00:00:00+08:00'):null
  const until=filters.end?new Date(filters.end+'T00:00:00+08:00'):null
  if(until)until.setTime(until.getTime()+86400000)
  const template_id=(tab==='ready')?filterTemplateId.value:undefined
  const params={...filters,linked:filters.linked||undefined,template_id,start:from?.getTime(),end:until?.getTime(),page_size:size,status:tab}
  const {data}=await client.get('/items',{params:{...params,page:n}})
  if(request!==revision)return
  counts.value=data.counts
  if(!data.items.length && n>1)return load(Math.max(1,Math.ceil(data.total/size)),tab,size)
  pageSize.value=size
  items.value=data.items
  owners.value=data.owners ?? []
  if(filters.owner_id&&!owners.value.some(o=>o.id===filters.owner_id)){
    filters.owner_id=null
    return load(1,tab,size)
  }
  total.value=data.total
  page.value=n
  if(tab!=='ready')filterTemplateId.value=null
  status.value=tab
  selected.value=[]
}
function search(n=1,tab=status.value){return run(()=>load(n,tab))}
async function open(id:number){detail.value=(await client.get('/items/'+id)).data}
onMounted(()=>search())
onUnmounted(()=>{revision++})
type Group = typeof groups[number]
const drag=ref<{group:Group,id:number,target?:number}>()
function startDrag(event:DragEvent,group:Group,id:number){
  if(busy.value || !event.dataTransfer)return event.preventDefault()
  event.dataTransfer.effectAllowed='move'
  event.dataTransfer.setData('application/x-tk-picture',String(id))
  drag.value={group,id}
}
function dragOver(event:DragEvent,group:Group,id:number){
  if(drag.value?.group!==group || busy.value)return
  event.preventDefault()
  drag.value.target=id
}
function dropPhoto(group:Group,index:number){
  const source=drag.value
  drag.value=undefined
  if(!detail.value || source?.group!==group || busy.value)return
  const pics=detail.value[group]
  const from=pics.findIndex(pic=>pic.id===source.id)
  if(from<0 || from===index)return
  const [pic]=pics.splice(from,1)
  pics.splice(index,0,pic)
}
function save(){
  const it=detail.value!
  run(async()=>{
    await client.patch('/items/'+it.id,{version:it.version,description:it.description,title:it.title,gallery:it.gallery.map(p=>p.id),sku:it.sku.map(p=>p.id)})
    detail.value=undefined
    notice.value='已保存商品信息'
    await load(page.value)
  })
}
const progress=ref<{done:number,total:number,images:number,imageTotal:number,active:Record<number,number>}>()
function saveEdits(rows:EditResult[]){
  if(!rows.length||batchLimitError(checked.value.length))return
  run(async()=>{
    const failures:string[]=[]
    let saved=0
    progress.value={done:0,total:rows.length,images:0,imageTotal:0,active:{}}
    try{
      await forEachLimit(rows,TK_PRODUCT_CONCURRENCY,async ({item,body})=>{
        try{
          await client.patch('/items/'+item.id,body)
          saved++
        }catch(e:any){
          if([401,403].includes(e.response?.status))throw e
          const reason=e.response?.data?.detail
          failures.push(item.product_id+' · '+(typeof reason==='string'?reason:'保存失败，请刷新后核对'))
        }
        progress.value!.done++
      })
    }finally{
      progress.value=undefined
      editing.value=false
      selected.value=[]
      notice.value='已修改 '+saved+' 件商品'
    }
    error.value=failures.join('\n')
    await load(page.value)
  })
}
const progressValue=computed(()=>{
  const p=progress.value
  return p?p.done+Object.values(p.active).reduce((sum,value)=>sum+value,0):0
})
const removeGuard=inject(routerKey,null)?.beforeEach(()=>!progress.value)
onUnmounted(()=>removeGuard?.())
const retrying=ref(false)
const completed=ref<Item[]>([])
let originalOrder=new Map<number,number>()
function guardClose(e:BeforeUnloadEvent){
  if(progress.value){e.preventDefault();e.returnValue=''}
}
onMounted(()=>window.addEventListener('beforeunload',guardClose))
onUnmounted(()=>window.removeEventListener('beforeunload',guardClose))
function choose(rows:Item[],action:Operation='template'){
  error.value=notice.value=''
  retrying.value=false
  completed.value=[]
  operation.value=action
  templateId.value=rows.length===1?rows[0].template_id:null
  batch.value=rows
  originalOrder=new Map(rows.map((row,index)=>[row.id,index]))
}
function exportTable(platform:'tiktok'|'shopee'){
  if(checked.value.length>100){error.value='每次最多导出 100 件商品';return}
  if(new Set(checked.value.map(i=>i.template_id)).size>1){error.value='请选择同一产品模板的商品';return}
  if(checked.value.every(i=>i.prepared))emit('export',platform,checked.value)
  else choose(checked.value,platform)
}
async function transferForDraft(row:Item){
  const body={id:row.id,version:row.version,template_id:row.template_id}
  const {data}=await client.post<Item>('/prepare',body)
  const state=progress.value!
  let previous=0
  await transferImages(client,row,[...data.gallery,...data.sku],(done,total)=>{
    if(!done)state.imageTotal+=total
    state.images+=done-previous
    previous=done
    state.active[row.id]=done/(total+1)
  })
}
function submitBatch(){
  run(async()=>{
    const action=operation.value
    if(action==='delete'){
      await client.post('/delete',{items:batch.value.map(({id,version})=>({id,version}))})
      notice.value='已删除 '+batch.value.length+' 条采集记录'
    }else{
      const failures:string[]=[],failed:Item[]=[]
      progress.value={done:0,total:batch.value.length,images:0,imageTotal:0,active:{}}
      try{
        await forEachLimit(batch.value,TK_PRODUCT_CONCURRENCY,async row=>{
          try{
            if(action==='template'||!row.prepared){
              row=(await client.post<Item>('/template',{
                id:row.id,version:row.version,template_id:action==='template'?templateId.value:row.template_id
              })).data
              const index=items.value.findIndex(i=>i.id===row.id)
              if(index>=0)items.value[index]=row
            }
            if(action==='convert')await transferForDraft(row)
            completed.value.push(row)
          }catch(e:any){
            if([401,403].includes(e.response?.status))throw e
            failed.push(row)
            const reason=e.response?.data?.detail
            failures.push(row.product_id+' · '+(typeof reason==='string'?reason:e.message||'设置失败'))
          }
          delete progress.value!.active[row.id]
          progress.value!.done++
        })
      }finally{progress.value=undefined}
      if(failed.length){
        batch.value=failed
        retrying.value=true
        error.value='准备成功 '+completed.value.length+' 件，失败 '+failed.length+' 件。'+
          (action==='template'?'':'全部准备完成后才会继续。')+'\n'+failures.join('\n')
        return
      }
      const rows=completed.value.sort((a,b)=>originalOrder.get(a.id)!-originalOrder.get(b.id)!)
      completed.value=[]
      if(action==='template')notice.value='已为 '+rows.length+' 件商品设置模板'
      else if(action==='convert'){
        batch.value=rows
        retrying.value=false
        const {data}=await client.post('/convert',{items:rows.map(({id,version})=>({id,version}))})
        const errors=data.items.filter((i:any)=>i.error)
        if(rows.length>errors.length)emit('changed')
        notice.value='已移入 '+(rows.length-errors.length)+' 件商品'
        error.value=errors.map((i:any)=>'#'+i.id+' · '+i.error).join('\n')
      }else emit('export',action,rows)
    }
    batch.value=[]
    await load(page.value)
  })
}
function closeDialog(){
  editing.value=false
  detail.value=undefined
  batch.value=[]
  pairing.value=error.value=''
  if(retrying.value)search(page.value)
  retrying.value=false
}
function authorize(){
  run(async()=>{
    const {data}=await client.post('/authorize')
    pairing.value=JSON.stringify({api,web:location.origin,code:data.code})
  })
}
function revoke(){
  if(confirm('撤销本人所有采集插件授权？'))run(async()=>{
    await client.delete('/authorize')
    pairing.value=''
    notice.value='已撤销本人全部插件授权'
  })
}
async function copy(){
  try{await navigator.clipboard.writeText(pairing.value);notice.value='已复制，请在插件中粘贴';pairing.value=''}
  catch{error.value='请手动选择并复制授权码'}
}
</script>

<template>
<section class="page tk">
  <TkCapture v-if="capture" :initial="capture" :client="client" @close="capture=undefined;search(page)" @revoked="emit('revoked')" @unauthorized="emit('unauthorized')"/>
  <div class="bar"><nav class="draft-tabs"><button v-for="[key,label] in tabs" :key="key" :disabled="busy" :class="{active:key===status}" @click="search(1,key)">{{label}} ({{counts[key]??0}})</button></nav>
    <div class="row"><button class="primary" :disabled="busy" @click="capture='new'">采集</button><button class="secondary" :disabled="busy" @click="capture='history'">采集记录</button><button class="secondary" :disabled="busy" @click="authorize">插件授权</button><button class="link" :disabled="busy" @click="revoke">撤销授权</button></div>
  </div>
  <form class="row filters" @submit.prevent="search()">
    <input v-model.trim="filters.q" placeholder="商品 ID 或标题" aria-label="商品 ID 或标题">
    <label v-if="admin" class="row">采集人
      <select v-model="filters.owner_id">
        <option :value="null">全部采集人</option>
        <option v-for="owner in owners" :key="owner.id" :value="owner.id">{{owner.name}}{{duplicateNames.has(owner.name)?' #'+owner.id:''}}</option>
      </select>
    </label>
    <label class="row">移入草稿<select v-model="filters.linked"><option value="">全部</option><option value="false">未移入</option><option value="true">已移入</option></select></label>
    <div v-if="status==='ready'" class="row template-filter">
      产品模板
      <TemplateSelect v-model="filterTemplateId" :templates="companyTemplates" all-label="全部模板" aria-label="筛选产品模板"/>
    </div>
    <div class="row dates" role="group" aria-label="采集时间">
      采集时间
      <div class="date-field">
        <DateTimePicker v-model="filters.start" label="采集开始日期" date-only hide-shortcuts/>
        <button v-if="filters.start" type="button" class="clear-date" aria-label="清除采集开始日期" @click="filters.start=''">×</button>
      </div>
      至
      <div class="date-field">
        <DateTimePicker v-model="filters.end" label="采集结束日期" date-only hide-shortcuts/>
        <button v-if="filters.end" type="button" class="clear-date" aria-label="清除采集结束日期" @click="filters.end=''">×</button>
      </div>
    </div>
    <button class="secondary" :disabled="busy">查询</button>
  </form>
  <div class="row actions">
    <button type="button" class="primary" :disabled="!checked.length||busy" @click="choose(checked)">批量设置模板{{checked.length?' · '+checked.length:''}}</button>
    <button type="button" class="secondary" :disabled="busy||!checked.length" @click="startEdit">批量修改</button>
    <template v-if="status!=='pending'">
      <button class="secondary" :disabled="busy||!canUse" @click="exportTable('tiktok')">导出 TikTok</button>
      <button class="secondary" :disabled="busy||!canUse" @click="exportTable('shopee')">导出 Shopee</button>
      <button v-if="status==='ready'" type="button" class="random-export" :disabled="busy" @click="emit('random-export',filterTemplateId)">
        <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true" style="vertical-align:middle">
          <path d="M3 6h3c5 0 7 12 12 12h3m-3-3 3 3-3 3M3 18h3q2 0 4-3m4-6q2-3 4-3h3m-3-3 3 3-3 3"/>
        </svg> 随机导出
      </button>
      <button class="secondary" :disabled="busy||!canUse||hasDraft" @click="choose(checked,'convert')">移入商品草稿</button>
    </template>
    <button class="secondary danger" :disabled="busy||!checked.length" @click="choose(checked,'delete')">批量删除</button>
  </div>
  <p role="status" v-if="notice">{{notice}}</p>
  <p v-if="error&&!detail&&!batch.length&&!pairing" class="err" role="alert">{{error}}</p>
  <div class="scroll">
    <table><thead><tr><th><input type="checkbox" aria-label="全选本页商品" :disabled="busy||!items.length" :indeterminate="checked.length>0&&checked.length<items.length" :checked="items.length>0&&checked.length===items.length" @change="selected=checked.length===items.length?[]:items.map(i=>i.id)"></th>
      <th>商品</th><th>展示图 / SKU 图</th><th>采集人</th><th>采集时间</th><th>产品模板</th><th>状态</th><th>移入草稿</th><th>操作</th></tr></thead>
      <tbody><tr v-for="it in items" :key="it.id">
        <td><input type="checkbox" :aria-label="'选择 '+it.product_id" v-model="selected" :value="it.id" :disabled="busy"></td>
        <td><div class="product"><button v-if="it.gallery[0]" class="zoom" type="button" aria-label="查看商品主图" @click="emit('preview',it.gallery[0].url,it.title)"><span v-if="broken.has(it.gallery[0].url)" class="err">图失效</span><img v-else referrerpolicy="no-referrer" @error="broken.add(it.gallery[0].url)" :src="it.gallery[0].url" alt="" loading="lazy"></button><div><button class="link title" :title="it.title" @click="run(()=>open(it.id))">{{it.title}}</button>
          <a :href="it.url" target="_blank" rel="noreferrer">{{it.product_id}} ↗</a></div></div></td>
        <td>{{it.gallery.length}} / {{it.sku.length}}</td>
        <td>{{it.owner}}</td><td>{{new Date(it.created_at).toLocaleString()}}</td>
        <td class="template-name">{{it.template_id?templateName(it.template_id):'—'}}</td>
        <td><span :class="{done:it.template_id}">{{statusText(it)}}</span></td>
        <td><button v-if="it.draft_id" class="link" @click="emit('draft',it.draft_id)">已移入 #{{it.draft_id}}</button><span v-else>未移入</span></td>
        <td><div class="row item-actions">
          <button class="link" :disabled="busy" @click="run(()=>open(it.id))">{{it.template_id?'详情':'编辑'}}</button>
          <button class="link" :disabled="busy" @click="choose([it])">设置模板</button>
          <button v-if="it.template_id&&!it.draft_id" class="link" :disabled="busy" @click="choose([it],'convert')">移入草稿</button>
          <button class="link danger" :disabled="busy" @click="choose([it],'delete')">删除</button>
        </div></td>
      </tr></tbody>
    </table>
    <div class="empty" v-if="!items.length">{{busy?'正在读取商品…':'暂无符合条件的商品。绑定插件后，点击「采集」粘贴商品链接。'}}</div>
    <CreativeResourcePagination v-if="total" :page-sizes="[20,50,100,200,500,1000]" :page-size="pageSize" :total="total" :page="page" :page-count="pageCount"
      :busy="busy" aria-label="商品采集箱分页" @change-page="search" @update:page-size="size=>run(()=>load(1,status,size))"/>
  </div>
  <div class="modal-backdrop" v-if="detail||batch.length||pairing||editing">
    <section class="modal-card" role="dialog" aria-modal="true" :class="{wide:detail||(editing&&!progress)}">
      <template v-if="detail">
        <div class="detail-header row">
          <h2>{{detail.template_id?'商品详情':'编辑商品'}}</h2>
          <button v-if="detail.draft_id" class="link" @click="emit('draft',detail.draft_id)">查看草稿 #{{detail.draft_id}}</button>
        </div>
        <div class="detail-content">
          <div class="row detail-meta">
            <div><strong>商品 ID</strong><a :href="detail.url" target="_blank" rel="noreferrer">{{detail.product_id}} ↗</a></div>
            <div><strong>产品模板</strong>{{detail.template_id?templateName(detail.template_id):'待设置模板'}}</div>
          </div>
          <div class="row title-label">
            <strong>商品标题</strong>
            <span>TikTok 和草稿需 25–255 个字符，Shopee 需 20–120 个字符</span>
          </div>
          <TkTitleInput v-model="detail.title" :disabled="busy" label="商品标题"/>
          <details v-if="detail.title!==detail.original_title">
            <summary>查看原标题</summary>{{detail.original_title}}
          </details>
          <p v-if="detail.temporary_skus">当前为临时 SKU，直接导出和随机导出会使用这些编码。移入草稿时将匹配或生成正式 SKU。</p>
          <section v-if="detail.prepared" class="image-group">
            <h3>商品描述</h3>
            <textarea v-model="detail.description" rows="4" :disabled="busy" maxlength="50000" aria-label="商品描述"></textarea>
            <div class="size-panel">
              <button v-if="detail.size_chart_url" type="button" class="size-chart" @click="emit('preview',detail.size_chart_url,'尺码图')">
                <img :src="detail.size_chart_url" width="80" height="80" alt="尺码图">
              </button>
              <div class="size-info">
                <h3>尺码</h3>
                <div class="size-options">
                  <span v-for="(size,index) in sizes" :key="index">{{size}}</span>
                  <span v-if="!sizes.length">默认规格</span>
                </div>
              </div>
              <dl class="package-info">
                <div>
                  <dt>包裹重量</dt>
                  <dd>{{detail.package_weight??'—'}} <span>kg</span></dd>
                </div>
                <div>
                  <dt>长 × 宽 × 高</dt>
                  <dd>{{[detail.package_length,detail.package_width,detail.package_height].map(v=>v??'—').join(' × ')}} <span>cm</span></dd>
                </div>
              </dl>
            </div>
          </section>
          <p v-else-if="detail.template_id">历史商品保留原模板，首次导出或移入草稿时将补齐模板信息。<button class="link" @click="choose([detail]);detail=undefined">立即设置</button></p>
          <section v-for="key in groups" :key="key" class="image-group">
            <div class="row">
              <h3>{{key==='gallery'?'展示图':'SKU 图'}} · {{detail[key].length}} 张</h3>
              <span v-if="detail[key].length>1">拖动图片调整顺序</span>
            </div>
            <div class="photos">
              <div v-for="(pic,index) in detail[key]" :key="pic.id">
                <button type="button" class="zoom" title="查看大图"
                  :draggable="!busy && detail[key].length>1"
                  :class="{dragging:drag?.id===pic.id, target:drag?.target===pic.id && drag.id!==pic.id}"
                  @dragstart="startDrag($event,key,pic.id)" @dragend="drag=undefined"
                  @dragover="dragOver($event,key,pic.id)" @dragleave="drag && (drag.target=undefined)"
                  @drop.prevent="dropPhoto(key,index)"
                  @click="emit('preview',pic.url,photoTitle(key,pic,index))">
                  <span v-if="broken.has(pic.url)" class="err">图片无法加载</span>
                  <img v-else draggable="false" referrerpolicy="no-referrer" @error="broken.add(pic.url)" :src="pic.url" :alt="photoTitle(key,pic,index)">
                  <span v-if="key==='gallery'&&!index" class="cover-label">主图</span>
                </button>
                <small v-if="key==='gallery'">{{pic.label||index+1}}</small>
                <small v-else-if="pic.sku">{{pic.sku}}</small>
                <div class="row">
                  <button class="link" :disabled="detail[key].length===1||busy" @click="detail[key].splice(index,1)">移除</button>
                </div>
              </div>
            </div>
          </section>
          <details v-if="detail.prepared" class="image-group"><summary>商品规格 · {{variations.length}} 个 SKU</summary>
            <table><thead><tr><th>颜色</th><th>尺码</th><th>卖家 SKU</th></tr></thead><tbody>
              <tr v-for="v in variations" :key="v.sku"><td>Color {{v.color}}</td><td>{{v.size}}</td><td>{{v.sku}}</td></tr>
            </tbody></table>
          </details>
        </div>
      </template>
      <div v-else-if="progress" class="progress" role="status">
        <div class="progress-heading">
          <h2>{{editing?'正在保存批量修改':operation==='convert'?'正在准备草稿图片':'正在设置产品模板'}}</h2>
          <strong>{{Math.floor(100*progressValue/progress.total)}}%</strong>
        </div>
        <progress aria-label="商品处理进度" :value="progressValue" :max="progress.total"></progress>
        <p>已处理 {{progress.done}} / {{progress.total}} 件</p>
        <p v-if="progress.imageTotal">图片转存 {{progress.images}} / {{progress.imageTotal}} 张（已加载商品）</p>
        <div class="keep-open">
          <svg aria-hidden="true" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
            <path d="M10.3 4a2 2 0 0 1 3.4 0l8 14a2 2 0 0 1-1.7 3H4a2 2 0 0 1-1.7-3zM12 9v5m0 3h.01"/>
          </svg>
          <div><strong>请保持当前页面打开</strong>刷新或关闭页面会中断处理。</div>
        </div>
      </div>
      <TkBatchEditor v-else-if="editing" :items="checked" @close="closeDialog" @save="saveEdits"
        @preview="(url,label)=>emit('preview',url,label)"/>
      <template v-else-if="batch.length">
        <h2>{{labels[operation]}}</h2>
        <p v-if="!retrying&&batch.length===1">商品 ID {{batch[0].product_id}}</p>
        <p v-if="retrying">已完成的商品无需重复处理。</p>
        <template v-else-if="operation==='template'">
          <p>为 {{batch.length}} 件商品设置模板，将生成临时 SKU，覆盖已有描述并更新尺码信息。图片在移入草稿时转存。关联草稿保持不变。</p>
          <TemplateSelect v-model="templateId" :templates="companyTemplates" :disabled="busy" all-label="请选择产品模板"/>
        </template>
        <p v-else-if="operation==='convert'">确认移入 {{batch.length}} 件商品？浏览器将转存展示图和 SKU 图，同模板下相同图片复用已有素材 SKU，其余生成正式 SKU。</p>
        <p v-else-if="operation!=='delete'">确认{{labels[operation]}}（{{batch.length}} 件）？<span v-if="batch.some(i=>!i.prepared)">将先按原模板补齐历史商品的规格及临时 SKU。</span></p>
        <p v-else>确认删除 {{batch.length}} 条采集记录？删除后无法恢复，可重新采集商品。已有商品草稿和素材会保留。</p>
      </template>
      <template v-else>
        <h2>绑定 Chrome 采集插件</h2>
        <p>请在 5 分钟内将一次性授权码粘贴到海拓商品采集助手。请勿分享给其他人。允许访问 ERP 和 TK 图片域名后刷新本页。</p>
        <textarea readonly :value="pairing" rows="4" aria-label="授权码"></textarea>
      </template>
      <p class="err" role="alert" v-if="error">{{error}}</p>
      <footer v-if="!progress&&!editing" class="row"><button class="secondary" :disabled="busy" @click="closeDialog">关闭</button>
        <button v-if="pairing" class="primary" @click="copy">复制授权码</button>
        <button v-else-if="batch.length" class="primary" :class="{destructive:operation==='delete'}" :disabled="busy||(operation==='template'&&!templateId)" @click="submitBatch">{{busy?'处理中…':retrying?'重试失败项':operation==='template'?'保存模板':operation==='convert'?'确认移入':operation==='delete'?'确认删除':'继续导出'}}</button>
        <button v-else-if="detail" class="primary" :disabled="busy||!detail.title.trim()" @click="save">保存修改</button>
      </footer>
    </section>
  </div>
</section>
</template>

<style scoped>
.progress{font-variant-numeric:tabular-nums}
.progress-heading{display:flex;align-items:center;justify-content:space-between;gap:10px}
.progress-heading h2{font-size:18px;margin:0}
.progress-heading strong{font-size:20px;color:var(--erp-primary)}
.progress progress{display:block;width:100%;height:9px;margin:16px 0 12px;appearance:none;border:0;border-radius:9px;overflow:hidden;background:var(--erp-fill)}
.progress progress::-webkit-progress-bar{background:var(--erp-fill)}
.progress progress::-webkit-progress-value{background:var(--erp-primary);border-radius:9px}
.progress progress::-moz-progress-bar{background:var(--erp-primary)}
.progress p{margin:5px 0;line-height:1.5}
.keep-open{display:flex;align-items:flex-start;gap:10px;padding:12px 14px;margin-top:18px;border:1px solid #f4ca78;border-radius:10px;background:#fff7e4;color:#854609;line-height:1.55}
.keep-open svg{flex:none;width:21px;height:21px;margin-top:1px;color:#b45309}
.keep-open strong{display:block;font-size:16px;color:#863504;margin-bottom:2px}
.modal-card>p.err{max-height:35vh;overflow:auto;white-space:pre-line}
.image-group table{min-width:0;width:100%}
.size-panel{display:flex;align-items:center;flex-wrap:wrap;gap:16px;margin-top:14px;padding:14px 0;border-bottom:1px solid #e5eaf1}
.size-info{flex:1 1 360px;min-width:0}
.size-options{display:flex;flex-wrap:wrap;gap:6px;margin-top:9px}
.size-options span{min-width:36px;max-width:100%;text-align:center;padding:5px 9px;background:#f0f4fa;color:#354967;border-radius:6px;font-weight:500}
.tk .size-chart{flex:none;display:block;padding:0;border:0;background:transparent;cursor:zoom-in}
.size-chart img{display:block;object-fit:contain;border-radius:8px}
.package-info{display:flex;flex-wrap:wrap;gap:12px 36px;margin:0;padding:2px 24px 2px 32px;border-left:1px solid #e5eaf1}
.package-info dt,.package-info span{color:#65758c;font-size:12px;font-weight:400}
.package-info dd{margin:9px 0 0;font-size:15px;font-weight:600;line-height:26px;font-variant-numeric:tabular-nums}
@media(max-width:900px){
  .size-info{flex-basis:0}
  .package-info{flex-basis:100%;border:0;padding:0}
}
.image-group h3+textarea{margin-top:9px}
.tk{font-size:13px;color:#26374c;min-width:0}
.bar,.row,.product{display:flex;align-items:center;gap:12px;flex-wrap:wrap}
.bar{justify-content:space-between}.filters,.modal-card footer{margin:18px 0}.filters input:not([type=checkbox]),textarea{border:1px solid #dbe2ed;border-radius:8px;padding:9px;font:inherit;color:inherit;background:white}
.filters input,.filters select{box-sizing:border-box;height:42px}
.filters select{width:164px;padding:0 12px;border:1px solid var(--erp-control-border);border-radius:10px;background:white;color:inherit;font:inherit}
.template-filter :deep(.template-select){width:164px;margin:0;--admin-control-height:42px}
.date-field{position:relative;width:168px}
.date-field :deep(.datetime-trigger.date-only){margin:0}
.date-field:has(.clear-date) :deep(.datetime-trigger>span:last-child){visibility:hidden}
.date-field .clear-date{position:absolute;right:6px;top:50%;transform:translateY(-50%);width:26px;height:26px;min-height:0;min-width:0;padding:0;border:0;border-radius:50%;background:white;color:#64748b;font:18px/1 system-ui;cursor:pointer}
.date-field .clear-date:hover,.date-field .clear-date:focus-visible{background:var(--erp-primary-soft);color:var(--erp-primary)}
.scroll{overflow-x:auto;border:1px solid #e5eaf1;border-radius:12px;background:white}
table{width:100%;border-collapse:collapse;text-align:left;white-space:nowrap}
th,td{padding:14px 12px;border-bottom:1px solid #edf0f5}th{background:#f7f9fc;color:#627288;font-weight:500}
.product{flex-wrap:nowrap;white-space:normal;min-width:260px;max-width:400px}
.product img{width:62px;height:62px;object-fit:cover;border-radius:8px}
.tk .link{padding:0;background:none;border:none;color:#2262be;font:inherit;cursor:pointer;white-space:nowrap}
.tk .title{white-space:normal;text-align:left;display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden;color:#243449;line-height:1.5;overflow-wrap:anywhere}
.tk button:disabled{opacity:.45;cursor:default}.tk .link:hover{text-decoration:underline}
small,a{display:block;color:#65758c;margin-top:5px;font-size:12px;text-decoration:none}
.done{color:#087965}.err{white-space:pre-line;color:#b33434}
.actions{margin-bottom:14px}
.actions .random-export{display:inline-flex;align-items:center;gap:6px;background:#08796d;border:1px solid #08796d;color:white}
.actions .random-export:enabled:hover{background:#066459;border-color:#066459}
.actions .random-export:focus-visible{outline:2px solid #08796d;outline-offset:3px}
.item-actions{min-width:150px;max-width:250px;gap:8px 12px}
.tk .danger{color:#b33434}
.tk .destructive{background:#b33434;color:white}
.modal-card footer{justify-content:flex-end}.modal-card{width:min(92vw,460px);padding:24px;overflow:visible}
.modal-card footer{position:sticky;bottom:0;background:white;padding:12px 0;margin-bottom:0}
textarea{width:100%;box-sizing:border-box;resize:vertical;line-height:1.55}
.template-name{max-width:160px;white-space:normal;overflow-wrap:anywhere}
.modal-card.wide{width:min(94vw,1080px);max-height:90vh;padding:0;display:flex;flex-direction:column;overflow:hidden;overflow-wrap:anywhere}
.detail-header,.wide footer{flex:none;padding:16px 24px;margin:0}
.detail-header{border-bottom:1px solid #e5eaf1;color:#65758c}
.detail-header h2{margin:0;font-size:18px;color:#19263b}
.detail-meta{column-gap:32px;margin-bottom:18px}
.detail-meta div{display:flex;align-items:baseline;gap:10px}
.detail-meta strong{font-size:14px;white-space:nowrap}
.detail-meta a{margin:0;color:#2262be;font-size:13px}
.detail-content{min-height:0;overflow:auto;overscroll-behavior:contain;padding:18px 24px 22px}
.wide footer{position:static;border-top:1px solid #e5eaf1;padding-block:12px}
.wide p.err{margin:0;padding:8px 24px;color:#b33434}
.title-label,.image-group>.row{margin-bottom:9px;color:#65758c;font-size:12px}
.title-label strong,.image-group h3{font-size:14px;color:#26374c;margin:0}
.wide .detail-title{margin:0;color:inherit;line-height:1.6;white-space:pre-wrap}
details{margin-top:6px;color:#65758c;line-height:1.6}
summary{cursor:pointer;color:#2262be}
.image-group{margin-top:20px}
.photos{display:grid;grid-template-columns:repeat(auto-fill,minmax(118px,1fr));gap:12px}
.tk .zoom{display:block;position:relative;margin:0;padding:0;border:0;cursor:zoom-in;border-radius:8px;background:#f5f7fb;overflow:hidden}
.photos .zoom{width:100%}
.photos .zoom[draggable=true]{cursor:grab;user-select:none}
.photos .zoom>*{pointer-events:none}
.photos .zoom.dragging{opacity:.45}
.photos .zoom.target{outline:3px solid var(--erp-primary)}
.product .zoom{flex:none;line-height:0}.zoom .err{display:grid;place-items:center;min-height:62px;min-width:62px;line-height:1.5;font-size:12px}
.tk .zoom:hover{outline:2px solid var(--erp-primary)}
.photos img{display:block;width:100%;aspect-ratio:1;object-fit:contain}
.cover-label{position:absolute;top:0;left:0;border-bottom-right-radius:7px;background:var(--erp-primary);color:white;padding:3px 7px}
.photos small{text-align:center}
.photos .row{justify-content:center;gap:9px;font-size:12px;margin-top:5px}
.photos .row button:last-child{color:#b33434}
</style>
