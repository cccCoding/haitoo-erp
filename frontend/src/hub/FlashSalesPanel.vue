<script setup lang="ts">
import {ref,onMounted,onUnmounted,watch,computed} from 'vue'
import axios from 'axios'
import {dialogFocus as vDialogFocus} from '../dialog-focus'
import {label} from './matrix'
import DateTimePicker from '../DateTimePicker.vue'
import { dateTimeInstant, expiredActivityRange } from '../date-time'
import MatrixAttentionPanel from './MatrixAttentionPanel.vue'
import './matrix-shop-detail.css'
type FlashActivity = {
 id:number
 name:string
 external_id:string
 status:string
 starts_at:string|null
 ends_at:string|null
 can_renew:boolean
 renewal:{stage:string;new_activity_id:string|null;new_activity_name?:string|null;error:string|null;terminated:boolean}|null
}
type RenewalPreview = {batches:{preview_token:string;revision:number}[];errors:string[]}
type RenewalRun = {
 id:number; item_id?:number; status:string; stage:string; error?:string|null; activity_count?:number|null
 succeeded?:number|null; failed?:number|null; skipped?:number|null; awaiting_attention?:number|null
}

const props=defineProps<{token:string;installUuid?:string;itemId:number|null;canManage:boolean;readOnly?:boolean;environment?:any|null;active?:boolean}>()
const emit=defineEmits<{'close-item':[];changed:[];unauthorized:[];'open-run':[run:RenewalRun];'open-history':[]}>()
const api=axios.create({baseURL:import.meta.env.VITE_API_URL||'http://localhost:8000'})
api.interceptors.request.use(config=>{
 if(props.readOnly&&(config.method||'get').toLowerCase()!=='get')throw {response:{status:403,data:{detail:'用户视角仅支持只读查看矩阵内容'}}}
 return config
})
const auth=()=>({headers:{Authorization:`Bearer ${props.token}`,...(props.installUuid?{'X-Matrix-Install-UUID':props.installUuid}:{})}})
const busy=ref(false),loading=ref(false),error=ref(''),notice=ref('')
const activities=ref<FlashActivity[]>([]),details=ref<any[]>([]),selected=ref(new Map<number,FlashActivity>()),total=ref(0),page=ref(1)
const outcomes=ref<any[]>([]),renewalRun=ref<RenewalRun|null>(null)
const showRenewalSuccess=ref(false),renewalFeedback=ref<HTMLElement|null>(null)
const detailStatus=ref('')
const start=ref<string|null>(null),end=ref<string|null>(null),resolving=ref<any>(null)
const confirmation=ref<{activities:FlashActivity[];preview:RenewalPreview|null;key:string}|null>(null)
const confirmationError=ref('')
const appliedRange=ref({start:'',end:''})
const listTime=ref<string|null>(null)
const defaultRange=computed(()=>expiredActivityRange(listTime.value?new Date(listTime.value):new Date()))
const pageSize=50
const status=ref(''),counts=ref<Record<string,number>|null>(null),snapshot=ref<any>(null),activeSync=ref<any>(null),syncRunId=ref<number|null>(null),syncKey=ref('')
const statusOptions=[['','全部'],['scheduled','未开始'],['ongoing','进行中'],['expired','已结束'],['terminated','已终止']]
const platformLabels:Record<string,string>={scheduled:'未开始',ongoing:'进行中',expired:'已结束',terminated:'已终止',unknown:'待核对'}
const isDetail=computed(()=>props.itemId!==null),isStore=computed(()=>!isDetail.value&&!!props.environment)
const allCurrent=computed(()=>activities.value.length>0&&activities.value.every(a=>selected.value.has(a.id)))
const visibleRenewal=computed(()=>renewalRun.value?.status==='succeeded'&&!showRenewalSuccess.value?null:renewalRun.value)
const renewalRunning=computed(()=>['queued','running'].includes(visibleRenewal.value?.status??''))
const renewalLabel=computed(()=>{
 const run=visibleRenewal.value
 if(!run)return ''
 if(run.status==='succeeded')return '续期完成'
 if(run.status==='awaiting_attention')return '续期待核对'
 if(run.status!=='running')return `续期${label(run.status)}`
 if(run.stage==='waiting_verification')return '等待 TikTok 安全验证'
 if(run.stage==='flash_scan')return '正在复核活动'
 if(run.stage==='flash_publish_intent')return '正在发布新活动'
 const stage=label(run.stage)
 return stage===run.stage||stage==='—'?'正在续期':stage
})
const renewalSummary=computed(()=>{
 const run=visibleRenewal.value
 if(!run)return ''
 if(renewalRunning.value)return run.activity_count==null?'':`${run.activity_count} 个活动`
 return [[run.succeeded,'已发布'],[run.skipped,'跳过'],[run.failed,'失败'],[run.awaiting_attention,'待核对']]
  .filter(([count])=>count).map(([count,name])=>`${name} ${count} 个`).join(' · ')
})
const detailEditable=computed(()=>props.canManage&&!props.readOnly&&['awaiting_attention','failed','partial_success'].includes(detailStatus.value))
const unresolvedStages=['terminate_intent','copy_intent','draft_confirmed','publish_intent','created','unknown']
const hasUnresolvedResult=computed(()=>details.value.some(row=>unresolvedStages.includes(row.stage)))
const hasMultiplePending=computed(()=>details.value.filter(row=>['pending','prepared','terminated','failed'].includes(row.stage)).length>1)
const time=(value:string|null)=>value?new Date(value).toLocaleString('zh-CN',{timeZone:'Asia/Hong_Kong',hour12:false}):'—'
function duration(a:FlashActivity){const hours=(Date.parse(a.ends_at??'')-(listTime.value?Date.parse(listTime.value):Date.now()))/3600000;if(!Number.isFinite(hours))return '—';return a.status==='ongoing'?(hours>0?`剩余 ${Math.ceil(hours)} 小时`:'等待同步复核'):a.status==='expired'?`已过期 ${Math.max(0,Math.floor(-hours))} 小时`:'—'}
function statusCount(value:string){if(!counts.value)return '—';return value?counts.value[value]||0:Object.values(counts.value).reduce((sum,n)=>sum+n,0)}
let timer:ReturnType<typeof setInterval>|undefined,disposed=false,request=0,detailRequest=0,polling=false
let renewalSuccessTimer:ReturnType<typeof setTimeout>|undefined
function holdRenewalSuccess(){clearTimeout(renewalSuccessTimer)}
function hideRenewalSuccessLater(){
 holdRenewalSuccess()
 if(showRenewalSuccess.value&&!renewalFeedback.value?.contains(document.activeElement)){
  renewalSuccessTimer=setTimeout(()=>{showRenewalSuccess.value=false},8000)
 }
}
function updateRenewalRun(next:RenewalRun|null){
 const previous=renewalRun.value
 if(next?.id!==previous?.id||next?.status!==previous?.status){
  clearTimeout(renewalSuccessTimer)
  showRenewalSuccess.value=next?.status==='succeeded'&&next.id===previous?.id
 }
 renewalRun.value=next
 if(showRenewalSuccess.value&&previous?.status!=='succeeded')hideRenewalSuccessLater()
}
function handle(e:any,message=error){if(e.response?.status===401)emit('unauthorized');message.value=typeof e.response?.data?.detail==='string'?e.response.data.detail:'请求失败，请重试'}
async function load(){
 const scope=props.environment?.id
 if(scope==null)return
 const id=++request;loading.value=true
 try{
  const {data}=await api.get(`/hub-v5/environments/${scope}/flash-sales`,{...auth(),params:{page:page.value,page_size:pageSize,status:status.value,...(appliedRange.value.start?{start:dateTimeInstant(appliedRange.value.start)}:{}),...(appliedRange.value.end?{end:dateTimeInstant(appliedRange.value.end)}:{})}})
  if(disposed||id!==request||scope!==props.environment?.id)return
  const lastPage=Math.max(1,Math.ceil(data.total/pageSize))
  if(page.value>lastPage){page.value=lastPage;await load();return}
  listTime.value=data.as_of||null
  activities.value=data.items;total.value=data.total
  for(const activity of activities.value){
   if(selected.value.has(activity.id))selected.value.set(activity.id,activity)
  }
  counts.value=data.counts;snapshot.value=data.snapshot;activeSync.value=data.active_sync
  if(data.active_sync&&!syncRunId.value)syncRunId.value=data.active_sync.run_id
  if('renewal_run' in data)updateRenewalRun(data.renewal_run)
 }catch(e){if(!disposed&&id===request)handle(e)}finally{if(id===request)loading.value=false}
}
async function loadDetails(){const id=++detailRequest,item=props.itemId;if(item===null)return;try{const {data}=await api.get(`/hub-v5/run-items/${item}/flash-sales`,auth());if(!disposed&&id===detailRequest&&item===props.itemId){details.value=data.items;outcomes.value=data.outcomes||[];detailStatus.value=data.item_status}}catch(e){if(!disposed&&id===detailRequest)handle(e)}}
function resetRange(){start.value=null;end.value=null;appliedRange.value={start:'',end:''}}
function reset(){++request;++detailRequest;error.value='';notice.value='';selected.value.clear();activities.value=[];details.value=[];outcomes.value=[];updateRenewalRun(null);detailStatus.value='';total.value=0;page.value=1;resetRange();listTime.value=null;confirmation.value=null;resolving.value=null;counts.value=null;snapshot.value=null;activeSync.value=null;syncRunId.value=null;syncKey.value=''}
function close(){if(!busy.value)emit('close-item')}
async function perform(fn:()=>Promise<void>,message=error){if(busy.value)return;busy.value=true;message.value='';try{await fn()}catch(e){handle(e,message)}finally{busy.value=false}}
function toggleActivity(activity:FlashActivity){
 if(selected.value.has(activity.id))selected.value.delete(activity.id)
 else selected.value.set(activity.id,activity)
}
function toggleAll(){
 const deselect=allCurrent.value
 for(const activity of activities.value){
  if(deselect)selected.value.delete(activity.id)
  else selected.value.set(activity.id,activity)
 }
}
async function applyRange(){
 if(start.value||end.value){
  const from=start.value||defaultRange.value.start,to=end.value||defaultRange.value.end
  if(from>to){error.value='开始时间不能晚于结束时间';return}
  if(Date.parse(dateTimeInstant(to))-Date.parse(dateTimeInstant(from))>366*86400000){error.value='请选择不超过366天的有效日期范围';return}
  start.value=from;end.value=to;appliedRange.value={start:from,end:to}
 }else resetRange()
 error.value='';selected.value.clear();page.value=1;await load()
}
async function changeStatus(value:string){if(busy.value)return;status.value=value;resetRange();selected.value.clear();page.value=1;await load()}
function closeConfirmation(){if(!busy.value)confirmation.value=null}
async function prepare(){
 if(busy.value||confirmation.value||!selected.value.size)return
 error.value=''
 confirmation.value={activities:[...selected.value.values()],preview:null,key:crypto.randomUUID()}
 const current=confirmation.value
 await perform(async()=>{
  const {data}=await api.post<RenewalPreview>('/hub-v5/flash-sales/preview',{activity_ids:current.activities.map(a=>a.id)},auth())
  if(!disposed&&confirmation.value===current)current.preview=data
 },confirmationError)
}
async function execute(){
 const current=confirmation.value,preview=current?.preview,scope=props.environment?.id
 if(!current||!preview||preview.errors.length)return
 await perform(async()=>{
  const previews=preview.batches.map(batch=>({preview_token:batch.preview_token,expected_revision:batch.revision}))
  const {data}=await api.post('/hub-v5/manual/runs',{previews},{headers:{...auth().headers,'Idempotency-Key':current.key}})
  if(disposed||scope!==props.environment?.id)return
  const run=data.items?.[0],item=run?.items?.find((entry:{environment_id:number})=>entry.environment_id===scope)
  if(run)updateRenewalRun({id:run.id,item_id:item?.id,status:item?.status??run.status,stage:item?.stage??run.status,activity_count:current.activities.length})
  confirmation.value=null;selected.value.clear();emit('changed');await load()
 },confirmationError)
}
async function sync(){await perform(async()=>{
 if(!props.environment)return
 if(!syncKey.value)syncKey.value=crypto.randomUUID()
 const {data}=await api.post(`/hub-v5/environments/${props.environment.id}/flash-sales/sync`,{},{headers:{...auth().headers,'Idempotency-Key':syncKey.value}})
 if(disposed)return
 syncRunId.value=data.id;activeSync.value={run_id:data.id,status:data.status,stage:'queued'};syncKey.value='';notice.value='';emit('changed')
})}
async function pollSync(){const id=syncRunId.value;if(id===null)return;const {data}=await api.get(`/hub-v5/runs/${id}`,auth());if(id!==syncRunId.value||disposed||confirmation.value)return;activeSync.value={run_id:id,status:data.status,stage:data.items?.[0]?.stage};if(!['queued','running'].includes(data.status)){syncRunId.value=null;activeSync.value=null;notice.value=data.status==='succeeded'?'秒杀活动已同步，列表和状态数量已更新。':`同步${label(data.status)}：${data.items?.[0]?.error||'请在运行记录中查看原因'}；仍展示上次完整数据。`;selected.value.clear();emit('changed')}}
function resolve(row:any){resolving.value=row}
async function resolutionChanged(){await loadDetails();emit('changed')}
async function pendingAction(row:any,action:'continue'|'end'){
 const item=props.itemId
 if(item===null||!detailEditable.value||!row.unstarted)return
 await perform(async()=>{
  const path=`/hub-v5/run-items/${item}/attention`
  const {data}=await api.get(path,{...auth(),params:{renewal_id:row.id}})
  if(disposed||item!==props.itemId)return
  if(!data.actions.some((option:{action:string})=>option.action===action)){
   await loadDetails()
   error.value=(action==='continue'&&data.continue_unavailable_reason)||'活动状态已变化，请刷新后重试'
   return
  }
  await api.post(`${path}/resolve`,{renewal_id:row.id,revision:data.revision,action},auth())
  if(disposed||item!==props.itemId)return
  resolving.value=null
  notice.value=action==='continue'?'已安排继续执行本环境的续期任务。':`已取消「${row.name}」的续期。`
  await resolutionChanged()
 })
}
watch([()=>props.itemId,()=>props.environment?.id],async()=>{reset();if(isDetail.value)await loadDetails();else if(isStore.value){status.value='';await load()}},{immediate:true})
watch(()=>props.active,active=>{if(active===false)confirmation.value=null})
onMounted(()=>{timer=setInterval(async()=>{if(busy.value||polling||disposed)return;polling=true;try{if(isStore.value&&!confirmation.value){await pollSync();if(!confirmation.value)await load()}else if(isDetail.value&&!resolving.value)await loadDetails()}catch(e){if(!disposed)handle(e)}finally{polling=false}},5000)})
onUnmounted(()=>{disposed=true;++request;++detailRequest;if(timer)clearInterval(timer);clearTimeout(renewalSuccessTimer)})
</script>

<template>
<Teleport v-if="isDetail" to="body">
<div class="modal-backdrop fs-run-backdrop" @click.self="close">
<section v-dialog-focus="{close,busy}" class="modal-card fs-dialog" role="dialog" aria-modal="true" aria-labelledby="flash-title">
<header class="fs-header">
  <h2 id="flash-title">秒杀续期活动明细</h2>
  <button type="button" class="mx-shop-button" :disabled="busy" aria-label="关闭秒杀续期活动明细" @click="close">关闭 ×</button>
</header>
<div class="fs-content">
<p v-if="error" class="error" role="alert">{{error}}</p><p v-if="notice" role="status">{{notice}}</p>
<p v-if="hasUnresolvedResult">请先核对结果未知的活动，再继续这个环境的续期任务。</p>
<p v-else-if="detailEditable&&hasMultiplePending">继续执行会恢复这个环境的续期任务，取消只影响所选活动。</p>
<div class="fs-table mx-shop-table"><table><thead><tr><th>原活动 / ID</th><th>阶段</th><th>新活动 ID</th><th>新起止时间</th><th>处理记录</th><th>操作</th></tr></thead>
<tbody><tr v-for="r in details" :key="r.id">
 <td>{{r.name}}<small>{{r.external_id}}</small><small>原到期 {{time(r.original_ends_at)}}</small></td>
 <td>{{r.stage==='pending'&&!r.unstarted?'待核对':label('flash_'+r.stage)}}<small v-if="r.terminated" class="error">旧活动已结束</small></td>
 <td>{{r.new_activity_id||'—'}}</td>
 <td>{{time(r.starts_at)}}<small v-if="r.ends_at">{{time(r.ends_at)}}</small></td>
 <td>{{r.error||r.evidence||'—'}}</td>
 <td>
  <div v-if="detailEditable&&r.unstarted" class="fs-row-actions">
   <button type="button" class="mx-shop-button" :disabled="busy||hasUnresolvedResult" @click="pendingAction(r,'continue')">继续执行</button>
   <button type="button" class="mx-shop-button" :disabled="busy" @click="pendingAction(r,'end')">取消</button>
  </div>
  <button v-else-if="detailEditable&&!['published','cancelled','skipped'].includes(r.stage)" type="button" :disabled="busy" @click="resolve(r)">处理问题</button>
 </td>
</tr>
<tr v-for="r in outcomes" :key="`outcome-${r.activity_id}`">
 <td>{{r.name||r.external_id}}<small v-if="r.name">{{r.external_id}}</small></td>
 <td>{{label('flash_'+(r.stage==='published'||r.stage==='skipped'?r.stage:'unknown'))}}</td>
 <td>{{r.new_activity_id||'—'}}</td><td>—</td><td>{{r.reason}}<small v-if="r.run_id">原运行 #{{r.run_id}}</small></td><td>—</td>
</tr></tbody></table></div>
<p v-if="!details.length&&!outcomes.length">暂无已保存的活动续期记录。</p>
<MatrixAttentionPanel :install-uuid="installUuid" v-if="resolving&&itemId!==null" :key="resolving.id" :token="token" :item-id="itemId" :renewal-id="resolving.id" @changed="resolutionChanged" @close="resolving=null" @unauthorized="emit('unauthorized')"/>
</div>
</section>
</div>
</Teleport>
<div v-else-if="isStore" class="fs-store">
<p v-if="error" class="error" role="alert">{{error}}</p>
<div class="mx-shop-toolbar fs-toolbar">
 <p class="fs-toolbar-copy">{{snapshot?`最近完整同步 ${time(snapshot.observed_at)}`:'尚未完整同步'}}</p>
 <button v-if="!readOnly" class="primary mx-shop-button" :disabled="busy||!!syncRunId||!!activeSync" @click="sync">{{syncRunId||activeSync?'正在同步…':'同步秒杀活动'}}</button>
</div>
<p v-if="activeSync" class="fs-sync" role="status">只读同步 #{{activeSync.run_id}} · {{label(activeSync.stage||activeSync.status)}}，离开本页后继续执行。</p>
<p v-else-if="notice" class="fs-sync" role="status">{{notice}}</p>
<div class="fs-tabs" role="tablist" aria-label="活动状态"><button v-for="[value,name] in statusOptions" :key="value" role="tab" :aria-selected="status===value" :class="{active:status===value}" :disabled="busy" @click="changeStatus(value)">{{name}} <span>{{statusCount(value)}}</span></button></div>
<form v-if="status==='expired'" class="fs-range" @submit.prevent="applyRange"><label>结束时间从<DateTimePicker :model-value="start??defaultRange.start" label="活动结束时间从" :disabled="busy||loading" @update:model-value="start=$event"/></label><label>至<DateTimePicker :model-value="end??defaultRange.end" label="活动结束时间至" :disabled="busy||loading" @update:model-value="end=$event"/></label><button type="submit" class="mx-shop-button" :disabled="busy||loading">查询</button></form>
<div v-if="!snapshot&&!counts&&!activities.length&&!loading&&!error" class="fs-empty"><b>尚未完整同步秒杀活动</b><p>点击“同步秒杀活动”后，可查看这家店铺的四种状态。未同步的数据不会显示为0。</p></div>
<div v-else-if="loading&&!activities.length" class="fs-empty" role="status">正在读取秒杀活动…</div>
<div v-else-if="!activities.length&&!error" class="fs-empty">{{snapshot&&statusCount('')===0?'已完成同步，此店铺没有商家秒杀活动。':'当前筛选范围没有活动。'}}</div>
<div class="fs-selection">
 <span v-if="!readOnly&&(activities.length||selected.size)" role="status">已选 <b>{{selected.size}}</b> 个活动</span>
 <button type="button" class="mx-shop-button" @click="emit('open-history')">续期记录</button>
 <button v-if="!readOnly&&(activities.length||selected.size)" type="button" class="primary mx-shop-button" :disabled="!selected.size||(busy&&!confirmation)" @click="prepare">续期所选活动</button>
</div>
<div v-if="visibleRenewal" ref="renewalFeedback" class="fs-renewal-status" :class="visibleRenewal.status" :data-stage="visibleRenewal.stage"
 @focusin="holdRenewalSuccess" @focusout="hideRenewalSuccessLater">
 <span role="status"><b>{{renewalLabel}}</b><span v-if="renewalSummary"> · {{renewalSummary}}</span></span>
 <button type="button" class="mx-shop-button" @click="emit('open-run',visibleRenewal)">{{visibleRenewal.status==='awaiting_attention'?'查看详情':renewalRunning?'查看进度':'查看结果'}}</button>
 <p v-if="visibleRenewal.error" class="fs-renewal-error">{{visibleRenewal.error}}</p>
</div>
<div v-if="activities.length" class="fs-table mx-shop-table" :aria-busy="loading">
 <table>
  <thead><tr><th><input type="checkbox" :checked="allCurrent" :disabled="readOnly||busy" aria-label="选择当前页活动" @change="toggleAll"/></th><th>活动名称 / ID</th><th>活动状态</th><th>开始时间</th><th>结束时间</th><th>剩余 / 过期</th><th>续期结果</th></tr></thead>
  <tbody><tr v-for="a in activities" :key="a.id">
   <td><input type="checkbox" :checked="selected.has(a.id)" :disabled="readOnly||busy" :aria-label="`选择 ${a.name}`" @change="toggleActivity(a)"/></td>
   <td class="fs-name">{{a.name}}<small>{{a.external_id}}</small></td>
   <td><span class="fs-status" :class="a.status">{{platformLabels[a.status]||'待核对'}}</span></td>
   <td>{{time(a.starts_at)}}</td><td>{{time(a.ends_at)}}</td><td>{{duration(a)}}</td>
   <td>
    <details v-if="a.renewal&&(a.renewal.new_activity_name||a.renewal.new_activity_id||a.renewal.error||a.renewal.terminated)">
     <summary>{{label('flash_'+a.renewal.stage)}}</summary>
     <p v-if="a.renewal.new_activity_name">新活动 · {{a.renewal.new_activity_name}}</p>
     <p v-else-if="a.renewal.new_activity_id">新活动名称暂无记录</p>
     <p v-if="a.renewal.error" class="error">{{a.renewal.error}}</p>
     <p v-if="a.renewal.terminated" class="error">旧活动已结束</p>
    </details>
    <span v-else>{{a.renewal?label('flash_'+a.renewal.stage):a.can_renew?'待选择续期':'—'}}</span>
   </td>
  </tr></tbody>
 </table>
</div>
<div v-if="snapshot||activities.length" class="mx-shop-pagination"><button type="button" class="mx-shop-button" :disabled="loading||page<=1||busy" @click="page--;load()">上一页</button><span>第 {{page}} 页 · 共 {{total}} 项</span><button type="button" class="mx-shop-button" :disabled="loading||page*pageSize>=total||busy" @click="page++;load()">下一页</button></div>

<Teleport v-if="confirmation" to="body">
 <div class="modal-backdrop fs-renew-backdrop" @click.self="closeConfirmation">
  <section v-dialog-focus="{close:closeConfirmation,busy}" class="modal-card fs-renew-dialog" role="dialog" aria-modal="true" aria-labelledby="flash-renew-title" aria-describedby="flash-renew-description">
   <header class="fs-header">
    <div>
     <h2 id="flash-renew-title">确认续期活动</h2>
     <p>{{environment.name}} · 本次选中 {{confirmation.activities.length}} 个本地活动</p>
    </div>
   </header>
   <div class="fs-content">
    <p id="flash-renew-description">连接器会逐条复核活动及历史续期结果。符合条件时创建持续 72 小时的新活动，未开始或进行中的原活动会先终止。</p>
    <p v-if="confirmationError" class="error" role="alert">{{confirmationError}}</p>
    <p v-for="(message,index) in confirmation.preview?.errors" :key="index" class="error" role="alert">{{message}}</p>
    <div class="fs-table mx-shop-table" tabindex="0" role="region" aria-label="本次待续期活动">
     <table>
      <thead><tr><th>活动名称 / ID</th><th>活动状态</th><th>开始时间</th><th>结束时间</th></tr></thead>
      <tbody>
       <tr v-for="activity in confirmation.activities" :key="activity.id">
        <td class="fs-name">{{activity.name}}<small>{{activity.external_id}}</small></td>
        <td><span class="fs-status" :class="activity.status">{{platformLabels[activity.status]||'待核对'}}</span></td>
        <td>{{time(activity.starts_at)}}</td>
        <td>{{time(activity.ends_at)}}</td>
       </tr>
      </tbody>
     </table>
    </div>
   </div>
   <footer class="fs-renew-actions">
    <button type="button" class="mx-shop-button" :disabled="busy" @click="closeConfirmation">取消</button>
    <button type="button" class="primary mx-shop-button" :disabled="busy||!confirmation.preview||!!confirmation.preview.errors.length" @click="execute">{{busy?(confirmation.preview?'提交中…':'校验中…'):'确认续期'}}</button>
   </footer>
  </section>
 </div>
</Teleport>
</div>
</template>

<style scoped>
.fs-run-backdrop{z-index:90;display:flex;justify-content:flex-end;align-items:stretch;padding:0;background:#18213a55}
.fs-store{font-size:12px;line-height:1.7}
.fs-toolbar>.mx-shop-button{margin-inline-start:auto}
.fs-dialog{display:flex;flex-direction:column;width:min(1180px,calc(100vw - 40px));height:100dvh;max-height:100dvh;margin:0;padding:0;overflow:hidden;border-radius:14px 0 0 14px;background:#fff;color:#495368;box-shadow:-12px 0 60px #18213a25}
.fs-header{display:flex;justify-content:space-between;gap:20px;align-items:flex-start;padding:24px 28px;border-bottom:1px solid #e8eaf1;flex-shrink:0}
.fs-header h2{font-size:19px;margin:0;color:#30384e}
.fs-content{padding:20px 28px;overflow:auto;flex:1;min-height:0}
.fs-renew-backdrop{z-index:100;padding:16px}
.fs-renew-dialog{display:flex;flex-direction:column;width:min(760px,100%);max-height:calc(100dvh - 32px);padding:0;overflow:hidden;border-radius:14px;background:var(--erp-surface);box-shadow:0 24px 70px rgb(var(--erp-shadow-rgb) / 30.2%)}
.fs-renew-dialog p{margin:0 0 12px;color:var(--erp-text-secondary);font-size:13px;line-height:1.65}
.fs-renew-dialog .fs-header p{margin:4px 0 0;color:var(--erp-muted)}
.fs-renew-dialog .fs-table{max-height:min(42dvh,360px)}
.fs-renew-actions{display:flex;justify-content:flex-end;gap:8px;padding:14px 28px;border-top:1px solid var(--erp-border)}
.fs-row-actions{display:flex;gap:8px;flex-wrap:wrap}
.fs-dialog p{font-size:12px;line-height:1.7}
.fs-toolbar-copy{margin:0}
.fs-tabs{display:flex;gap:20px;border-bottom:1px solid #e7e9f0;margin-bottom:18px;overflow:auto}
.fs-tabs button{width:auto;min-width:0;margin:0;padding:10px 0;border:0;border-bottom:2px solid transparent;border-radius:0;background:transparent;color:var(--erp-muted);box-shadow:none;font:inherit;white-space:nowrap}
.fs-tabs button.active{border-bottom-color:var(--erp-primary);color:var(--erp-primary);font-weight:600}
.fs-tabs span{padding:2px 6px;margin-left:4px;border-radius:4px;background:var(--erp-surface-subtle);font-size:11px}
.fs-range{display:flex;align-items:end;gap:12px;flex-wrap:wrap;margin:16px 0}
.fs-range .datetime-trigger{width:220px;height:40px;min-height:40px;padding:8px 10px;font-size:13px}
.fs-table small{display:block;margin-top:5px;color:#969eae;font-size:10px}
.fs-table .fs-name{min-width:165px;max-width:230px;white-space:normal;overflow-wrap:anywhere;color:#46516a}
.fs-table details{max-width:220px;white-space:normal;overflow-wrap:anywhere}
.fs-store .fs-table details p{margin:4px 0 0}
.fs-table summary{cursor:pointer;color:var(--erp-primary)}
.fs-status{display:inline-block;padding:2px 7px;border-radius:4px;background:#f0f1f5;color:#89909e;white-space:nowrap}
.fs-status.ongoing{background:#e9f7ef;color:#2d9664}
.fs-status.scheduled{background:#eef3ff;color:#4c75bd}
.fs-status.terminated{background:#fff0f0;color:#b86269}
.fs-selection{display:flex;align-items:center;justify-content:flex-end;flex-wrap:wrap;gap:12px;padding:12px 0;color:var(--erp-muted)}
.fs-selection>span{margin-right:auto;color:#626e86}
.fs-selection b{color:var(--erp-primary)}
.fs-renewal-status{display:flex;align-items:center;flex-wrap:wrap;gap:4px 12px;margin:0 0 10px;padding:6px 10px;border-radius:6px;background:var(--erp-fill);color:var(--erp-text-secondary);overflow-wrap:anywhere}
.fs-renewal-status.succeeded{background:#eaf7f0;color:#226f4b}
.fs-renewal-status.awaiting_attention,.fs-renewal-status.partial_success,.fs-renewal-status.running[data-stage=waiting_verification]{background:#fff5df;color:#805009}
.fs-renewal-status.failed{background:#fff0f0;color:#a43746}
.fs-renewal-status .mx-shop-button{margin-inline-start:auto}
.fs-renewal-error{flex-basis:100%;margin:0}
.fs-empty{text-align:center;padding:55px 20px;border:1px dashed #e0e4ee;border-radius:8px;color:#9aa2b2;font-size:13px}
.fs-empty b{color:#778299;font-weight:500}
.fs-sync{padding:10px 14px;background:var(--erp-fill);border-radius:6px;color:var(--erp-primary)}
.fs-store input[type=checkbox]{width:15px;height:15px}
.fs-dialog .error,.fs-store .error,.fs-renew-dialog .error{color:#b84a51}

@media(max-width:700px){.fs-dialog{width:100vw;border-radius:0}.fs-header{padding:18px 16px;gap:10px}.fs-header h2{font-size:17px}.fs-content{padding:16px}.fs-renew-actions{padding-inline:16px}.fs-tabs{flex-wrap:wrap;gap:0 10px}.fs-tabs span{padding:2px 4px;margin-left:3px}.fs-range label{min-width:0;flex:0 1 220px}.fs-selection>span{flex:1 1 100%;margin:0}.fs-table{max-width:100%}}
</style>
