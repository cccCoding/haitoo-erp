<script setup lang="ts">
import {ref, shallowRef, watch} from 'vue'
import axios, {type AxiosInstance} from 'axios'
import type {AdReport} from './ad-analysis'
import {matrixRequestError} from './matrix'
import MatrixAdChart from './MatrixAdChart.vue'

const props=defineProps<{
  api:AxiosInstance;token:string;start:string;end:string;currency:string;id:number;title:string
}>()
const emit=defineEmits<{unauthorized:[]}>()
const grains={day:'按日',week:'按周',month:'按月'}
const grain=ref<keyof typeof grains>('day')
const data=shallowRef<AdReport>()
const loading=ref(false),error=ref(''),retry=ref(0)
watch([()=>props.id,()=>props.start,()=>props.end,()=>props.currency,()=>props.token,grain,retry],async(_,__,cleanup)=>{
  const controller=new AbortController()
  cleanup(()=>controller.abort())
  loading.value=true
  error.value=''
  try{
    const {id,start,end,currency}=props
    const response=await props.api.post<AdReport>('/hub-v5/ads/analysis',{
      ids:[id],start,end,currency,grain:grain.value
    },{headers:{Authorization:'Bearer '+props.token},signal:controller.signal})
    if(!controller.signal.aborted)data.value=response.data
  }catch(e){
    if(controller.signal.aborted)return
    if(axios.isAxiosError(e)&&e.response?.status===401)emit('unauthorized')
    error.value=matrixRequestError(e)
  }finally{if(!controller.signal.aborted)loading.value=false}
},{immediate:true})
</script>

<template>
  <section class="trend" :aria-label="title" :aria-busy="loading">
    <div class="trend-heading">
      <strong>{{title}}</strong>
      <div class="period">
        <button v-for="(label,key) in grains" :key="key" :aria-pressed="grain===key" @click="grain=key">{{label}}</button>
      </div>
    </div>
    <p v-if="error" role="alert">{{error}} <button @click="retry++">重试</button></p>
    <p v-else-if="!data">正在加载趋势…</p>
    <MatrixAdChart v-else :points="data.points" :currency="currency"/>
  </section>
</template>

<style scoped>
.trend{min-width:0;text-align:left;white-space:normal;color:#29344c}
.trend[aria-busy=true]{opacity:.6}
.trend-heading,.period{display:flex;align-items:center;gap:8px}
.trend-heading{justify-content:space-between;flex-wrap:wrap;font-size:14px}
.period{gap:2px;border-radius:7px;padding:3px;background:#edf1f8}
.period button{width:auto;min-height:28px;padding:4px 10px;background:transparent;color:#515f78;border:0;border-radius:5px;font-size:12px;cursor:pointer}
.period [aria-pressed=true]{background:white;color:var(--erp-primary);box-shadow:0 1px 4px #1e33521a}
</style>
