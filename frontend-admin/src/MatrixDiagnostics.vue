<script setup lang="ts">
import {computed,onMounted,onUnmounted,ref,watch} from 'vue'
import axios from 'axios'
import MatrixDateRangePicker from './MatrixDateRangePicker.vue'
import MatrixAttentionPanel from '../../frontend/src/hub/MatrixAttentionPanel.vue'
import MatrixRunViewer from '../../frontend/src/hub/MatrixRunViewer.vue'
import {createRunViewer,formatRunLogs} from '../../frontend/src/hub/run-viewer'
import {label} from '../../frontend/src/hub/matrix'
import {filterParams} from './hub/matrix'

const props=defineProps<{token:string;companyId:number;members:any[];devices:any[];issues?:boolean;initialFilters?:Record<string,any>}>()
const emit=defineEmits<{unauthorized:[];'issue-count':[value:number|null]}>()
const api=axios.create({baseURL:import.meta.env.VITE_API_URL||'http://localhost:8001'})
const auth=()=>({headers:{Authorization:`Bearer ${props.token}`}})
const base=()=>`/admin/matrix/companies/${props.companyId}`
const day=(date:Date)=>new Intl.DateTimeFormat('en-CA',{timeZone:'Asia/Hong_Kong',year:'numeric',month:'2-digit',day:'2-digit'}).format(date)
const defaults=()=>({start:day(new Date(Date.now()-6*86400000)),end:day(new Date()),user_id:'',agent_id:'',site:'',task:'',status:'',q:'',run_id:'',plan_id:'',unresolved:false})
const filters=ref({...defaults(),...props.initialFilters}),applied=ref({...filters.value})
const kind=ref<'runs'|'fires'>('runs'),page=ref(1),rows=ref<any[]>([]),total=ref<number|null>(null),loading=ref(false),error=ref(''),asOf=ref('')
const selectedRun=ref(false),runView=ref<'overview'|'logs'>('overview'),notice=ref('')
type RenewalTarget={id:number;name:string;external_id:string}
const resolution=ref<{itemId:number;environmentName:string;renewals:RenewalTarget[];renewalId?:number}|null>(null)
const resolutionBusy=ref(false)
const fireStatus:Record<string,string>={created:'已创建运行',missed:'未执行',waiting_device:'待设备上线补查',skipped_busy:'前次未结束',failed:'预检失败',preparing:'准备中',cancelled_changed:'配置已修改'}
const statuses=['queued','running','succeeded','failed','partial_success','awaiting_attention','waiting_verification','cancelled']
const size=computed(()=>props.issues?10:25),pages=computed(()=>Math.max(1,Math.ceil((total.value||0)/size.value)))
const devices=computed(()=>props.devices.filter(d=>!filters.value.user_id||String(d.user_id)===String(filters.value.user_id)))
const time=(value?:string)=>value?new Date(value).toLocaleString('zh-CN',{timeZone:'Asia/Hong_Kong',hour12:false}):'未记录'
const age=(value:string)=>{const minutes=Math.max(0,Math.floor((Date.now()-Date.parse(value))/60000));return minutes>=1440?`${Math.floor(minutes/1440)} 天 ${Math.floor(minutes%1440/60)} 小时`:minutes>=60?`${Math.floor(minutes/60)} 小时 ${minutes%60} 分钟`:`${minutes} 分钟`}
const tasks=(value:string[])=>value.map(task=>({'shop.collect':'店铺采集','listing.catalog':'自动上品','promotion.flash_sale.renew':'秒杀续期','promotion.flash_sale.collect':'同步秒杀活动'}[task]||task)).join('、')
let sequence=0,disposed=false,polling=false,timer:ReturnType<typeof setInterval>|undefined
const viewer=createRunViewer(async id=>(await api.get(`${base()}/runs/${id}`,auth())).data,async(id,params)=>(await api.get(`${base()}/runs/${id}/events`,{...auth(),params})).data,()=>emit('unauthorized'))
const {run,events,itemId,more,loading:logsLoading,error:logsError}=viewer
function handle(e:any){if(e.response?.status===401)emit('unauthorized');return typeof e.response?.data?.detail==='string'?e.response.data.detail:'加载失败，请重试'}
async function load(background=false){
 if(background&&polling)return
 const seq=++sequence,company=props.companyId
 if(background)polling=true
 if(!background)loading.value=true
 error.value=''
 try{
  const f=applied.value
  const params=props.issues?{unresolved:true,page:page.value,page_size:size.value}:kind.value==='fires'?{start:f.start,end:f.end,user_id:f.user_id,agent_id:f.agent_id,plan_id:f.plan_id,status:f.status,page:page.value,page_size:size.value}:{...f,plan_id:undefined,page:page.value,page_size:size.value}
  const {data}=await api.get(`${base()}/${props.issues?'runs':kind.value}`,{...auth(),params:filterParams(params)})
  if(disposed||seq!==sequence||company!==props.companyId)return
  if(props.issues)emit('issue-count',data.total)
  rows.value=data.items;total.value=data.total;asOf.value=data.as_of||new Date().toISOString()
  if(page.value>pages.value){page.value=pages.value;void load()}
 }catch(e){if(!disposed&&seq===sequence){error.value=handle(e);if(props.issues)emit('issue-count',null)}}finally{if(background)polling=false;if(seq===sequence)loading.value=false}
}
async function query(){page.value=1;applied.value={...filters.value};await load()}
async function reset(){filters.value=defaults();await query()}
async function switchKind(value:'runs'|'fires'){
 if(kind.value===value)return
 kind.value=value;filters.value.status='';filters.value.unresolved=false;filters.value.run_id='';filters.value.q='';page.value=1;rows.value=[];total.value=null;await query()
}
async function paginate(value:number){page.value=value;await load()}
async function openRun(id:number,item:number|null=null){closeResolution();selectedRun.value=true;runView.value='overview';notice.value='';await viewer.open({id},item)}
function closeRun(){closeResolution();selectedRun.value=false;viewer.close()}
function openResolution(item:any){
 const renewals:RenewalTarget[]=item.attention_renewals||[]
 resolution.value={itemId:item.id,environmentName:item.environment_name||`环境 #${item.environment_id}`,renewals,renewalId:renewals[0]?.id}
}
function closeResolution(){resolution.value=null;resolutionBusy.value=false}
function resolutionChanged(){void viewer.load();void load(true)}
async function copyLogs(){try{await navigator.clipboard.writeText(formatRunLogs(events.value));notice.value=more.value?'已复制已加载日志，仍有更多日志可加载':'当前范围日志已复制'}catch{notice.value='复制失败，请检查剪贴板权限后重试'}}
watch(()=>props.initialFilters,async value=>{if(!value||props.issues)return;kind.value='runs';filters.value={...defaults(),...value};await query()})
watch(()=>props.companyId,()=>{++sequence;closeRun();rows.value=[];total.value=null;filters.value=defaults();applied.value={...filters.value};page.value=1;void load()})
onMounted(()=>{void load();timer=setInterval(()=>{if(selectedRun.value)void viewer.load();if(!loading.value&&(props.issues||(!selectedRun.value&&rows.value.some(row=>row.queue))))void load(true)},5000)})
onUnmounted(()=>{disposed=true;++sequence;viewer.close();if(timer)clearInterval(timer)})
defineExpose({refresh:()=>load()})
</script>
<template>
<section class="diagnostics" :class="{'is-issues':issues}">
 <div v-if="issues" class="panel dx-heading"><div><h2>当前待处理 <span>{{total??'—'}} 次运行</span></h2><p>所选公司全部未解决的人工处理与安全验证，不受运行创建日期范围限制。按运行创建时间从早到晚排列。</p></div><button class="secondary" :disabled="loading" @click="load()">{{loading?'刷新中…':'刷新'}}</button></div>
 <template v-else>
  <div class="dx-modes" aria-label="记录类型"><button :class="{active:kind==='runs'}" :aria-pressed="kind==='runs'" @click="switchKind('runs')">执行运行</button><button :class="{active:kind==='fires'}" :aria-pressed="kind==='fires'" @click="switchKind('fires')">计划调度历史</button></div>
  <form class="panel dx-filters" @submit.prevent="query">
   <MatrixDateRangePicker :caption="kind==='fires'?'应执行日期':'运行日期'" v-model:start="filters.start" v-model:end="filters.end" :disabled="loading||filters.unresolved"/>
   <label>成员<select v-model="filters.user_id" @change="filters.agent_id=''"><option value="">全部成员</option><option v-for="m in members" :key="m.id" :value="m.id">{{m.name}}</option></select></label>
   <label>设备<select v-model="filters.agent_id"><option value="">全部设备</option><option v-for="d in devices" :key="d.id" :value="d.id">{{d.name}}</option></select></label>
   <label>状态<select v-model="filters.status"><option value="">全部状态</option><template v-if="kind==='runs'"><option v-for="s in statuses" :key="s" :value="s">{{label(s)}}</option></template><template v-else><option v-for="(name,s) in fireStatus" :key="s" :value="s">{{name}}</option></template></select></label>
   <template v-if="kind==='runs'">
    <label>站点<select v-model="filters.site"><option value="">全部站点</option><option>MY</option><option>ID</option><option value="unknown">未知站点</option></select></label>
    <label>任务类型<select v-model="filters.task"><option value="">全部任务</option><option value="shop.collect">店铺采集</option><option value="listing.catalog">自动上品</option><option value="promotion.flash_sale.renew">秒杀续期</option></select></label>
    <label>环境 / 店铺<input v-model.trim="filters.q" maxlength="200" placeholder="名称或编号"/></label>
    <label>运行 ID<input v-model="filters.run_id" type="number" min="1" step="1" placeholder="输入数字"/></label>
    <label class="dx-check"><input v-model="filters.unresolved" type="checkbox"/>仅未解决（不限日期）</label>
   </template>
   <label v-else>计划 ID<input v-model="filters.plan_id" type="number" min="1" step="1" placeholder="输入数字"/></label>
   <button class="primary" :disabled="loading">{{loading?'查询中…':'查询'}}</button><button class="secondary" type="button" :disabled="loading" @click="reset">重置</button>
  </form>
  <p class="dx-note">{{kind==='fires'?'按应执行时间筛选，包含未创建运行的调度记录；历史未保存的检查时间与原因无法补回。':applied.unresolved?'当前未解决运行不受日期范围限制；其余筛选条件继续生效。':'按运行创建日期筛选。'}} 时间均为香港时间（UTC+8）。</p>
 </template>
 <p v-if="error" class="dx-error" role="alert">{{error}} <button class="secondary" :disabled="loading" @click="load()">重试</button></p>
 <div class="panel dx-results" :aria-busy="loading">
  <div class="dx-scroll"><table v-if="issues||kind==='runs'"><thead><tr><th>运行 / 计划</th><th>成员 / 设备</th><th>任务</th><th>环境</th><th>状态</th><th>{{issues?'创建至今':'创建时间'}}</th><th v-if="issues">待处理原因</th><th>操作</th></tr></thead><tbody>
   <tr v-for="r in rows" :key="r.id"><td><b>#{{r.id}}</b><small>{{r.plan_name||'临时执行'}}</small></td><td>{{r.owner_name||`成员 #${r.owner_id}`}}<small>{{r.device_name||`设备 #${r.agent_id}`}}</small></td><td>{{tasks(r.tasks)}}</td><td class="dx-environments"><template v-if="r.environments?.length"><span v-for="environment in r.environments" :key="environment.id" class="dx-environment-name" :title="environment.name">{{environment.name}}</span></template><span v-else>环境名称未记录</span><small v-if="r.attention_count">{{r.attention_count}} 个待处理</small></td><td>{{r.issue==='等待安全验证'&&r.status==='running'?'等待安全验证':label(r.status)}}<template v-if="r.queue"><small class="dx-queue">{{r.queue.reason}}</small><small>已排队 {{age(r.queue.since)}} · 最近心跳 {{r.queue.last_seen_at?time(r.queue.last_seen_at):'未记录'}}</small></template></td><td>{{issues?age(r.created_at):time(r.created_at)}}<small v-if="issues">创建于 {{time(r.created_at)}}</small></td><td v-if="issues" class="dx-reason">{{r.issue||'等待人工核对平台结果'}}</td><td><button class="dx-link" @click="openRun(r.id,issues?r.issue_item_id:null)">查看详情</button></td></tr>
   <tr v-if="!rows.length"><td :colspan="issues?8:7" class="dx-empty">{{loading?'正在读取记录…':error?'未能加载记录':issues?'当前没有待处理运行':'暂无符合条件的运行'}}</td></tr>
  </tbody></table>
  <table v-else><thead><tr><th>计划 / 版本</th><th>成员 / 设备</th><th>应执行时间</th><th>首次 / 最近检查</th><th>调度结果 / 原因</th><th>后续处理</th><th>关联运行</th></tr></thead><tbody>
   <tr v-for="f in rows" :key="f.id"><td>{{f.plan_name}}<small>计划 #{{f.plan_id}} · v{{f.revision}} · 调度 #{{f.id}}</small></td><td>{{f.owner_name||'—'}}<small>{{f.device_name||'—'}}</small></td><td>{{time(f.fire_at)}}</td><td>{{time(f.first_checked_at)}}<small>{{time(f.checked_at)}}</small></td><td class="dx-reason"><b>{{fireStatus[f.status]||f.status}}</b><small>{{f.reason}}</small></td><td>{{f.will_retry?'等待上线后补查最近一次':f.status==='created'?'已交给执行运行':f.status==='preparing'?'准备中':'不自动补执行'}}</td><td><button v-if="f.run_id" class="dx-link" @click="openRun(f.run_id)">#{{f.run_id}} · {{label(f.run_status)}}</button><span v-else>未创建运行</span></td></tr>
   <tr v-if="!rows.length"><td colspan="7" class="dx-empty">{{loading?'正在读取调度记录…':error?'未能加载记录':'暂无符合条件的调度记录'}}</td></tr>
  </tbody></table></div>
  <footer><span>{{total===null?'尚未加载':`共 ${total} 条`}}<small v-if="issues&&asOf"> · 更新于 {{time(asOf)}}</small></span><div><button class="secondary" :disabled="loading||page<=1" @click="paginate(page-1)">上一页</button><span>{{page}} / {{pages}}</span><button class="secondary" :disabled="loading||page>=pages" @click="paginate(page+1)">下一页</button></div></footer>
 </div>
 <MatrixRunViewer v-if="selectedRun&&run" :run="run" :events="events" :item-id="itemId" v-model:view="runView" :loading="logsLoading" :error="logsError" :more="more" :busy="resolutionBusy" :from-history="true" :can-manage="false" can-resolve :resolving="!!resolution" :notice="notice" :flash-sales-available="false" @close="resolution?closeResolution():closeRun()" @back="closeRun" @select="viewer.select" @refresh="viewer.load()" @copy="copyLogs" @resolve="openResolution">
  <template #resolution>
   <template v-if="resolution">
    <p class="dx-resolution-environment">{{resolution.environmentName}}</p>
    <label v-if="resolution.renewals.length" class="dx-resolution-renewal">续期活动
     <select v-model="resolution.renewalId" :disabled="resolutionBusy">
      <option v-for="renewal in resolution.renewals" :key="renewal.id" :value="renewal.id">{{renewal.name}} · {{renewal.external_id}}</option>
     </select>
    </label>
    <MatrixAttentionPanel :key="resolution.renewalId??resolution.itemId" :token="token" :company-id="companyId" :item-id="resolution.itemId" :renewal-id="resolution.renewalId" @changed="resolutionChanged" @close="closeResolution" @busy="resolutionBusy=$event" @unauthorized="emit('unauthorized')"/>
   </template>
  </template>
 </MatrixRunViewer>
</section>
</template>
<style scoped>
.dx-results .dx-queue{max-width:260px;white-space:normal;color:#945309;line-height:1.5}
.dx-resolution-environment{margin:0 0 12px;color:var(--admin-muted);overflow-wrap:anywhere}
.dx-resolution-renewal{display:grid;gap:6px;max-width:440px;margin:0 0 12px;color:var(--admin-muted);font-size:12px}
.dx-resolution-renewal select{min-width:0;width:100%}
.diagnostics{min-width:0}.dx-heading{display:flex;align-items:center;justify-content:space-between;flex-wrap:wrap;gap:12px;padding:16px 20px;margin-bottom:16px}.dx-heading h2{margin:0;font-size:16px}.dx-heading h2 span{margin-left:10px;color:var(--admin-primary);font-size:13px}.dx-heading p,.dx-note{margin:8px 0;color:var(--admin-muted);font-size:12px;line-height:1.7}.dx-modes{display:flex;gap:12px;margin:0 0 14px}.dx-modes button{min-height:40px;padding:8px 14px;border-radius:6px;font:inherit;font-size:12px;cursor:pointer;width:auto;background:var(--admin-surface);color:var(--admin-muted);border:1px solid var(--admin-border)}.dx-modes button.active{color:var(--admin-primary);border-color:var(--admin-primary)}.dx-filters{display:flex;flex-wrap:wrap;align-items:flex-end;gap:12px;padding:16px 18px;margin-bottom:12px}.dx-filters label{display:flex;flex:1 1 145px;min-width:0;flex-direction:column;gap:6px;font-size:12px;color:var(--admin-muted)}.dx-filters input,.dx-filters select{width:100%;min-height:40px;font-size:12px}.dx-filters label.dx-check{flex-direction:row;align-items:center;min-height:40px;flex-basis:195px}.dx-check input{width:16px;height:16px;min-height:0}.dx-filters button{width:auto}.dx-scroll{overflow:auto;max-width:100%}table{border-collapse:collapse;width:100%;font-size:12px;text-align:left}th,td{padding:12px 16px;border-bottom:1px solid var(--admin-border);line-height:1.7;vertical-align:top;min-width:100px}th{white-space:nowrap;background:var(--admin-surface-soft,#f8fafc);color:var(--admin-muted);font-size:11px;font-weight:500}td small{display:block;color:var(--admin-muted);font-size:11px;overflow-wrap:anywhere}td b{font-weight:600}.dx-environments{min-width:180px;max-width:320px;overflow-wrap:anywhere}.dx-environment-name{display:block}.dx-environment-name+.dx-environment-name{margin-top:4px}.dx-reason{min-width:220px;max-width:400px;overflow-wrap:anywhere}.dx-empty{text-align:center;padding:32px;color:var(--admin-muted)}.dx-results{margin-bottom:18px}.dx-results footer{display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:10px;padding:12px 16px;font-size:12px;color:var(--admin-muted)}footer>div{display:flex;gap:12px;align-items:center}footer small{font-size:11px}.dx-link{width:auto;min-height:30px;margin:0;padding:0;border:0;background:transparent;color:var(--admin-primary);font:inherit;cursor:pointer;text-align:left}.dx-link:hover{text-decoration:underline}.dx-error{padding:12px;color:#b4233b;background:#fff1f2;border-radius:var(--admin-radius);font-size:12px}.dx-error button{margin-left:10px}.diagnostics :deep(.rv-dialog .rv-primary){background:var(--admin-primary);border-color:var(--admin-primary)}.diagnostics :deep(.rv-tabs button.active){color:var(--admin-primary);border-color:var(--admin-primary)}.diagnostics :deep(.rv-environments button.selected){color:var(--admin-primary);background:var(--admin-primary-soft);border-color:var(--erp-primary-border)}
@media(max-width:700px){.dx-filters{padding:14px}.dx-filters label{flex-basis:calc(50% - 6px)}.dx-filters button{flex:1}.dx-heading{padding:14px}.dx-results footer{align-items:flex-start;flex-direction:column}.dx-results footer>div{align-self:flex-end}.dx-modes button{flex:1}.dx-heading p{max-width:100%}}
</style>
