<script setup lang="ts">
import {ref,computed,onMounted,onUnmounted,watch} from 'vue'
import axios from 'axios'
import {matrixRequestError} from './matrix'
const props=defineProps<{token:string;installUuid?:string;itemId:number;renewalId?:number;companyId?:number}>()
const emit=defineEmits<{changed:[];close:[];unauthorized:[];busy:[value:boolean]}>()
const api=axios.create({baseURL:import.meta.env.VITE_API_URL||(props.companyId?'http://localhost:8001':'http://localhost:8000')})
const auth=()=>({headers:{Authorization:`Bearer ${props.token}`,...(props.installUuid?{'X-Matrix-Install-UUID':props.installUuid}:{})}})
const platformNotice=ref('')
type AttentionAction={action:string;label:string}
const info=ref<any>(null),error=ref(''),busy=ref(false),manual=ref(false)
const choice=ref<(AttentionAction & {revision:string})|null>(null)
const pending=computed(()=>['queued','running'].includes(info.value?.state))
const path=()=>`${props.companyId?`/admin/matrix/companies/${props.companyId}`:'/hub-v5'}/run-items/${props.itemId}/attention`
let disposed=false,generation=0,timer:ReturnType<typeof setInterval>|undefined,polling=false
function handle(e:any){if(e.response?.status===401)emit('unauthorized');error.value=matrixRequestError(e)}
async function refresh(start=false){
 const id=++generation,url=path(),target=props.renewalId
 try{
  const {data}=start?await api.post(`${url}/checks`,{renewal_id:target},auth()):await api.get(url,{...auth(),params:{renewal_id:target}})
  if(disposed||id!==generation)return
  const wasPending=pending.value
  info.value=data
  if(choice.value&&choice.value.revision!==data.revision){
   choice.value=null
   error.value='任务状态已变化，请核对最新结果后再处理。'
  }
  if(!data.manual_actions.length)manual.value=false
  if(wasPending&&!pending.value)emit('changed')
 }catch(e){if(!disposed&&id===generation)handle(e)}
}
function loadStatus(){error.value='';return refresh()}
async function check(){if(busy.value||pending.value)return;busy.value=true;error.value='';try{await refresh(true)}finally{busy.value=false}}
function select(action:AttentionAction){error.value='';choice.value={...action,revision:info.value.revision}}
async function openPlatform(){
 if(busy.value)return
 busy.value=true;error.value=''
 try{const {data}=await api.post(`${path()}/platform`,{renewal_id:props.renewalId},auth());if(!disposed)platformNotice.value=data.message}catch(e){handle(e)}finally{busy.value=false}
}
async function save(){
 if(!choice.value||busy.value)return
 const selected=choice.value;++generation;busy.value=true;error.value=''
 try{
  const {data}=await api.post(`${path()}/resolve`,{renewal_id:props.renewalId,revision:selected.revision,action:selected.action},auth())
  if(disposed)return
  info.value=data;choice.value=null;manual.value=false;emit('changed')
  if(selected.action==='continue'||selected.action==='end'||(selected.action==='not-executed'&&!props.renewalId))emit('close')
 }catch(e){handle(e);await refresh()}finally{busy.value=false}
}
function consequence(action:string){return ({completed:'将记录为人工确认完成，系统不会再次提交或发布。','not-executed':'将登记为尚未执行。请核实平台结果，后续可单独选择继续执行。',terminated:'将保留旧活动已结束的记录，继续前检查是否已有新活动。',continue:'将继续尚未完成的步骤，已完成步骤会跳过。',end:'将结束后续执行，已完成的平台操作会保留。'} as Record<string,string>)[action]}
watch([()=>props.companyId,()=>props.itemId,()=>props.renewalId],()=>{info.value=null;manual.value=false;choice.value=null;platformNotice.value='';void loadStatus()},{immediate:true})
watch(busy,value=>emit('busy',value),{flush:'sync'})
onMounted(()=>{timer=setInterval(async()=>{if(disposed||busy.value||polling||!pending.value)return;polling=true;try{await refresh()}finally{polling=false}},3000)})
onUnmounted(()=>{disposed=true;++generation;if(timer)clearInterval(timer)})
</script>

<template>
<section class="attention-panel" aria-label="处理问题" :aria-busy="busy">
 <p v-if="error" class="attention-error" role="alert">{{error}}</p>
 <template v-if="info">
  <p v-if="info.completed" role="status">已完成</p>
  <div><b>发生了什么</b><p>{{info.problem}}</p></div>
  <div aria-live="polite"><b>核对状态</b><p>{{pending?(info.state==='queued'?'等待原设备核对…':'正在核对平台结果…'):info.message}}</p><small v-if="info.source==='manual'">本项结果包含人工确认记录</small></div>
  <p v-if="platformNotice" role="status">{{platformNotice}}</p>
  <p v-if="info.check_unavailable_reason&&(pending||info.check_unavailable_reason!==info.message)">{{info.check_unavailable_reason}}</p>
  <div v-if="!choice" class="attention-actions">
   <button v-if="info.manual_actions.length" class="attention-primary" type="button" :aria-expanded="manual" :disabled="busy" @click="manual=!manual">人工确认</button>
   <button v-for="action in info.actions" :key="action.action" type="button" :disabled="busy||pending" @click="select(action)">{{action.label}}</button>
   <button type="button" :disabled="busy||!info.check_available" @click="openPlatform">查看平台</button>
   <button type="button" :disabled="busy||pending||!info.check_available" @click="check">{{info.state==='completed'?'重新核对':'自动核对'}}</button>
   <button type="button" :disabled="busy" @click="emit('close')">稍后处理</button>
  </div>
  <div v-if="manual&&!choice" class="attention-manual"><p>请根据原 HubStudio 环境中的平台实际结果选择。</p><button v-for="action in info.manual_actions" :key="action.action" type="button" :disabled="busy" @click="select(action)">{{action.label}}</button></div>
  <div v-if="choice" class="attention-confirm"><p>{{consequence(choice.action)}}</p><button type="button" :disabled="busy" @click="choice=null">返回</button><button class="attention-primary" type="button" :disabled="busy" @click="save">{{choice.label.startsWith('确认')?choice.label:`确认${choice.label}`}}</button></div>
 </template>
 <div v-else><p role="status">{{error?'未取得当前处理状态':'正在加载处理状态…'}}</p><button v-if="error" type="button" @click="loadStatus">重新加载</button></div>
</section>
</template>

<style scoped>
.attention-panel{display:grid;gap:16px;padding:18px;border:1px solid var(--erp-border);border-radius:8px;background:var(--erp-surface-subtle);color:#556078;font-size:13px}.attention-panel b{color:#424c64;font-weight:600}.attention-panel p{margin:6px 0;line-height:1.7;overflow-wrap:anywhere}.attention-panel small{color:var(--erp-muted)}.attention-actions,.attention-manual,.attention-confirm{display:flex;align-items:center;flex-wrap:wrap;gap:10px}.attention-manual p,.attention-confirm p{width:100%}.attention-panel button,.attention-panel a{margin:0;padding:7px 12px;border:1px solid var(--erp-control-border);border-radius:6px;background:white;color:var(--erp-primary);font:inherit;font-size:12px;text-decoration:none;cursor:pointer}.attention-panel button:disabled{opacity:.45;cursor:not-allowed}.attention-panel button:focus-visible,.attention-panel a:focus-visible{outline:2px solid var(--erp-primary);outline-offset:2px}.attention-error{color:#b84a51}
.attention-panel .attention-primary{background:var(--erp-primary);border-color:var(--erp-primary);color:white}
</style>
