<script setup lang="ts">
import {computed, onMounted, onUnmounted, reactive, ref} from 'vue'
import axios from 'axios'
import CreativeResourcePagination from './CreativeResourcePagination.vue'
import TemplateSelect from './TemplateSelect.vue'
import DateTimePicker from './DateTimePicker.vue'

type Photo = {id:number,url:string,label:string}
type Item = {id:number,version:number,title:string,original_title:string,product_id:string,url:string,
  moving:boolean,completed:number,move_error:string|null,owner:string,created_at:string,draft_id:number|null,template_id:number|null,gallery:Photo[],sku:Photo[]}
const props=defineProps<{token:string,templates:{id:number,name:string,is_platform?:boolean}[],admin:boolean}>()
const emit=defineEmits<{preview:[url:string,label:string],draft:[id:number],changed:[],revoked:[],unauthorized:[]}>()
const api=new URL(import.meta.env.VITE_API_URL || 'http://localhost:8000', location.origin).href.replace(/\/$/,'')
const client=axios.create({baseURL:api+'/tk-collection',headers:{Authorization:'Bearer '+props.token}})
const filters=reactive({q:'',owner_id:null as number|null,start:'',end:''})
const owners=ref<{id:number,name:string}[]>([])
const duplicateNames=computed(()=>{
  const names=new Set<string>(), duplicates=new Set<string>()
  for(const {name} of owners.value) {
    if(names.has(name)) duplicates.add(name)
    names.add(name)
  }
  return duplicates
})
const tabs=[['all','全部'],['pending','待设置模板'],['ready','已设置模板'],['converted','已移入草稿']]
const counts=ref<Record<string,number>>({})
const broken=reactive(new Set<string>())
const readOnly=computed(()=>!!detail.value?.draft_id || !!detail.value?.moving)
const selectable=computed(()=>items.value.filter(i=>!i.moving))
function statusText(it:Item){
  if(it.draft_id)return '已移入草稿'
  if(it.moving)return `移入中 · ${it.completed}/${it.gallery.length+it.sku.length}`
  if(it.move_error)return '移入失败'
  return it.template_id?'待移入':'待设置模板'
}
const pageSize=ref(20)
const pageCount=computed(()=>Math.max(1,Math.ceil(total.value/pageSize.value)))
type Operation='template'|'convert'|'delete'
const operation=ref<Operation>('template')
const labels={template:'设置产品模板',convert:'移入商品草稿',delete:'删除采集项'}
const groups=['gallery','sku'] as const
const filterTemplateId=ref<number|null>(null)
const status=ref('pending'), page=ref(1), total=ref(0), items=ref<Item[]>([])
const selected=ref<number[]>([]), detail=ref<Item>(), batch=ref<Item[]>([]), templateId=ref<number|null>(null)
const busy=ref(false), error=ref(''), notice=ref(''), pairing=ref('')
const checked=computed(()=>items.value.filter(i=>selected.value.includes(i.id)))
const hasDraft=computed(()=>checked.value.some(i=>i.draft_id))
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
let lastParams:Record<string,unknown>={}
async function load(n=1,tab=status.value,size=pageSize.value,poll=false):Promise<void>{
  const request=++revision
  if(!poll && filters.start && filters.end && filters.start>filters.end){
    error.value='采集开始日期不能晚于结束日期'
    return
  }
  const from=filters.start?new Date(filters.start+'T00:00:00+08:00'):null
  const until=filters.end?new Date(filters.end+'T00:00:00+08:00'):null
  if(until)until.setTime(until.getTime()+86400000)
  const template_id=['ready','converted'].includes(tab)?filterTemplateId.value:undefined
  const params=poll?lastParams:{...filters,template_id,start:from?.getTime(),end:until?.getTime(),page_size:size,status:tab}
  const {data}=await client.get('/items',{params:{...params,page:n}})
  if(request!==revision || (poll && (busy.value||detail.value||batch.value.length)))return
  lastParams=params
  if(poll && counts.value.converted<data.counts.converted){
    notice.value='商品已移入草稿，可在「已移入草稿」查看关联草稿。'
    emit('changed')
  }
  counts.value=data.counts
  if(!data.items.length && n>1)return load(Math.max(1,Math.ceil(data.total/size)),tab,size,poll)
  pageSize.value=size
  items.value=data.items
  owners.value=data.owners ?? []
  if(!poll&&filters.owner_id&&!owners.value.some(o=>o.id===filters.owner_id)){
    filters.owner_id=null
    return load(1,tab,size)
  }
  total.value=data.total
  page.value=n
  if(!['ready','converted'].includes(tab))filterTemplateId.value=null
  status.value=tab
  selected.value=poll?selected.value.filter(id=>selectable.value.some(i=>i.id===id)):[]
}
function search(n=1,tab=status.value){return run(()=>load(n,tab))}
async function open(id:number){detail.value=(await client.get('/items/'+id)).data}
onMounted(()=>search())
let polling=false
const timer=window.setInterval(async()=>{
  if(!counts.value.moving||polling||busy.value||detail.value||batch.value.length||document.hidden)return
  polling=true
  try{await load(page.value,status.value,pageSize.value,true)}
  catch(e:any){
    if(e.response?.status===403)emit('revoked')
    if(e.response?.status===401)emit('unauthorized')
  }finally{polling=false}
},3000)
onUnmounted(()=>{revision++;window.clearInterval(timer)})
type Group = typeof groups[number]
const drag=ref<{group:Group,id:number,target?:number}>()
function startDrag(event:DragEvent,group:Group,id:number){
  if(readOnly.value || busy.value || !event.dataTransfer)return event.preventDefault()
  event.dataTransfer.effectAllowed='move'
  event.dataTransfer.setData('application/x-tk-picture',String(id))
  drag.value={group,id}
}
function dragOver(event:DragEvent,group:Group,id:number){
  if(drag.value?.group!==group || readOnly.value || busy.value)return
  event.preventDefault()
  drag.value.target=id
}
function dropPhoto(group:Group,index:number){
  const source=drag.value
  drag.value=undefined
  if(!detail.value || source?.group!==group || readOnly.value || busy.value)return
  const pics=detail.value[group]
  const from=pics.findIndex(pic=>pic.id===source.id)
  if(from<0 || from===index)return
  const [pic]=pics.splice(from,1)
  pics.splice(index,0,pic)
}
function save(){
  const it=detail.value!
  run(async()=>{
    await client.patch('/items/'+it.id,{version:it.version,title:it.title,gallery:it.gallery.map(p=>p.id),sku:it.sku.map(p=>p.id)})
    detail.value=undefined
    notice.value='已保存商品信息'
    await load(page.value)
  })
}
function choose(rows:Item[],action:Operation='template'){
  error.value=notice.value=''
  operation.value=action
  templateId.value=rows.length===1?rows[0].template_id:null
  batch.value=rows
}
function submitBatch(){
  run(async()=>{
    const items=batch.value.map(({id,version})=>({id,version}))
    if(operation.value==='template'){
      await client.post('/template',{template_id:templateId.value,items})
      notice.value=`已为 ${items.length} 件商品设置模板，可在「已设置模板」中确认移入商品草稿。`
    }else if(operation.value==='delete'){
      await client.post('/delete',{items})
      notice.value=`已删除 ${items.length} 条采集记录`
    }else{
      const {data}=await client.post<{items:{id:number,error?:string}[]}>('/convert',{items})
      const failures=data.items.filter(i=>i.error)
      const count=items.length-failures.length
      if(count){
        notice.value=`已提交 ${count} 件商品，可在「已设置模板」查看移入进度，成功后请到「已移入草稿」查看。`
      }
      error.value=failures.map(r=>`${batch.value.find(i=>i.id===r.id)?.product_id} · ${r.error}`).join('\n')
    }
    batch.value=[]
    await load(page.value)
  })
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
  <div class="bar"><nav class="draft-tabs"><button v-for="[key,label] in tabs" :key="key" :disabled="busy" :class="{active:key===status}" @click="search(1,key)">{{label}} ({{counts[key]??0}})</button></nav>
    <div class="row"><button class="secondary" :disabled="busy" @click="authorize">插件授权</button><button class="link" :disabled="busy" @click="revoke">撤销授权</button></div>
  </div>
  <form class="row filters" @submit.prevent="search()">
    <input v-model.trim="filters.q" placeholder="商品 ID 或标题" aria-label="商品 ID 或标题">
    <label v-if="admin" class="row">采集人
      <select v-model="filters.owner_id">
        <option :value="null">全部采集人</option>
        <option v-for="owner in owners" :key="owner.id" :value="owner.id">{{owner.name}}{{duplicateNames.has(owner.name)?' #'+owner.id:''}}</option>
      </select>
    </label>
    <div v-if="status==='ready'||status==='converted'" class="row template-filter">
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
    <button v-if="status!=='converted'" type="button" class="primary" :disabled="!checked.length||busy||hasDraft" @click="choose(checked)">批量设置模板{{checked.length?' · '+checked.length:''}}</button>
    <button v-if="status!=='pending'&&status!=='converted'" class="secondary" :disabled="busy||!checked.length||hasDraft||checked.some(i=>!i.template_id)" @click="choose(checked,'convert')">移入商品草稿</button>
    <button class="secondary danger" :disabled="busy||!checked.length" @click="choose(checked,'delete')">批量删除</button>
    <span v-if="hasDraft">选中已移入草稿的商品时，仅支持批量删除</span>
    <span v-else-if="status==='all'&&checked.some(i=>!i.template_id)">请先为所有选中商品设置模板</span>
  </div>
  <p role="status" v-if="notice">{{notice}}</p>
  <p v-if="error&&!detail&&!batch.length&&!pairing" class="err" role="alert">{{error}}</p>
  <div class="scroll">
    <table><thead><tr><th><input type="checkbox" aria-label="全选本页商品" :disabled="busy||!selectable.length" :indeterminate="checked.length>0&&checked.length<selectable.length" :checked="selectable.length>0&&checked.length===selectable.length" @change="selected=checked.length===selectable.length?[]:selectable.map(i=>i.id)"></th>
      <th>商品</th><th>展示图 / SKU 图</th><th>采集人</th><th>采集时间</th><th>产品模板</th><th>状态</th><th>操作</th></tr></thead>
      <tbody><tr v-for="it in items" :key="it.id">
        <td><input type="checkbox" :aria-label="'选择 '+it.product_id" v-model="selected" :value="it.id" :disabled="busy||it.moving"></td>
        <td><div class="product"><button v-if="it.gallery[0]" class="zoom" type="button" aria-label="查看商品主图" @click="emit('preview',it.gallery[0].url,it.title)"><span v-if="broken.has(it.gallery[0].url)" class="err">图失效</span><img v-else referrerpolicy="no-referrer" @error="broken.add(it.gallery[0].url)" :src="it.gallery[0].url" alt="" loading="lazy"></button><div><button class="link title" :title="it.title" @click="run(()=>open(it.id))">{{it.title}}</button>
          <a :href="it.url" target="_blank" rel="noreferrer">{{it.product_id}} ↗</a></div></div></td>
        <td>{{it.gallery.length}} / {{it.sku.length}}</td>
        <td>{{it.owner}}</td><td>{{new Date(it.created_at).toLocaleString()}}</td>
        <td class="template-name">{{it.template_id?templateName(it.template_id):'—'}}</td>
        <td><span :class="{done:it.draft_id,err:it.move_error}">{{statusText(it)}}</span><small v-if="it.move_error" class="err move-error">{{it.move_error}}</small></td>
        <td><div class="row item-actions">
          <button class="link" :disabled="busy" @click="run(()=>open(it.id))">{{it.draft_id||it.moving?'详情':'编辑'}}</button>
          <button v-if="it.draft_id" class="link" :disabled="busy" @click="emit('draft',it.draft_id)">草稿 #{{it.draft_id}}</button>
          <template v-else-if="!it.moving">
            <button class="link" :disabled="busy" @click="choose([it])">设置模板</button>
            <button v-if="it.template_id" class="link" :disabled="busy" @click="choose([it],'convert')">{{it.move_error?'重试移入':'移入草稿'}}</button>
          </template>
          <button v-if="!it.moving" class="link danger" :disabled="busy" @click="choose([it],'delete')">删除</button>
        </div></td>
      </tr></tbody>
    </table>
    <div class="empty" v-if="!items.length">{{busy?'正在读取商品…':'暂无符合条件的商品。绑定插件后，在 TK 商品页点击「采集商品」。'}}</div>
    <CreativeResourcePagination v-if="total" :page-size="pageSize" :total="total" :page="page" :page-count="pageCount"
      :busy="busy" aria-label="商品采集箱分页" @change-page="search" @update:page-size="size=>run(()=>load(1,status,size))"/>
  </div>
  <div class="modal-backdrop" v-if="detail||batch.length||pairing">
    <section class="modal-card" role="dialog" aria-modal="true" :class="{wide:detail}">
      <template v-if="detail">
        <div class="detail-header row">
          <h2>{{readOnly?'商品详情':'编辑商品'}}</h2>
          <button v-if="detail.draft_id" class="link" @click="emit('draft',detail.draft_id)">查看草稿 #{{detail.draft_id}}</button>
        </div>
        <div class="detail-content">
          <div class="row detail-meta">
            <div><strong>商品 ID</strong><a :href="detail.url" target="_blank" rel="noreferrer">{{detail.product_id}} ↗</a></div>
            <div><strong>产品模板</strong>{{detail.template_id?templateName(detail.template_id):'待设置模板'}}</div>
          </div>
          <div class="row title-label">
            <strong>商品标题</strong>
            <span v-if="!readOnly">生成草稿时需 25–255 个字符</span>
          </div>
          <p v-if="readOnly" class="detail-title">{{detail.title}}</p>
          <textarea v-else v-model="detail.title" :disabled="busy" rows="3" maxlength="5000" aria-label="商品标题"></textarea>
          <details v-if="detail.title!==detail.original_title">
            <summary>查看原标题</summary>{{detail.original_title}}
          </details>
          <section v-for="key in groups" :key="key" class="image-group">
            <div class="row">
              <h3>{{key==='gallery'?'展示图':'SKU 图'}} · {{detail[key].length}} 张</h3>
              <span v-if="!readOnly && detail[key].length>1">拖动图片调整顺序</span>
            </div>
            <div class="photos" :class="{editable:!readOnly}">
              <div v-for="(pic,index) in detail[key]" :key="pic.id">
                <button type="button" class="zoom" title="查看大图"
                  :draggable="!readOnly && !busy && detail[key].length>1"
                  :class="{dragging:drag?.id===pic.id, target:drag?.target===pic.id && drag.id!==pic.id}"
                  @dragstart="startDrag($event,key,pic.id)" @dragend="drag=undefined"
                  @dragover="dragOver($event,key,pic.id)" @dragleave="drag && (drag.target=undefined)"
                  @drop.prevent="dropPhoto(key,index)"
                  @click="emit('preview',pic.url,pic.label||(key==='gallery'?'展示图 ':'SKU 图 ')+(index+1))">
                  <span v-if="broken.has(pic.url)" class="err">图片无法加载</span>
                  <img v-else draggable="false" referrerpolicy="no-referrer" @error="broken.add(pic.url)" :src="pic.url" :alt="pic.label||(key==='gallery'?'展示图 ':'SKU 图 ')+(index+1)">
                  <span v-if="key==='gallery'&&!index" class="cover-label">主图</span>
                </button>
                <small>{{pic.label||index+1}}</small>
                <div v-if="!readOnly" class="row">
                  <button class="link" :disabled="detail[key].length===1||busy" @click="detail[key].splice(index,1)">移除</button>
                </div>
              </div>
            </div>
          </section>
        </div>
      </template>
      <template v-else-if="batch.length">
        <h2>{{labels[operation]}}</h2>
        <p v-if="batch.length===1">商品 ID {{batch[0].product_id}}</p>
        <template v-if="operation==='template'">
          <p>为 {{batch.length}} 件商品设置模板，已有模板将被替换。保存后商品仍留在采集箱。</p>
          <TemplateSelect v-model="templateId" :templates="companyTemplates" :disabled="busy" all-label="请选择产品模板"/>
        </template>
        <p v-else-if="operation==='convert'">确认将 {{batch.length}} 件商品按各自的模板生成待处理草稿？后台将转存保留的图片。同公司、同模板、相同图片复用已有 SKU，新素材归原采集人。</p>
        <p v-else>确认删除 {{batch.length}} 条采集记录？删除后无法恢复，可重新采集商品。已有商品草稿和素材会保留。</p>
      </template>
      <template v-else>
        <h2>绑定 Chrome 采集插件</h2>
        <p>请在 5 分钟内将一次性授权码粘贴到海拓商品采集助手。请勿分享给其他人。</p>
        <textarea readonly :value="pairing" rows="4" aria-label="授权码"></textarea>
      </template>
      <p class="err" role="alert" v-if="error">{{error}}</p>
      <footer class="row"><button class="secondary" :disabled="busy" @click="detail=undefined;batch=[];pairing='';error=''">关闭</button>
        <button v-if="pairing" class="primary" @click="copy">复制授权码</button>
        <button v-else-if="batch.length" class="primary" :class="{destructive:operation==='delete'}" :disabled="busy||(operation==='template'&&!templateId)" @click="submitBatch">{{busy?'处理中…':operation==='template'?'保存模板':operation==='convert'?'确认移入':'确认删除'}}</button>
        <button v-else-if="detail&&!readOnly" class="primary" :disabled="busy||!detail.title.trim()" @click="save">保存修改</button>
      </footer>
    </section>
  </div>
</section>
</template>

<style scoped>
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
.move-error{max-width:200px;overflow-wrap:anywhere}.actions{margin-bottom:14px}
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
.photos{display:grid;grid-template-columns:repeat(auto-fill,minmax(100px,1fr));gap:12px}
.photos.editable{grid-template-columns:repeat(auto-fill,minmax(118px,1fr))}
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
